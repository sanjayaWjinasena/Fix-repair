"""Repair numbering sequences, one per company (as on Clear-DB).

Repair tickets get their number from ir.sequence 'repair.seq' (REPAIR/<year>/NNNNN, see
helpdesk.ticket._repair_seq_no_on_create_or_write) and auto-created repair serials from
'repair.serial.seq'. On Clear-DB both were made by hand per company, so wherever
Fix-repair was installed without them tickets kept the subject "New". They are now
created by the module: on install, on upgrade (migrations/17.0.1.0.377) and for every
new company. A company that already has a sequence for a code keeps it untouched
(counter included).

Repair stages per company: one helpdesk.stage per repair step (REPAIR_STEPS), chosen in
Settings > Fix Repair > Repair Stages and read by the repair flow."""

import logging

from odoo import _, api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

# The repair pipeline steps, in order: step key -> the stage name the flow used before
# the stages became a per-company setting. The key names the res.company field
# (repair_stage_<key>_id) and the helpdesk.ticket repair_stage_state value; the name
# is only the field label and what migrations/17.0.1.0.395 looked for. Code finds a
# company's stage through the field, never by its name.
REPAIR_STEPS = (
    ("new", "New"),
    ("sent_to_factory", "Sent to Factory"),
    ("received_at_factory", "Received at Factory"),
    ("diagnosis", "Diagnosis"),
    ("estimation_sent_to_customer", "Estimation Sent to Customer"),
    ("estimation_approval_received", "Estimation Approval Received"),
    ("advance_received", "Advance Received"),
    ("repair_started", "Repair Started"),
    ("repair_completed", "Repair Completed"),
    ("sent_to_sales_centre", "Sent to Sales Centre"),
    ("received_at_sales_centre", "Received at Sales Centre"),
    ("handed_over_to_customer", "Handed Over to Customer"),
    ("cancelled", "Cancelled"),
)
REPAIR_STEP_LABELS = dict(REPAIR_STEPS)


def repair_stage_field(step):
    """Name of the res.company field holding the stage of repair step `step`."""
    return f"repair_stage_{step}_id"


def _repair_stage_m2o(step):
    return fields.Many2one(
        "helpdesk.stage",
        string=REPAIR_STEP_LABELS[step],
        domain="[('accounting_company_id', 'in', [id, False])]",
        help="Helpdesk stage of this company that the repair flow uses for this "
        "step. Set in Settings > Fix Repair > Repair Stages.",
    )

# Settings as on Clear-DB (ir.sequence 811/278 and 812/279, read 2026-10-28). Clear-DB's
# serial prefix starts with a stray tab character; it is left out here.
REPAIR_SEQUENCES = (
    {"code": "repair.seq", "name": "Repair Sequence No", "prefix": "REPAIR/%(year)s/"},
    {
        "code": "repair.serial.seq",
        "name": "Repair Serial Sequence No",
        "prefix": "REP-SERIAL/%(year)s/",
    },
)


class ResCompany(models.Model):
    _inherit = "res.company"

    # Repair stages per company: every company has its own stage set (with its own
    # ids), so the flow reads the stage of each step from these settings.
    repair_stage_new_id = _repair_stage_m2o("new")
    repair_stage_sent_to_factory_id = _repair_stage_m2o("sent_to_factory")
    repair_stage_received_at_factory_id = _repair_stage_m2o("received_at_factory")
    repair_stage_diagnosis_id = _repair_stage_m2o("diagnosis")
    repair_stage_estimation_sent_to_customer_id = _repair_stage_m2o(
        "estimation_sent_to_customer"
    )
    repair_stage_estimation_approval_received_id = _repair_stage_m2o(
        "estimation_approval_received"
    )
    repair_stage_advance_received_id = _repair_stage_m2o("advance_received")
    repair_stage_repair_started_id = _repair_stage_m2o("repair_started")
    repair_stage_repair_completed_id = _repair_stage_m2o("repair_completed")
    repair_stage_sent_to_sales_centre_id = _repair_stage_m2o("sent_to_sales_centre")
    repair_stage_received_at_sales_centre_id = _repair_stage_m2o(
        "received_at_sales_centre"
    )
    repair_stage_handed_over_to_customer_id = _repair_stage_m2o(
        "handed_over_to_customer"
    )
    repair_stage_cancelled_id = _repair_stage_m2o("cancelled")

    # REPAIR_STEPS for code that cannot import this module (migrations)
    _repair_steps = REPAIR_STEPS

    def _repair_stage(self, step, raise_if_missing=True):
        """The helpdesk.stage this company uses for repair step `step` (a key of
        REPAIR_STEPS). Raises when it is not set, unless raise_if_missing is False
        (then an empty recordset is returned)."""
        self.ensure_one()
        stage = self.sudo()[repair_stage_field(step)]
        if not stage and raise_if_missing:
            raise UserError(
                _(
                    "The repair ticket cannot move to '%(step)s': no helpdesk stage is "
                    "chosen for that step in %(company)s. Choose it in Settings > Fix "
                    "Repair > Repair Stages > %(step)s, then try again.",
                    step=REPAIR_STEP_LABELS[step],
                    company=self.name,
                )
            )
        return stage

    @api.model
    def _repair_all_companies(self):
        # a handful of companies: every one's Repair Stages settings are compared
        return self.sudo().search([])  # pylint: disable=no-search-all

    @api.model
    def _repair_stages_all(self, step):
        """The stages every company uses for repair step `step`."""
        return self._repair_all_companies().mapped(repair_stage_field(step))

    def _repair_step_of(self, stage):
        """Key of the repair step this company (empty: none) uses `stage` for, else
        of the step any company uses it for, else 'other'."""
        if not stage:
            return "other"
        stage = stage.sudo()
        for companies in (self.sudo(), self._repair_all_companies()):
            for step, _label in REPAIR_STEPS:
                if stage in companies.mapped(repair_stage_field(step)):
                    return step
        return "other"

    @api.model_create_multi
    def create(self, vals_list):
        companies = super().create(vals_list)
        companies._jin_ensure_repair_sequences()
        return companies

    @api.model
    def _jin_pvt_ltd_company(self):
        """Jinasena (Pvt) Ltd.: the company the Studio actions meant by id 1."""
        main = self.env.ref(
            "seed_master_data_and_settings.company_jinasena_pvt_ltd",
            raise_if_not_found=False,
        )
        return main or self.sudo().browse(1).exists()

    def _jin_is_pvt_ltd(self):
        self.ensure_one()
        return self == self._jin_pvt_ltd_company()

    def _jin_ensure_repair_sequences(self):
        """Create the missing repair sequences for these companies (all companies when
        empty)."""
        Sequence = self.env["ir.sequence"].sudo()
        companies = self or self.sudo().search([])
        created = 0
        for company in companies:
            for seq in REPAIR_SEQUENCES:
                if Sequence.search_count(
                    [("code", "=", seq["code"]), ("company_id", "=", company.id)]
                ):
                    continue
                Sequence.create(
                    dict(
                        seq,
                        padding=5,
                        number_increment=1,
                        number_next=1,
                        implementation="standard",
                        company_id=company.id,
                    )
                )
                created += 1
        if created:
            _logger.info(
                "Fix-repair: created %s repair sequence(s) for %s",
                created,
                companies.mapped("name"),
            )
        return created
