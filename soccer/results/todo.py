"""The to-dos about live events: a result they disagree with, two goals within seconds.

``soccer.todo`` calls this where a league's stage items are built.
"""

from __future__ import annotations

from django.urls import reverse

from core.roles import Cap
from core.setup.todo import PHASE_STAGES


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
            title=f"Check the result of match {match.code}",
            hint=(
                f"The saved result is {match.home_goals}:{match.away_goals}. Events that the "
                f"referee's phone sent later end at {match.live_home}:{match.live_away}. "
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


def double_goal_items(league, ctx, pairs) -> list:
    """ "Check two goals in match 12": one team scored twice within seconds."""
    return [
        ctx.item(
            key=f"league:{league.pk}:double_goal:{later.match_id}:{later.event_id}",
            league=league,
            stage=later.match.stage,
            phase=PHASE_STAGES,
            step="double_goal",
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
    minutes, seconds = divmod(event.game_ms // 1000, 60)
    return f"{event.home}:{event.away} at {minutes}:{seconds:02d} game time"


def _seconds(gap):
    return f"{gap.total_seconds():.1f} seconds"
