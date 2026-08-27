"""Placeholder resolution service — spec §10.5, issue #24.

Propagates a terminal feeder match's winner / loser into scheduled
dependent matches in the same tournament whose ``home_placeholder``
/ ``away_placeholder`` references the feeder's code. Called inside
the caller's transaction (result-submission #35, reopen endpoint
#29). Not a post_save signal.

See docs/superpowers/specs/2026-04-21-placeholder-resolution-design.md.
"""

from __future__ import annotations

import logging

from django.db import transaction
from django.db.models import Q

from soccer.fixtures.common import actor_context
from soccer.fixtures.errors import FixtureGenerationError
from soccer.models import Match

logger = logging.getLogger(__name__)


# Module-private grammar constants. Must stay in sync with the
# literals emitted by soccer/fixtures/single_elim.py
# (_winner_placeholder + the bronze-match block). v1 has no non-SE
# extension planned; promote to a shared helper if a third consumer
# or non-SE variant lands.
_WINNER_PREFIX = "Winner of "
_RUNNERUP_PREFIX = "Runner-up of "


def resolve_downstream_placeholders(match, *, actor=None):
    """Propagate ``match``'s state to every scheduled dependent in
    the same tournament whose placeholder references ``match.code``.

    Called inside the caller's ``transaction.atomic()`` block. Not
    a post_save signal — spec §10.5 rejects implicit ordering.

    **Caller contract — feeder freshness.** ``match`` must reflect
    the feeder's *committed* state. The resolver reads
    ``match.status``, ``match.home_goals``, ``match.away_goals``,
    ``match.home_points``, ``match.away_points``, and the FK-cached
    ``match.home_team``/``match.away_team``. A stale in-memory
    instance (e.g., passed pre-update after a ``QuerySet.update(...)``
    CAS path) silently computes the wrong winner. Always pass either
    the result of ``.save()`` or a freshly-reloaded row.

    Args:
      match: the Match whose status just changed.
      actor: optional User for auditlog attribution on dependent
             writes. Defaults to None (system-initiated).

    Returns: number of dependent rows written (useful for logging /
      tests).

    Raises:
      RuntimeError when called outside transaction.atomic().
      FixtureGenerationError when ``match.is_bye`` is True, or the
        feeder is in a terminal-with-result status but has no
        determinable winner (bad data via a bulk-update path), or
        a dependent slot must change but the dependent is not in
        ``scheduled`` status. In the last case the caller (the
        reopen endpoint, #29) is responsible for reopening
        dependents in leaf-to-root order before re-invoking.
    """
    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError(
            "resolve_downstream_placeholders must be called inside "
            "transaction.atomic(); see spec §2 / §6."
        )
    if match.is_bye:
        raise FixtureGenerationError(
            f"Cannot resolve placeholders from bye feeder {match.code}: "
            "SE generation does not emit byes as feeders; this call is a bug."
        )
    tournament_id = match.stage.league.tournament_id
    winner_tok = f"{_WINNER_PREFIX}{match.code}"
    runnerup_tok = f"{_RUNNERUP_PREFIX}{match.code}"

    winner, loser = _winner_loser(match)

    # A terminal-with-result feeder that produced (None, None)
    # means _winner_loser could not determine a winner — a tied or
    # null goals/points pair. That state should have been blocked
    # by Match validation (soccer/models.py _record_completed_errors
    # + _record_forfeit_shape_errors), but bulk-update paths bypass
    # it. Fail loud so the submission rolls back instead of
    # silently clearing downstream slots or no-op'ing.
    if (
        winner is None
        and loser is None
        and match.status
        in (
            Match.Status.COMPLETED,
            Match.Status.FORFEITED,
            Match.Status.WITHDRAWN_FORFEIT,
        )
    ):
        raise FixtureGenerationError(
            f"Cannot resolve placeholders from feeder {match.code}: "
            f"status={match.status!r} but no winner could be determined "
            "(null or tied goals/points). Data likely slipped past "
            "Match validation via a bulk-update path."
        )

    with actor_context(actor):
        deps = (
            Match.objects.select_for_update(of=("self",))
            .filter(stage__league__tournament_id=tournament_id)
            .filter(
                Q(home_placeholder__in=[winner_tok, runnerup_tok])
                | Q(away_placeholder__in=[winner_tok, runnerup_tok])
            )
            .order_by("stage__order", "sequence", "id")
        )

        written = 0
        for dep in deps:
            changed = False

            if dep.home_placeholder == winner_tok:
                changed |= _set_if_changed(dep, "home_team", winner)
            elif dep.home_placeholder == runnerup_tok:
                changed |= _set_if_changed(dep, "home_team", loser)

            if dep.away_placeholder == winner_tok:
                changed |= _set_if_changed(dep, "away_team", winner)
            elif dep.away_placeholder == runnerup_tok:
                changed |= _set_if_changed(dep, "away_team", loser)

            if not changed:
                continue

            if dep.status != Match.Status.SCHEDULED:
                raise FixtureGenerationError(
                    f"Cannot propagate feeder {match.code} into {dep.code}: "
                    f"dependent is {dep.status!r}, not scheduled; reopen it first."
                )

            dep.save()
            written += 1

        logger.info(
            "Placeholder resolution: feeder=%s status=%s deps=%d actor=%s",
            match.code,
            match.status,
            written,
            getattr(actor, "username", None),
        )
        return written


