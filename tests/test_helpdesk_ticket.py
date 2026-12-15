"""Tests for the repair helpdesk-ticket actions fixed in the refactor."""

from lxml import etree

from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, new_test_user, tagged
from odoo.tools.safe_eval import safe_eval


@tagged("post_install", "-at_install")
class TestHelpdeskTicketActions(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.ticket = cls.env["helpdesk.ticket"].create({"name": "Refactor test ticket"})
        cls.rug_type = cls.env["helpdesk.ticket.type"].search(
            [("name", "ilike", "Under Warranty - RUG")], limit=1
        ) or cls.env["helpdesk.ticket.type"].create({"name": "Under Warranty - RUG"})
        # internal user with no helpdesk rights at all
        cls.plain_user = new_test_user(
            cls.env, login="refactor_plain_user", groups="base.group_user"
        )

    def test_dispatch_without_collection_shows_message(self):
        """Dispatch before collection raises a UserError, not a NameError."""
        self.ticket.pick_id = False
        with self.assertRaises(UserError):
            self.ticket.fix_repair_action_direct_dispatch()

    def test_change_to_rug_sets_type(self):
        self.ticket.action_change_to_rug()
        self.assertEqual(self.ticket.ticket_type_id, self.rug_type)

    def test_change_to_rug_requires_edit_rights(self):
        """The sudo() write must not let users without ticket rights edit it."""
        with self.assertRaises(AccessError):
            self.ticket.with_user(self.plain_user).action_change_to_rug()

    def test_create_repair_serial_requires_edit_rights(self):
        product = self.env["product.product"].create({"name": "Refactor test product"})
        self.ticket.product_id = product
        with self.assertRaises(AccessError):
            self.ticket.with_user(self.plain_user).action_create_repair_serial()

    def test_create_repair_serial_without_product(self):
        self.ticket.product_id = False
        with self.assertRaises(UserError):
            self.ticket.action_create_repair_serial()

    def test_send_to_sales_centre_hidden_after_sales_centre(self):
        """Send to Sales Centre shows after Repair Completed only, not again at
        Handed Over to Customer, Cancelled or the other later steps."""
        arch = etree.fromstring(
            self.env["helpdesk.ticket"].get_view(view_type="form")["arch"]
        )
        buttons = arch.xpath("//button[@name='action_send_to_sales_centre']")
        self.assertTrue(buttons)
        invisible = buttons[0].get("invisible")

        def hidden(step, so_cancelled=False):
            return safe_eval(
                invisible,
                {
                    "task_done": True,
                    "job_location": "Factory Repair",
                    "repair_stage_state": step,
                    "is_so_cancelled": so_cancelled,
                },
            )

        self.assertFalse(hidden("repair_completed"))
        self.assertFalse(hidden("estimation_sent_to_customer", so_cancelled=True))
        self.assertTrue(hidden("estimation_sent_to_customer"))
        for step in (
            "sent_to_sales_centre",
            "received_at_sales_centre",
            "handed_over_to_customer",
            "cancelled",
            "diagnosis",
            "estimation_approval_received",
            "advance_received",
            "repair_started",
            "other",
        ):
            self.assertTrue(hidden(step), step)
