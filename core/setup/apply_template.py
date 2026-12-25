"""The setup template a new tournament starts from: which leagues its picker pre-ticks and the
tournament-level defaults it sets. Everything else is a step of the setup wizard.
"""

import datetime

from core.activity.audit import audit_context
from core.calendar.hours import DEFAULT_DAY_END, DEFAULT_DAY_START

#: The template's choice on the create form.
STANDARD_KEY = "rcj-standard"
STANDARD_LABEL = "RoboCupJunior standard"
#: What ``Tournament.setup_template`` stores: the key and the version of the values below. A
#: change of the values is a new version, because a tournament records the one it was made from.
STANDARD_REF = f"{STANDARD_KEY}@1"
#: ``core.league_catalog`` keys of the leagues ticked in advance.
PRETICKED_LEAGUES = (
    "soccer_infrared",
    "soccer_vision",
    "soccer_entry_standard_kit",
    "soccer_entry_infrared",
)


def apply_template(tournament, *, keep_hours: bool = False) -> None:
    """Record the standard template on ``tournament`` and set its tournament-level defaults.

    ``keep_hours``: the host already typed daily hours on the create form; keep them.
    Rows are saved one at a time inside an audit marker, so the change log says which template
    made them. Call it inside the caller's transaction, after the tournament is saved.
    """
    with audit_context(additional_data={"template": STANDARD_REF}):
        fields = ["setup_template", "updated_at"]
        tournament.setup_template = STANDARD_REF
        if not keep_hours:
            tournament.day_starts_at = DEFAULT_DAY_START
            tournament.day_ends_at = DEFAULT_DAY_END
            fields += ["day_starts_at", "day_ends_at"]
        tournament.save(update_fields=fields)

        schedule = tournament.schedule_template
        schedule.default_match_duration = datetime.timedelta(minutes=40)
        schedule.grid_anchor = datetime.time(9)
        schedule.referees_per_match = 1
        schedule.transition_minutes = 15
        schedule.save(
            update_fields=[
                "default_match_duration",
                "grid_anchor",
                "referees_per_match",
                "transition_minutes",
            ]
        )