def _set_if_changed(dep, attr, want):
    """Set ``dep.<attr>`` to ``want`` (a Team or None) iff it differs
    from the current value. Returns True iff a change was made.
    """
    current_id = getattr(dep, f"{attr}_id")
    want_id = want.pk if want is not None else None
    if current_id == want_id:
        return False
    setattr(dep, attr, want)
    return True


def _winner_loser(match):
    """Return ``(winner, loser)`` for a terminal feeder.

    ``(None, None)`` for:
      - scheduled matches (reopen path — downstream slots clear)
      - cancelled matches (no result)
      - completed matches with tied or missing goals
      - forfeited / withdrawn_forfeit with tied or missing points

    Note: the public resolver refuses the terminal-with-no-winner
    shapes at entry (see resolve_downstream_placeholders), so those
    ``(None, None)`` returns are reachable only when this helper is
    called directly (unit tests). Defense-in-depth — the branches
    survive bulk-update paths that skip Match validation.

    Goals-first for ``completed`` (match-result policy). Points-first
    for ``forfeited`` / ``withdrawn_forfeit`` (canonical
    ``(points_win, 0)`` pair identifies the awarded side).

    ``is_bye=True`` rows are canonical completed 10:0 with
    ``away_team=None``; they fall through to the COMPLETED branch
    and produce ``(home_team, None)``. SE generation does not emit
    bye rows as feeders, and the public resolver refuses is_bye=True
    inputs at entry.
    """
    if match.status == Match.Status.COMPLETED:
        return _compare_sides(match, match.home_goals, match.away_goals)

    if match.status in (
        Match.Status.FORFEITED,
        Match.Status.WITHDRAWN_FORFEIT,
    ):
        # Tied forfeit points are unreachable via validation; the
        # comparator's tie branch is the bulk-update defense.
        return _compare_sides(match, match.home_points, match.away_points)

    return None, None


def _compare_sides(match, home_value, away_value):
    """None-guard/greater/less/tie ladder shared by the goals branch
    (completed) and the points branch (forfeit shapes) of
    ``_winner_loser``. Returns ``(winner, loser)``, or ``(None, None)``
    when either value is missing or the values tie — the documented
    bulk-update defense.
    """
    if home_value is None or away_value is None:
        return None, None
    if home_value > away_value:
        return match.home_team, match.away_team
    if home_value < away_value:
        return match.away_team, match.home_team
    return None, None
