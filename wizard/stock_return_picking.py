from odoo import _, api, fields, models
from odoo.exceptions import UserError


class StockReturnPicking(models.TransientModel):
    _inherit = "stock.return.picking"

    # v256: Studio fields ported verbatim from Clear-DB. Read by
    # _compute_moves_locations below (company-1 branch reads
    # suggested_location_id, other-company branch reads
    # _1 variant). Declared as base state so standalone has them.
    # Clear-DB keeps them state='manual' owned by studio_customization.
    suggested_location_id = fields.Many2one(
        "stock.location",
        string="Suggested Location",
        ondelete="set null",
    )
    suggested_location_id_1 = fields.Many2one(
        "stock.location",
        string="Suggested Location (Company 2)",
        ondelete="set null",
    )
    # v256: three Studio boolean flags on the return wizard —
    # ticket-type filters copied by Clear-DB workflows into the
    # wizard's default context. No Fix-repair Python reads them
    # today, but declaring here keeps parity with Clear-DB's schema.
    repair_normal_with_serial_no = fields.Boolean(
        string="Repair – Normal with Serial No",
    )
    repair_normal_without_serial_no = fields.Boolean(
        string="Repair – Normal without Serial No",
    )
    repair_rug = fields.Boolean(
        string="Repair – RUG",
    )

    # Marker written to a phantom's `origin` field so we can find (and
    # reuse) the phantom on a subsequent wizard open instead of building
    # a fresh one every time. Uses `origin` rather than
    # helpdesk_ticket_id because that field surfaces on the
    # ticket's Delivery smart button — we deliberately keep the phantom
    # invisible to end users.
    _FIX_REPAIR_PHANTOM_MARKER = "fix_repair:return-phantom"

    @api.model
    def _next_warehouse_ret_name(self, warehouse):
        """Return next value from the <WH_CODE>/RET/ sequence for the
        given warehouse. Auto-creates the sequence if it doesn't exist."""
        if not warehouse or not warehouse.code:
            return False
        ret_prefix = f"{warehouse.code}/RET/"
        seq = (
            self.env["ir.sequence"]
            .sudo()
            .search(
                [
                    ("prefix", "=", ret_prefix),
                    "|",
                    ("company_id", "=", warehouse.company_id.id),
                    ("company_id", "=", False),
                ],
                limit=1,
            )
        )
        if not seq:
            seq = (
                self.env["ir.sequence"]
                .sudo()
                .create(
                    {
                        "name": f"{warehouse.name} Sequence return",
                        "prefix": ret_prefix,
                        "padding": 5,
                        "number_increment": 1,
                        "number_next": 1,
                        "implementation": "standard",
                        "company_id": warehouse.company_id.id,
                    }
                )
            )
        return seq.next_by_id()

    @api.model
    def _next_warehouse_phan_name(self, warehouse):
        """Return next value from the <WH_CODE>/PHAN/ sequence for the
        given warehouse. Auto-creates the sequence if it doesn't exist.
        Distinct prefix from RET so the throwaway 'Delivery to Return'
        pickings we spawn as a source for _create_returns are visually
        separable from real returns in the stock.picking tree view."""
        if not warehouse or not warehouse.code:
            return False
        phan_prefix = f"{warehouse.code}/PHAN/"
        seq = (
            self.env["ir.sequence"]
            .sudo()
            .search(
                [
                    ("prefix", "=", phan_prefix),
                    "|",
                    ("company_id", "=", warehouse.company_id.id),
                    ("company_id", "=", False),
                ],
                limit=1,
            )
        )
        if not seq:
            seq = (
                self.env["ir.sequence"]
                .sudo()
                .create(
                    {
                        "name": f"{warehouse.name} Sequence phantom",
                        "prefix": phan_prefix,
                        "padding": 5,
                        "number_increment": 1,
                        "number_next": 1,
                        "implementation": "standard",
                        "company_id": warehouse.company_id.id,
                    }
                )
            )
        return seq.next_by_id()

    @api.model
    def default_get(self, fields_list):
        # Tracking only, by design (decision 2026-10-29): when the ticket has no
        # delivery to return from, a source picking/move is created and written
        # as done directly (no Odoo validation, so no stock quantities change),
        # only to give the return wizard a source.
        defaults = super().default_get(fields_list)
        ticket_id = defaults.get("ticket_id") or self.env.context.get(
            "default_ticket_id"
        )
        if not ticket_id or defaults.get("picking_id"):
            return defaults

        ticket = self.env["helpdesk.ticket"].browse(ticket_id)
        serial = ticket.serial_no
        product = ticket.product_id or (serial and serial.product_id)
        if not (serial and product):
            return defaults

        # Reuse an existing unreversed phantom for this (ticket, serial)
        # pair if one exists. Odoo's wizard framework calls default_get
        # every time the wizard is instantiated — user closing the
        # wizard without submitting and re-opening it created a fresh
        # phantom on each open, leaving hundreds of dangling
        # inventory→customer pickings in the DB (~217 orphans counted at
        # the time of this fix). The reuse path returns the same
        # phantom until it's actually reversed by _create_returns; only
        # after that (or after the serial changes) does the next open
        # build a new one.
        marker = f"{self._FIX_REPAIR_PHANTOM_MARKER}:ticket:{ticket.id}:lot:{serial.id}"
        Picking = self.env["stock.picking"].sudo()
        existing = Picking.search(
            [
                ("origin", "=", marker),
                ("state", "=", "done"),
            ],
            limit=1,
        )
        if existing:
            already_reversed = Picking.search_count(
                [
                    ("return_id", "=", existing.id),
                    ("state", "!=", "cancel"),
                ]
            )
            if not already_reversed:
                defaults["picking_id"] = existing.id
                return defaults

        # ALWAYS synthesise the "Delivery to Return" — for every ticket
        # type. We deliberately do NOT look up the historical outgoing
        # delivery / its original sale order: the repair flow doesn't
        # care which sale put the item in the customer's hands. The
        # repair SO that the FSM task creates later is the SO that owns
        # all these movements; project_task._bind_ticket_pickings_to_so
        # re-points them once that SO exists.
        # Clear-DB never builds the phantom without the user's repair
        # locations (bug sheet Repairs row 6): the old fallback to the
        # company's first warehouse sent the item to JM-EK/Stock.
        self._fix_repair_check_user_locations(ticket)
        repair_loc = ticket.virtual_location_1 or ticket.virtual_location
        cust_loc = (
            self.env["stock.location"]
            .sudo()
            .search([("usage", "=", "customer")], limit=1)
        )
        # Pick an outgoing type from the RRL warehouse when we have one.
        # Otherwise the phantom (and every RET reversed off it) inherits
        # some unrelated warehouse's picking type — e.g. a BR-NE ticket
        # would end up with 'Production Warehouse - (PW-JM): Returns' as
        # the Operation Type because PW-JM's Delivery Orders happen to
        # sort first in the company. Keeping the type scoped to the RRL
        # warehouse means BR-NE/RET/XXXX reads as 'Branch warehouse -
        # Nuwara-Eliya: Receipts' — matching its own <WH> prefix.
        rrl = ticket.return_receipt_location
        target_warehouse = rrl.warehouse_id if rrl else False
        pt_domain = [
            ("code", "=", "outgoing"),
            ("company_id", "=", ticket.company_id.id),
        ]
        pick_type_out = False
        if target_warehouse:
            pick_type_out = (
                self.env["stock.picking.type"]
                .sudo()
                .search(
                    pt_domain
                    + [
                        ("warehouse_id", "=", target_warehouse.id),
                        ("sequence_code", "=", "OUT"),
                    ],
                    limit=1,
                )
            )
            if not pick_type_out:
                pick_type_out = (
                    self.env["stock.picking.type"]
                    .sudo()
                    .search(
                        pt_domain + [("warehouse_id", "=", target_warehouse.id)],
                        order="sequence asc",
                        limit=1,
                    )
                )
        if not pick_type_out:
            # Fallback: any outgoing type in the company (previous behavior)
            pick_type_out = (
                self.env["stock.picking.type"]
                .sudo()
                .search(
                    pt_domain,
                    order="sequence asc",
                    limit=1,
                )
            )
        if not (repair_loc and cust_loc and pick_type_out):
            return defaults

        now = fields.Datetime.now()
        # Phantom outgoing left intentionally unstamped on
        # helpdesk_ticket_id: it exists only so the wizard has
        # a source to reverse. _bind_ticket_pickings_to_so searches by
        # helpdesk_ticket_id, so leaving that stamp off keeps
        # the phantom out of the repair SO's Delivery smart button. The
        # `origin` marker lets us find the phantom for reuse without
        # surfacing it anywhere the user can see it. The real return
        # picking gets stamped in _create_returns below.
        fake_picking = (
            self.env["stock.picking"]
            .sudo()
            .create(
                {
                    "partner_id": ticket.partner_id.id,
                    "picking_type_id": pick_type_out.id,
                    "location_id": repair_loc.id,
                    "location_dest_id": cust_loc.id,
                    "company_id": ticket.company_id.id,
                    "date_done": now,
                    "origin": marker,
                }
            )
        )
        fake_move = (
            self.env["stock.move"]
            .sudo()
            .create(
                {
                    "name": product.display_name,
                    "product_id": product.id,
                    "product_uom_qty": 1.0,
                    "product_uom": product.uom_id.id,
                    "location_id": repair_loc.id,
                    "location_dest_id": cust_loc.id,
                    "picking_id": fake_picking.id,
                    "company_id": ticket.company_id.id,
                    "date": now,
                }
            )
        )
        self.env["stock.move.line"].sudo().create(
            {
                "picking_id": fake_picking.id,
                "move_id": fake_move.id,
                "product_id": product.id,
                "product_uom_id": product.uom_id.id,
                "lot_id": serial.id,
                "qty_done": 1.0,
                "location_id": repair_loc.id,
                "location_dest_id": cust_loc.id,
                "company_id": ticket.company_id.id,
            }
        )
        # Force state to done AFTER linking so _compute_state stays done.
        fake_move.sudo().write({"state": "done"})
        fake_picking.sudo().write({"state": "done"})

        # Rename to the ticket's Return-Receipt-Location warehouse PHAN
        # sequence so phantoms are visually distinguishable from real
        # RETs (BR-NE/PHAN/00001 vs BR-NE/RET/00001). Uses the same
        # target_warehouse as the picking type above so name and
        # Operation Type stay in sync.
        phan_name = self._next_warehouse_phan_name(target_warehouse)
        if phan_name:
            fake_picking.sudo().write({"name": phan_name})

        defaults["picking_id"] = fake_picking.id
        return defaults

    def _get_view(self, view_id=None, view_type="form", **options):
        arch, view = super()._get_view(view_id, view_type, **options)
        if view_type == "form":
            ctx = self.env.context
            ticket_id = ctx.get("default_ticket_id")
            picking_id_ctx = ctx.get("default_picking_id")

            # Detect whether the wizard is opened from a repair ticket. The
            # Return button passes default_ticket_id directly; the Dispatch
            # button passes only default_picking_id, so we follow the picking
            # back to its ticket (via picking_ids m2m or pick_id).
            related_ticket = self.env["helpdesk.ticket"]
            if ticket_id:
                related_ticket = self.env["helpdesk.ticket"].sudo().browse(ticket_id)
            elif picking_id_ctx:
                related_ticket = (
                    self.env["helpdesk.ticket"]
                    .sudo()
                    .search(
                        [
                            "|",
                            ("picking_ids", "in", [picking_id_ctx]),
                            ("pick_id", "=", picking_id_ctx),
                        ],
                        limit=1,
                    )
                )
            is_repair = bool(related_ticket and related_ticket.exists())

            if is_repair:
                # Sales Order field and Delivery to Return picking field are
                # entirely driven by our backend logic (context defaults +
                # default_get fallbacks). The user has no business editing
                # them, so hide entirely. Their values continue to flow into
                # _create_returns as before.
                for field in arch.xpath("//field[@name='sale_order_id']"):
                    field.set("invisible", "1")
                for field in arch.xpath("//field[@name='picking_id']"):
                    field.set("invisible", "1")
                # The standard arch wraps both fields in a <group
                # invisible="not ticket_id">. For a repair context ticket_id
                # is truthy, so without overriding the group it would render
                # with just the section header. Force the whole group
                # invisible so nothing of that block appears.
                for grp in arch.xpath("//group[@invisible='not ticket_id']"):
                    grp.set("invisible", "1")
            else:
                # Non-repair callers keep the standard sale_order domain.
                for field in arch.xpath("//field[@name='sale_order_id']"):
                    field.set(
                        "domain",
                        "[('partner_id', 'child_of', partner_id), "
                        "('state', 'in', ['sale', 'done'])] "
                        "if partner_id else "
                        "[('state', 'in', ['sale', 'done'])]",
                    )

            # Hide the Studio-added duplicate Return button (action 1997) —
            # the standard create_returns button already handles the flow.
            for btn in arch.xpath("//button[@name='1997']"):
                btn.set("invisible", "1")

            # Hide the To Refund column — forced False in _create_returns anyway.
            for refund_field in arch.xpath(
                "//field[@name='product_return_moves']//field[@name='to_refund']"
            ):
                refund_field.set("column_invisible", "1")

        return arch, view

    def _fix_repair_check_user_locations(self, ticket):
        """Port of Clear-DB server action 1997 (RR - RUG Return from Help
        desk): a repair return needs the Virtual and Source Locations the
        ticket takes from its user, branched by active company like the
        original (company 1 uses the base fields, others the _1 variant).
        """
        active_company_id = (
            self.env.context.get("allowed_company_ids", [self.env.company.id])
            or [self.env.company.id]
        )[0]
        if self.env["res.company"].browse(active_company_id)._jin_is_pvt_ltd():
            ok = ticket.virtual_location and ticket.source_location
        else:
            ok = ticket.virtual_location_1 and ticket.source_location_1
        if not ok:
            raise UserError(
                _(
                    "Virtual & Source Locations must be setup for Current "
                    "Logged in User."
                )
            )

    def _fix_repair_validate_return_location(self):
        """Validate location_id matches the ticket's suggested return
        location for RUG or Normal-with-Serial-No repair returns.

        Ports Studio automation 174 -> server action 1991 (RR - Auto
        Select Product for RUG Repairs-3). Original code re-searched
        helpdesk.ticket by (id, company_id) to gate on active-company
        ownership and branched location field by company_id == 1.

        Our _compute_moves_locations already coerces location_id to the
        suggested value, so this guard normally never trips -- it only
        catches operator overrides after the auto-set.
        """
        for wizard in self:
            if not wizard.ticket_id:
                continue
            if not (wizard.repair_rug or wizard.repair_normal_with_serial_no):
                continue
            active_company_id = (
                self.env.context.get("allowed_company_ids", [self.env.company.id])
                or [self.env.company.id]
            )[0]
            # Symmetric with automation 174 and _compute_moves_locations:
            # company 1 uses the base field, all others use the _1 variant.
            if self.env["res.company"].browse(active_company_id)._jin_is_pvt_ltd():
                suggested = wizard.suggested_location_id
            else:
                suggested = wizard.suggested_location_id_1
            # Skip if the ticket has no suggested location -- the ticket
            # is under-configured and a UserError here would just be noise.
            if not suggested:
                continue
            # Match automation 174's own re-search: only enforce when the
            # ticket belongs to the active company. A ticket in company X
            # opened under company Y falls through without validation.
            ticket = (
                self.env["helpdesk.ticket"]
                .sudo()
                .search(
                    [
                        ("id", "=", wizard.ticket_id.id),
                        ("company_id", "=", active_company_id),
                    ],
                    limit=1,
                )
            )
            if not ticket:
                continue
            if wizard.location_id.id != suggested.id:
                raise UserError(
                    _("Return Location should be equal to Suggested Return Location.")
                )

    @api.model_create_multi
    def create(self, vals_list):
        # fix_repair:idempotent-v1 -- port of automation 174 (on_create).
        # Our _compute_moves_locations is precompute=True on location_id,
        # so by the time create() returns the wizard already carries the
        # coerced value. Validation here catches any manual location_id
        # in vals_list that overrode the compute output.
        records = super().create(vals_list)
        records._fix_repair_validate_return_location()
        return records

    def write(self, vals):
        res = super().write(vals)
        # fix_repair:idempotent-v1 -- port of automation 174 (on_write).
        # Guarded on watched-field changes so unrelated writes (e.g.
        # line quantity edits from downstream computes) don't re-run
        # the check for no benefit.
        watched = {
            "location_id",
            "ticket_id",
            "repair_rug",
            "repair_normal_with_serial_no",
            "suggested_location_id",
            "suggested_location_id_1",
        }
        if watched & set(vals or ()):
            self._fix_repair_validate_return_location()
        return res

    @api.depends("picking_id", "ticket_id")
    def _compute_moves_locations(self):  # pylint: disable=missing-return
        super()._compute_moves_locations()
        # Gate the whole override on wizard.ticket_id being set. That
        # narrows this codepath to the collection-Return flow (where
        # fix_repair_action_direct_return sets default_ticket_id from
        # self.id) and leaves Odoo's standard compute untouched for
        # both the Dispatch flow (fix_repair_action_direct_dispatch
        # deliberately leaves ticket_id unset — see there for why) and
        # any standalone use of the return wizard from another module.
        # For Dispatch, super's compute correctly sets location_id to
        # picking_id.location_id (Customers) — overriding to the
        # ticket's suggested repair location here would break that.
        #
        # Studio automation 174 → server action 1991 also only fires
        # when ticket_id is set (its own `if record.ticket_id:` guard),
        # so aligning our override to the same gate keeps behaviour
        # symmetric: we only massage location_id when the automation
        # would also be watching.
        active_company_id = (
            self.env.context.get("allowed_company_ids", [self.env.company.id])
            or [self.env.company.id]
        )[0]
        for wizard in self:
            if not wizard.ticket_id:
                continue
            # Match automation 174's own company branch strictly, so
            # location_id and the field the automation validates against
            # resolve from the same source and pass every time. Previous
            # "_1 or _id" fallback silently mis-selected the wrong
            # sister-field for a user profile that carried the other
            # company's per-company variant.
            if self.env["res.company"].browse(active_company_id)._jin_is_pvt_ltd():
                suggested = wizard.suggested_location_id or wizard.original_location_id
            else:
                suggested = (
                    wizard.suggested_location_id_1 or wizard.original_location_id
                )
            if suggested:
                wizard.location_id = suggested

            # Repair tickets are always single-item — cap return qty to 1.
            for line in wizard.product_return_moves:
                if line.quantity != 1:
                    line.quantity = 1

    def _create_returns(self):
        # Look up the related helpdesk ticket. For Return clicks (stage='new')
        # the wizard's ticket_id is set from default_ticket_id in context.
        # For Dispatch clicks (later stages) the button deliberately drops
        # ticket_id from the context, so we fall back to finding the ticket
        # via the picking we're reversing.
        ticket = self.ticket_id
        if not ticket and self.picking_id:
            ticket = (
                self.env["helpdesk.ticket"]
                .sudo()
                .search(
                    [
                        "|",
                        ("picking_ids", "in", self.picking_id.ids),
                        ("pick_id", "=", self.picking_id.id),
                    ],
                    limit=1,
                )
            )

        if self.ticket_id:
            self._fix_repair_check_user_locations(self.ticket_id)
            self.product_return_moves.write({"quantity": 1})
        # Dispatch (no ticket_id on the wizard): the item goes back from
        # where it sits now, which is not where the reversed intake receipt
        # put it when the repair moved it on (factory, sales centre). Read
        # before super(): the new return is stamped on the ticket below.
        dispatch_src = False
        if ticket and not self.ticket_id:
            last_done = (
                self.env["stock.picking"]
                .sudo()
                .search(
                    [
                        ("helpdesk_ticket_id", "=", ticket.id),
                        ("state", "=", "done"),
                    ],
                    order="date_done desc, id desc",
                    limit=1,
                )
            )
            if last_done.location_dest_id.usage == "internal":
                dispatch_src = last_done.location_dest_id
        new_picking_id, pick_type_id = super()._create_returns()
        new_picking = self.env["stock.picking"].browse(new_picking_id)
        if (
            dispatch_src
            and new_picking.location_id != dispatch_src
            and new_picking.state not in ("done", "cancel")
        ):
            # Bug sheet Repairs row 6 (29/Oct): source = where the item was
            # received at the sales centre.
            new_picking.sudo().do_unreserve()
            new_picking.sudo().write({"location_id": dispatch_src.id})
            new_picking.move_ids.sudo().write({"location_id": dispatch_src.id})
            new_picking.sudo().action_assign()

        # Rename the new picking to <WH_CODE>/RET/xxxxx based on the
        # ticket's Return Receipt Location warehouse — applies to BOTH
        # Return and Dispatch flows so every reverse transfer for a repair
        # ticket uses the consistent <REPAIR_LOC_WH>/RET/ naming. Also
        # stamp the ticket on the picking via the Studio link so we can
        # find every ticket-related picking deterministically later.
        if ticket:
            new_picking.sudo().write({"helpdesk_ticket_id": ticket.id})
            if ticket.return_receipt_location:
                loc = ticket.return_receipt_location
                ret_name = self._next_warehouse_ret_name(loc.warehouse_id)
                if ret_name:
                    new_picking.sudo().write({"name": ret_name})

        if self.ticket_id:
            # Record this collection picking on the ticket so the later
            # Dispatch click can pre-load it via default_picking_id. For
            # Factory Repair this also gets overwritten by
            # action_received_at_sales_centre when that fires, but Centre
            # Repair skips that step — without this write, Centre Repair
            # Dispatch would launch the wizard with no picking_id.
            self.ticket_id.sudo().write({"pick_id": new_picking_id})

            new_picking.move_ids.write(
                {
                    "to_refund": False,
                    "sale_line_id": False,
                }
            )
            serial = self.ticket_id.serial_no
            if serial:
                if new_picking.move_line_ids:
                    new_picking.move_line_ids.write({"lot_id": serial.id})
                else:
                    # Incoming picking — move_lines not auto-created until the
                    # user validates. Pre-create them with the serial so the
                    # user just needs to click Validate.
                    for move in new_picking.move_ids:
                        self.env["stock.move.line"].sudo().create(
                            {
                                "picking_id": new_picking.id,
                                "move_id": move.id,
                                "product_id": move.product_id.id,
                                "product_uom_id": move.product_uom.id,
                                "lot_id": serial.id,
                                "location_id": move.location_id.id,
                                "location_dest_id": move.location_dest_id.id,
                                "company_id": new_picking.company_id.id,
                            }
                        )
        return new_picking_id, pick_type_id
