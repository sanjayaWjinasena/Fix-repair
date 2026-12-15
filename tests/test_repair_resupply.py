"""Repair parts come from the resupply warehouse, not the repair warehouse's stock."""

from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestRepairResupply(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Warehouse = cls.env["stock.warehouse"]
        cls.wh_main = Warehouse.create({"name": "Resupply test main", "code": "RSTM"})
        cls.wh_repair = Warehouse.create(
            {
                "name": "Resupply test repair",
                "code": "RSTR",
                "resupply_wh_ids": [(6, 0, cls.wh_main.ids)],
            }
        )
        cls.routes = cls.env["stock.route"].search(
            [("supplied_wh_id", "=", cls.wh_repair.id)]
        )
        cls.product = cls.env["product.product"].create(
            {"name": "Resupply test part", "type": "product"}
        )
        Quant = cls.env["stock.quant"]
        Quant._update_available_quantity(cls.product, cls.wh_repair.lot_stock_id, 5)
        Quant._update_available_quantity(cls.product, cls.wh_main.lot_stock_id, 5)
        cls.customers = cls.env.ref("stock.stock_location_customers")

    def _run(self, values):
        Group = self.env["procurement.group"]
        group = Group.create({"name": "Resupply test"})
        values = dict(values, warehouse_id=self.wh_repair, group_id=group)
        Group.run(
            [
                Group.Procurement(
                    self.product,
                    1,
                    self.product.uom_id,
                    self.customers,
                    "Resupply test",
                    "Resupply test",
                    self.env.company,
                    values,
                )
            ]
        )
        return self.env["stock.move"].search(
            [("group_id", "=", group.id), ("location_dest_id", "=", self.customers.id)]
        )

    def test_repair_procurement_comes_from_resupply_warehouse(self):
        self.assertTrue(self.routes)
        out = self._run({"route_ids": self.routes, "repair_resupply": True})
        self.assertEqual(out.procure_method, "make_to_order")
        self.assertEqual(
            out.move_orig_ids.location_dest_id, self.wh_repair.lot_stock_id
        )
        pending = out._repair_resupply_pending()
        self.assertTrue(pending)
        first = pending.move_ids.filtered(
            lambda m: m.location_id == self.wh_main.lot_stock_id
        )
        self.assertTrue(first, "the chain starts at the resupply warehouse's stock")
        self.assertEqual(first.procure_method, "make_to_stock")

    def test_other_procurement_takes_own_stock(self):
        out = self._run({})
        self.assertEqual(out.procure_method, "make_to_stock")
        self.assertFalse(out.move_orig_ids)
        self.assertFalse(out._repair_resupply_pending())
