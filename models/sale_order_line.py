"""sale.order.line repair-flow overrides.

v279: port of Studio automation 193 / server action 2144
'RR - Sales Price For RUG Items'.

Clear-DB code:
    if record.quotation_type == 'Repair':
      original_price = record.price_unit
      if record.rug_confirmed == True:
        record.write({'price_unit': record.product_template_id.standard_price,
                      'price_unit_original': original_price})

Fires on every sale.order.line create + write. When the parent SO is
a Repair quotation AND rug_confirmed is True on the header, resets
the line's price_unit to the product's standard cost and captures the
previous price in price_unit_original (audit trail for the
customer-facing quote before RUG locked it).

Fix-repair's sale_order.py already resets prices when the HEADER
rug_approved flips True (a later stage). This line-side
override catches the earlier trigger (rug_confirmed) AND handles
lines added AFTER rug_confirmed — the header-side write() only fires
when the flag flips, not on subsequent line adds.

Fields quotation_type / rug_confirmed live on the
parent sale.order (declared in BugFix-Sales), not on the line — the
override navigates via record.order_id. price_unit_original
is declared on sale.order.line by BugFix-Sales v43.
"""

from odoo import api, models


class SaleOrderLine(models.Model):
    _inherit = "sale.order.line"

    def _fix_repair_maybe_reprice_rug_line(self):
        """Studio automation 193 port. Reset price to product cost on
        RUG-confirmed repair lines, capture original in
        price_unit_original.

        Idempotent guards:
          - only fires for Repair-type SOs
          - only fires when parent's rug_confirmed is True
          - only fires when price_unit differs from product standard
            cost (avoids infinite recursion via write())
        """
        for line in self:
            order = line.order_id
            if not order:
                continue
            if order.quotation_type != "Repair":
                continue
            if not getattr(order, "rug_confirmed", False):
                continue
            product = line.product_template_id
            if not product:
                continue
            target_price = product.standard_price
            if line.price_unit == target_price:
                continue
            line.with_context(_fix_repair_rug_reprice=True).write(
                {
                    "price_unit": target_price,
                    "price_unit_original": line.price_unit,
                }
            )

    def _prepare_procurement_values(self, group_id=False):
        """Repair sales orders on a warehouse with resupply routes get their parts
        from the resupply warehouse: the routes go with the procurement and the
        first move is made to order (stock.rule._get_stock_move_values), so each
        line has its own linked resupply transfers and the warehouse's own free
        stock is not used."""
        values = super()._prepare_procurement_values(group_id=group_id)
        routes = self.order_id._repair_resupply_routes()
        if routes:
            values["route_ids"] = (
                values.get("route_ids") or self.env["stock.route"]
            ) | routes
            values["repair_resupply"] = True
        return values

    @api.model_create_multi
    def create(self, vals_list):
        lines = super().create(vals_list)
        # Skip when a parent recursion is already in flight.
        if not self.env.context.get("_fix_repair_rug_reprice"):
            lines._fix_repair_maybe_reprice_rug_line()
        return lines

    def write(self, vals):
        res = super().write(vals)
        # Skip when we're the ones firing the write (recursion guard).
        if self.env.context.get("_fix_repair_rug_reprice"):
            return res
        # Only re-evaluate when a relevant field changed. product_uom_qty
        # doesn't affect price, so skipping saves cycles on qty edits.
        triggers = {"price_unit", "product_id", "product_template_id"}
        if not (triggers & set(vals or ())):
            return res
        self._fix_repair_maybe_reprice_rug_line()
        return res

    @api.onchange("product_id", "product_uom_qty", "price_unit")
    def _fix_repair_onchange_track_re_estimate(self):
        """v283: port of Studio automation 204 / server action 2252
        (RR - Track Lock Status - 3).

        When the parent Repair SO is currently unlocked (i.e. the user
        has re-opened it for re-estimation via automation 203's path),
        any line-level edit in the form marks the line as re-estimated
        and stamps its per-line counter to (header.re_estimate_count + 1).

        Studio's trigger has no field filter -- fires on ANY change --
        but this Python onchange watches only the fields that meaningfully
        affect a re-estimate (product change, qty change, price change).
        Add more fields here if a Studio-form edit is missed in practice.

        Reads header state via record.order_id.xxx instead of
        declaring line-level related copies -- the Studio automation
        used implicit line-level related fields, but for the Python
        port there's no need to add three redundant related fields to
        the schema.
        """
        for line in self:
            order = line.order_id
            if not order:
                continue
            if order.quotation_type != "Repair":
                continue
            if not order.unlocked:
                continue
            line.re_estimated = True
            line.count_1 = order.re_estimate_count + 1
