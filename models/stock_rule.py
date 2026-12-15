"""Repair parts from the resupply warehouse.

A repair sales order on a warehouse with resupply routes (Inventory > Warehouse >
Resupply From) must not take parts from the warehouse's own free stock, which may
be stock brought in for other repairs or other warehouses. sale.order.line passes
the resupply routes and the "repair_resupply" flag with the procurement; here the
first move of that procurement is made to order whatever its rule says ("take from
stock" / "take from stock, else order"), so Odoo creates the linked resupply
transfers for it. The flag is not passed on, so the resupply warehouse itself takes
from its stock as usual.
"""

from odoo import api, models

REPAIR_FORCE_MTO = "repair_force_mto"


class StockRule(models.Model):
    _inherit = "stock.rule"

    def _get_stock_move_values(
        self,
        product_id,
        product_qty,
        product_uom,
        location_dest_id,
        name,
        origin,
        company_id,
        values,
    ):
        move_values = super()._get_stock_move_values(
            product_id,
            product_qty,
            product_uom,
            location_dest_id,
            name,
            origin,
            company_id,
            values,
        )
        # _run_pull sets procure_method after this method, so the choice goes to
        # stock.move.create in a key of its own.
        if values.get("repair_resupply"):
            move_values[REPAIR_FORCE_MTO] = True
        return move_values


class StockMove(models.Model):
    _inherit = "stock.move"

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.pop(REPAIR_FORCE_MTO, False):
                vals["procure_method"] = "make_to_order"
        return super().create(vals_list)

    def _repair_resupply_pending(self):
        """Transfers of the resupply chain behind these moves (their linked
        incoming moves, all the way up) that are neither done nor cancelled."""
        chain = self.env["stock.move"]
        origins = self.move_orig_ids
        while origins:
            chain |= origins
            origins = origins.move_orig_ids - chain
        return chain.filtered(lambda m: m.state not in ("done", "cancel")).picking_id
