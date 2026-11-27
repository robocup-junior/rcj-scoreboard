"""What "experienced" means, in ONE place (#382).

The per-tournament threshold (``RefereePlanSettings.experienced_threshold``, default 3.0)
drives every "experienced" label and rule: the referee page, the planner, and the
auto-placer's workload tie-break. Nothing else may hard-code the number.

This file is identical on the referee-planner stack (#443..#481) and on the #388/#471
stack, so either merges first. The settings model exists only on the first stack; until
both are merged, the other one answers with the default.
"""

from decimal import Decimal

#: 3.0 and up counts as experienced unless the tournament says otherwise.
DEFAULT_EXPERIENCED_LEVEL = Decimal("3.0")


def experienced_threshold(tournament) -> Decimal:
    """The tournament's "experienced" level. Reads only, never creates the settings row."""
    level = DEFAULT_EXPERIENCED_LEVEL
    try:
        from soccer.models.refplan import RefereePlanSettings
    except ImportError:  # the planner settings are not on this branch yet
        pass
    else:
        found = (
            RefereePlanSettings.objects.filter(tournament_id=tournament.pk)
            .values_list("experienced_threshold", flat=True)
            .first()
        )
        if found is not None:
            level = found
    return level


def is_experienced(level, tournament) -> bool:
    """Whether an experience ``level`` (None: not assessed) counts as experienced here."""
    return level is not None and level >= experienced_threshold(tournament)
