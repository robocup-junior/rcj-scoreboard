"""Importing a CatiGoal tournament: read the feed, preview the plan, run it."""

from django.db import transaction

from core.archive import TournamentArchived, lock_tournament
from soccer.catigoal.client import fetch_feed
from soccer.catigoal.committer import ImportConflict, ImportResult, commit_plan
from soccer.catigoal.dto import FeedDTO, parse_feed
from soccer.catigoal.plan import Plan
from soccer.catigoal.planner import build_plan
from soccer.catigoal.snapshot import imported_tournament, load_snapshot


class ImportBlocked(Exception):
    """The feed leaves something open that a parameter of the import has to settle."""


def read_feed(slug, **fetch_options) -> FeedDTO:
    """The published tournament, from the network (outside any lock); raises CatigoalError."""
    return parse_feed(fetch_feed(slug, **fetch_options))


def preview(feed, params) -> Plan:
    """What ``run`` would do now, and in ``Plan.blockers`` why it would refuse."""
    return build_plan(feed, params, load_snapshot(feed.meta.slug))


@transaction.atomic
def run(feed, params, *, actor) -> ImportResult:
    """Plan and write under the tournament lock, so the plan is of the rows it changes.

    Raises ImportBlocked for a choice the host still has to make, and ImportConflict when the
    target is archived, foreign or holds rows the import may not touch.
    """
    _lock_target(feed.meta.slug.upper(), params.region_slug)
    plan = preview(feed, params)
    if plan.has_local_matches and not params.replace_imported:
        raise ImportConflict(
            "This tournament has local non-CatiGoal matches; enable the merge option and try again."
        )
    if plan.blockers:
        _parameter, message = plan.blockers[0]
        raise ImportBlocked(message)
    return commit_plan(plan, params, actor=actor)


def _lock_target(slug, region) -> None:
    tournament = imported_tournament(slug)
    if tournament is None:
        return
    if tournament.region != region:
        raise ImportConflict(
            f"CatiGoal tournament {slug!r} already exists in a different "
            f"region; re-import it from that region."
        )
    try:
        lock_tournament(tournament.pk)
    except TournamentArchived as exc:
        raise ImportConflict(
            f"Tournament {tournament.slug!r} is archived and read-only; unarchive it first."
        ) from exc
