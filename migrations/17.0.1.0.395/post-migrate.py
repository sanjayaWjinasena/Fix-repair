"""Fix-repair 17.0.1.0.395: repair stages become a per-company setting.

The repair flow found its helpdesk stages by name ("Repair Completed", "Sent to
Factory", ...). Every company has its own stage set with its own ids, and a stage can
be renamed, so the flow now reads the stage of each step from res.company
repair_stage_<step>_id (Settings > Fix Repair > Repair Stages).

Fill each EMPTY setting once with the stage the name-based code found for that
company: the stage with the step's former name among the stages of the company's
repair team(s) (the company's own stage first, then a shared one), else any stage with
that name owned by the company or shared (company's own first, then lowest id). The
general helpdesk stages are never picked. A setting that already has a value is never
overwritten.
"""

import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)

GENERAL_STAGE_XMLIDS = (
    "Fix-repair.helpdesk_stage_general_new",
    "Fix-repair.helpdesk_stage_general_in_progress",
    "Fix-repair.helpdesk_stage_general_on_hold",
    "Fix-repair.helpdesk_stage_general_solved",
    "Fix-repair.helpdesk_stage_general_cancelled",
)


def _repair_teams(env, company, steps):
    """The company's repair helpdesk teams: the ones flagged Repair Team, else the
    ones whose stages include the former 'Repair Completed' stage name."""
    teams = env["helpdesk.team"].search([("company_id", "=", company.id)])
    flagged = teams.filtered("repair_team")
    if flagged:
        return flagged
    completed = dict(steps)["repair_completed"]
    return teams.filtered(lambda t: completed in t.stage_ids.mapped("name"))


def _find_stage(env, company, teams, name, general):
    named = teams.stage_ids.filtered(lambda s: s.name == name) - general
    stage = (
        named.filtered(lambda s: s.accounting_company_id == company)[:1]
        or named.filtered(lambda s: not s.accounting_company_id)[:1]
    )
    if stage:
        return stage, "team"
    stage = env["helpdesk.stage"].search(
        [
            ("name", "=", name),
            ("accounting_company_id", "in", [company.id, False]),
            ("id", "not in", general.ids),
        ],
        order="accounting_company_id, id",
        limit=1,
    )
    return stage, "search"


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    Company = env["res.company"]
    steps = Company._repair_steps
    general = env["helpdesk.stage"]
    for xmlid in GENERAL_STAGE_XMLIDS:
        general |= env.ref(xmlid, raise_if_not_found=False) or env["helpdesk.stage"]
    for company in Company.search([]):
        teams = _repair_teams(env, company, steps)
        vals = {}
        for step, name in steps:
            fname = f"repair_stage_{step}_id"
            if company[fname]:
                _logger.info(
                    "Fix-repair repair stages: %s / %s already set to %s (id %s)",
                    company.name,
                    step,
                    company[fname].name,
                    company[fname].id,
                )
                continue
            stage, how = _find_stage(env, company, teams, name, general)
            if stage:
                vals[fname] = stage.id
                _logger.info(
                    "Fix-repair repair stages: %s / %s found: %s (id %s, by %s)",
                    company.name,
                    step,
                    stage.name,
                    stage.id,
                    how,
                )
            else:
                _logger.warning(
                    "Fix-repair repair stages: %s / %s NOT FOUND (no stage named %r); "
                    "set it in Settings > Fix Repair > Repair Stages",
                    company.name,
                    step,
                    name,
                )
        if vals:
            company.write(vals)
