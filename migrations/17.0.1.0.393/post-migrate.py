"""Fix-repair 17.0.1.0.393: ticket repair locations per company.

helpdesk.ticket source_location / virtual_location (and their old _1 copies and
virtual_location_id) were stored related fields of the assigned user's plain pair and
_1 pair. The user's fields are company dependent now (studio_usermodel_migration
17.0.1.0.71) and the ticket computes them for the ticket's company. Recompute the
stored values of every ticket once, so existing tickets hold the user's value for
their own company.
"""

import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)

FIELDS = (
    "source_location",
    "source_location_1",
    "virtual_location",
    "virtual_location_1",
    "virtual_location_id",
)


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {"active_test": False})
    Ticket = env["helpdesk.ticket"]
    tickets = Ticket.search([("user_id", "!=", False)])
    for fname in FIELDS:
        env.add_to_compute(Ticket._fields[fname], tickets)
    tickets.flush_recordset(list(FIELDS))
    _logger.info("ticket repair locations recomputed per company: %s tickets", len(tickets))
