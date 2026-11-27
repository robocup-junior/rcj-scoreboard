"""Apply a setup template's tournament-level defaults to a new tournament (#310 W1).

Only what lives on the tournament and its schedule template is set here: the daily hours, the
soccer slot length, grid start and referees per match, and the record of which template was
used. Leagues, event days, venue and stage plans are the wizard's steps (W2 onward); each of
them reads the template from ``Tournament.setup_template`` and calls the same services as the
standalone pages.
"""

import datetime

from core.activity.audit import audit_context
from core.setup.setup_templates import SetupTemplate


def apply_template(tournament, template: SetupTemplate, *, keep_hours: bool = False) -> None:
    """Record ``template`` on ``tournament`` and set its tournament-level defaults.

    ``keep_hours``: the host already typed daily hours on the create form; keep them.
    Rows are saved one at a time inside an audit marker, so the change log says which template
    made them. Call it inside the caller's transaction, after the tournament is saved.
    """
    with audit_context(additional_data={"template": template.ref}):
        fields = ["setup_template", "updated_at"]
        tournament.setup_template = template.ref
        if template.hours is not None and not keep_hours:
            tournament.day_starts_at, tournament.day_ends_at = template.hours
            fields += ["day_starts_at", "day_ends_at"]
        tournament.save(update_fields=fields)

        soccer = template.soccer
        schedule = tournament.schedule_template
        schedule.default_match_duration = datetime.timedelta(minutes=soccer.slot_minutes)
        schedule.grid_anchor = soccer.grid_anchor
        schedule.referees_per_match = soccer.referees_per_match
        schedule.transition_minutes = soccer.transition_minutes
        schedule.save(
            update_fields=[
                "default_match_duration",
                "grid_anchor",
                "referees_per_match",
                "transition_minutes",
            ]
        )
