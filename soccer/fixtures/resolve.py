"""Propagate a feeder match's winner / loser into dependent placeholder slots."""

import logging

from django.db import transaction
from django.db.models import Q

from soccer.fixtures.common import FixtureGenerationError, actor_context
from soccer.fixtures.single_elim import RUNNERUP_PREFIX, WINNER_PREFIX
from soccer.models import Match
from soccer.referees.assignments import unassign_conflicted_referees

logger = logging.getLogger(__name__)


def resolve_downstream_placeholders(match, *, actor=None, unlocked=None):
    """Write ``match``'s winner / loser into scheduled dependents in the same tournament.

    Must run inside the caller's ``transaction.atomic()``, holding the tournament row lock
    (taken before any match row, as ``assign_referee`` does), and ``match`` must reflect
    committed state. A scheduled or cancelled feeder clears the slots (reopen path).
    A referee assigned to a dependent that conflicts with a team just placed there is
    unassigned, so the match shows as needing a referee.
    Raises ``FixtureGenerationError`` for a bye feeder, a reported feeder without a
    determinable winner, or a dependent that would change but is no longer scheduled.
    A feeder with no dependents is a no-op (returns 0).
    Returns the number of dependents written.
    If ``unlocked`` is a list, the codes of dependents that were not playable before and are
    now (scheduled, both teams) are appended to it.
    """
    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError(
            "resolve_downstream_placeholders must be called inside transaction.atomic()."
        )
    if match.is_bye:
        raise FixtureGenerationError(
            f"Cannot resolve placeholders from bye feeder {match.code}: "
            "SE generation does not emit byes as feeders; this call is a bug."
        )
    slot_for = _slots(match)
    winner, loser = slot_for.values()

    with actor_context(actor):
        deps = list(_dependents(match, slot_for).select_for_update(of=("self",)))
        if not deps:
            # Round-robin, Swiss and group matches feed nothing; a draw there is fine.
            return 0
        if winner is None and loser is None and match.status in Match.REPORTED_STATUSES:
            raise FixtureGenerationError(
                f"Cannot resolve placeholders from feeder {match.code}: "
                f"status={match.status!r} but no winner could be determined "
                f"(null or tied goals/points), and {', '.join(d.code for d in deps)} "
                "depend on it. Record a decisive result (e.g. after a shootout)."
            )
        written = 0
        for dep in deps:
            changed = False
            was_playable = bool(dep.home_team_id and dep.away_team_id)
            placed = set()
            for side in ("home", "away"):
                placeholder = getattr(dep, f"{side}_placeholder")
                if placeholder in slot_for and _set_if_changed(
                    dep, f"{side}_team", slot_for[placeholder]
                ):
                    changed = True
                    placed.add(getattr(dep, f"{side}_team_id"))
            if not changed:
                continue
            if dep.status != Match.Status.SCHEDULED:
                raise FixtureGenerationError(
                    f"Cannot propagate feeder {match.code} into {dep.code}: "
                    f"dependent is {dep.status!r}, not scheduled; reopen it first."
                )
            unassign_conflicted_referees(dep, placed)
            dep.save()
            written += 1
            if unlocked is not None and not was_playable and dep.home_team_id and dep.away_team_id:
                unlocked.append(dep.code)

        logger.info(
            "Placeholder resolution: feeder=%s status=%s deps=%d actor=%s",
            match.code,
            match.status,
            written,
            getattr(actor, "username", None),
        )
        return written


def _slots(match) -> dict:
    """``{placeholder: team}``: what the matches after ``match`` call its winner and its loser."""
    winner, loser = winner_loser(match)
    return {f"{WINNER_PREFIX}{match.code}": winner, f"{RUNNERUP_PREFIX}{match.code}": loser}


def _dependents(match, slot_for):
    return (
        Match.objects.filter(stage__league__tournament_id=match.stage.league.tournament_id)
        .filter(Q(home_placeholder__in=list(slot_for)) | Q(away_placeholder__in=list(slot_for)))
        .order_by("stage__order", "sequence", "id")
    )


def closed_dependents(match) -> list[Match]:
    """The matches after ``match`` that are over or cancelled and that its result, as set on the
    instance (saved or not), would give another team. ``resolve_downstream_placeholders`` refuses
    to change them."""
    slot_for = _slots(match)
    return [
        dep
        for dep in _dependents(match, slot_for).exclude(status=Match.Status.SCHEDULED)
        if any(
            getattr(dep, f"{side}_team_id") != (team and team.pk)
            for side in ("home", "away")
            for placeholder, team in slot_for.items()
            if getattr(dep, f"{side}_placeholder") == placeholder
        )
    ]


def unfilled_sides(tournament, matches) -> list[tuple[Match, str, Match]]:
    """``(match, "home" | "away", feeder)`` for each side of ``matches`` (still to play) that has no
    team although its feeder is over or cancelled: a cancelled feeder has no winner, and a result
    is kept when the later match could not be given its team."""
    waiting = []
    for match in matches:
        for side in ("home", "away"):
            placeholder = getattr(match, f"{side}_placeholder")
            for prefix in (WINNER_PREFIX, RUNNERUP_PREFIX):
                if getattr(match, f"{side}_team_id") is None and placeholder.startswith(prefix):
                    waiting.append((match, side, placeholder.removeprefix(prefix)))
    if not waiting:
        return []
    feeders = {
        feeder.code: feeder
        for feeder in Match.objects.filter(
            tournament=tournament,
            code__in={code for _, _, code in waiting},
            status__in=Match.TERMINAL_STATUSES,
        )
    }
    return [(match, side, feeders[code]) for match, side, code in waiting if code in feeders]


def _set_if_changed(dep, attr, want):
    want_id = want.pk if want is not None else None
    if getattr(dep, f"{attr}_id") == want_id:
        return False
    setattr(dep, attr, want)
    return True


def winner_loser(match):
    """``(winner, loser)`` by goals for completed, by points for forfeits; else ``(None, None)``."""
    if match.status == Match.Status.COMPLETED:
        home, away = match.home_goals, match.away_goals
    elif match.status in (Match.Status.FORFEITED, Match.Status.WITHDRAWN_FORFEIT):
        home, away = match.home_points, match.away_points
    else:
        return None, None
    if home is None or away is None or home == away:
        return None, None
    if home > away:
        return match.home_team, match.away_team
    return match.away_team, match.home_team
