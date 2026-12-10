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


#: Past tournaments ticked -> the level suggested for a new referee: ``(least ticked, level)``,
#: best first. Three ticks reach the experienced level (3.0), five the very experienced one
#: (4.0, ``VERY_EXPERIENCED_LEVEL``); fewer than one tick suggests nothing (not assessed).
SUGGESTED_LEVELS = (
    (8, Decimal("5.0")),
    (5, Decimal("4.0")),
    (3, Decimal("3.0")),
    (2, Decimal("2.0")),
    (1, Decimal("1.0")),
)


def suggested_level(past_tournaments: int) -> Decimal | None:
    """The level the count of ticked past tournaments suggests (None: no tick, no suggestion)."""
    return next((level for least, level in SUGGESTED_LEVELS if past_tournaments >= least), None)


def fill_level_if_blank(referee) -> bool:
    """Give a referee with no experience level the suggested one (saved, so audited); staff
    change it on the referee page and a level they set is never replaced. True if it did."""
    if referee.experience_level is not None:
        return False
    level = suggested_level(referee.person.experience.count())
    if level is None:
        return False
    referee.experience_level = level
    referee.save(update_fields=["experience_level"])
    return True
