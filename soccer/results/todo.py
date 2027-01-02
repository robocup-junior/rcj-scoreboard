"""The to-dos about live events: a result they disagree with, a goal that came late from a replaced
phone, two goals within seconds.

``soccer.todo`` calls this where a league's stage items are built.
"""

from __future__ import annotations

from django.urls import reverse

from core.roles import Cap
from core.setup.todo import PHASE_STAGES
from core.setup.todo_rules import RESULTS, TodoKind
from soccer.models import Match
from soccer.services.live_timeline import clock, goal_text

KINDS = (
    TodoKind(
        "live_mismatch",
        "The live score ends on another result",
        RESULTS,
        since="the last live score arrived",
    ),
    TodoKind(
        "late_goal",
        "A goal of a replaced phone arrived late",
        RESULTS,
        since="the goal arrived",
    ),
    TodoKind(
        "double_goal",
        "Two goals of one team within seconds",
        RESULTS,
        since="the second goal",
    ),
)


def live_mismatch_items(league, ctx, matches) -> list:
    """ "Check the result of match 12": the phone's late events end on another score."""
    return [
        ctx.item(
            # With the score: a dismissed item comes back when later events change it.
            key=(
                f"league:{league.pk}:live_mismatch:{match.pk}:{match.live_home}-{match.live_away}"
            ),
            league=league,
            stage=match.stage,
            phase=PHASE_STAGES,
            step="live_mismatch",
            since=match.live_received,
            title=f"Check the result of match {match.code}",
            hint=(
                f"The saved result is {match.home_goals}:{match.away_goals}. What the "
                f"referee's phone sent later ends at {match.live_home}:{match.live_away}. "
                "Correct the result, or dismiss this if it is right."
            ),
            url=reverse(
                "soccer:match_edit",
                kwargs={"slug": ctx.tournament.slug, "number": match.number},
            ),
            cap=Cap.RESULTS_CORRECT,
            required=False,
            during_event=True,
            due=None,
            done=False,
        )
        for match in matches
        if match.stage.league_id == league.pk
    ]


def late_goal_items(league, ctx, matches) -> list:
    """ "A goal of match 12 arrived late": the match had gone on with another phone without it."""
    return [
        ctx.item(
            # With the newest arrival: a dismissed item comes back when another goal comes late.
            key=f"league:{league.pk}:late_goal:{match.pk}:{match.late_goals[-1].event_id}",
            league=league,
            stage=match.stage,
            phase=PHASE_STAGES,
            step="late_goal",
            since=match.late_goals[-1].received_at,
            title=f"A goal of match {match.code} arrived late",
            hint=(
                "Another phone had gone on with the match without it: "
                f"{', '.join(_late_goal(event, match) for event in match.late_goals)}. "
                "Compare with the timeline on the match page. "
                f"{_FIX[match.status]}, or dismiss this if the score already has it."
            ),
            url=reverse(
                "soccer:match_edit",
                kwargs={"slug": ctx.tournament.slug, "number": match.number},
            )
            + "#timeline",
            cap=Cap.RESULTS_CORRECT,
            required=False,
            during_event=True,
            due=None,
            done=False,
        )
        for match in matches
        if match.stage.league_id == league.pk
    ]


_FIX = {
    Match.Status.SCHEDULED: "Ask the referee to correct the score in the app",
    Match.Status.COMPLETED: "Correct the result",
}


def _late_goal(event, match):
    return f"{goal_text(event, match)} at {clock(event)} on the match clock"


def double_goal_items(league, ctx, pairs) -> list:
    """ "Check two goals in match 12": one team scored twice within seconds."""
    return [
        ctx.item(
            key=f"league:{league.pk}:double_goal:{later.match_id}:{later.event_id}",
            league=league,
            stage=later.match.stage,
            phase=PHASE_STAGES,
            step="double_goal",
            since=later.received_at,
            title=f"Check two goals in match {later.match.code}",
            hint=(
                f"The {later.data['side']} team scored twice within "
                f"{_seconds(abs(later.at - earlier.at))}: {_goal(earlier)}, then {_goal(later)}. "
                "Both goals count. The referee is asked in the app; "
                "dismiss this if both are right."
            ),
            url=reverse(
                "soccer:match_edit",
                kwargs={"slug": ctx.tournament.slug, "number": later.match.number},
            ),
            cap=Cap.RESULTS_CORRECT,
            required=False,
            during_event=True,
            due=None,
            done=False,
        )
        for earlier, later in pairs
        if later.match.stage.league_id == league.pk
    ]


def _goal(event):
    return f"{event.home}:{event.away} at {clock(event)} on the match clock"


def _seconds(gap):
    return f"{gap.total_seconds():.1f} seconds"
