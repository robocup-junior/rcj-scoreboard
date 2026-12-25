"""Propagate a feeder match's winner / loser into dependent placeholder slots."""

import logging

from django.db import transaction
from django.db.models import Q

from soccer.fixtures.common import DependentAlreadyPlayed, FixtureGenerationError, actor_context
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
    Raises ``FixtureGenerationError`` for a bye feeder or a reported feeder without a
    determinable winner, before anything is written. A dependent that would change but is no
    longer scheduled keeps its teams: once all the others are written,
    ``DependentAlreadyPlayed`` names it, and the caller may keep those writes. Reopening that
    match brings its teams up to date (``refill_from_feeders``).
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

    with actor_context(actor):
        deps = list(
            Match.objects.select_for_update(of=("self",))
            .filter(stage__league__tournament_id=match.stage.league.tournament_id)
            .filter(Q(home_placeholder__in=list(slot_for)) | Q(away_placeholder__in=list(slot_for)))
            .order_by("stage__order", "sequence", "id")
        )
        if not deps:
            # Round-robin, Swiss and group matches feed nothing; a draw there is fine.
            return 0
        if winner_loser(match) == (None, None) and match.status in Match.REPORTED_STATUSES:
            raise FixtureGenerationError(
                f"Cannot resolve placeholders from feeder {match.code}: "
                f"status={match.status!r} but no winner could be determined "
                f"(null or tied goals/points), and {', '.join(d.code for d in deps)} "
                "depend on it. Record a decisive result (e.g. after a shootout)."
            )
        written = 0
        refused = []
        for dep in deps:
            was_playable = bool(dep.home_team_id and dep.away_team_id)
            placed = _fill_sides(dep, slot_for)
            if not placed:
                continue
            if dep.status != Match.Status.SCHEDULED:
                refused.append(dep)
                continue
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
        if refused:
            raise DependentAlreadyPlayed(
                f"Cannot propagate feeder {match.code} into "
                + ", ".join(f"{dep.code} ({dep.status})" for dep in refused)
                + ": not scheduled; reopen it first."
            )
        return written


def refill_from_feeders(match, *, actor=None):
    """Write the sides of ``match`` that follow a feeder ("Winner of ...") from the feeders'
    results of now. A reopened match needs it: while it was played, corrections of its feeders
    left its teams alone. Same transaction and lock as ``resolve_downstream_placeholders``."""
    placeholders = [p for p in (match.home_placeholder, match.away_placeholder) if p]
    codes = {
        p.removeprefix(prefix)
        for p in placeholders
        for prefix in (WINNER_PREFIX, RUNNERUP_PREFIX)
        if p.startswith(prefix)
    }
    if not codes:
        return
    slot_for = {}
    for feeder in Match.objects.filter(
        tournament_id=match.tournament_id, code__in=codes
    ).select_related("home_team", "away_team"):
        slot_for |= _slots(feeder)
    with actor_context(actor):
        if placed := _fill_sides(match, slot_for):
            unassign_conflicted_referees(match, placed)
            match.save()


def _slots(feeder):
    """``{placeholder: team}`` of the two sides a feeder decides; ``None`` while it is open."""
    winner, loser = winner_loser(feeder)
    return {f"{WINNER_PREFIX}{feeder.code}": winner, f"{RUNNERUP_PREFIX}{feeder.code}": loser}


def _fill_sides(match, slot_for):
    """Set (without saving) the sides whose placeholder is in ``slot_for``; the ids of the teams
    put there (``None`` for a side that was cleared), empty when nothing changed."""
    placed = set()
    for side in ("home", "away"):
        placeholder = getattr(match, f"{side}_placeholder")
        if placeholder not in slot_for:
            continue
        want = slot_for[placeholder]
        want_id = want.pk if want is not None else None
        if getattr(match, f"{side}_team_id") != want_id:
            setattr(match, f"{side}_team", want)
            placed.add(want_id)
    return placed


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
