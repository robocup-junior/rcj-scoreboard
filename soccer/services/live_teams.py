"""Which teams play in a match, as its live score shows it (``LiveState.home_team``/``away_team``).

They are the planned teams until somebody says otherwise: the game controller with the ids it
sends, or an organizer on the Controllers tab of the Live section or while changing the planned teams. The last word
counts. It holds for the live score of this one match; the plan, the standings and the result do
not follow it.
"""

from __future__ import annotations

from auditlog.models import LogEntry
from django.db import transaction

from core.activity.audit import log_change
from core.concurrency import snapshot_token
from core.models import Team
from soccer.models import ControllerUpdate, LiveState, Match
from soccer.publish.snapshot import public_teams, turned
from soccer.services import live_push


def planned(state: LiveState) -> tuple:
    """The match's teams, each on the side that has its goals."""
    plan = (state.match.home_team_id, state.match.away_team_id)
    return plan[::-1] if turned(plan, state.teams) else plan


def set_teams(state: LiveState, teams, *, actor) -> None:
    """``state`` (locked, saved by the caller) goes on with these teams."""
    before, state.follows_plan = state.teams, False
    if tuple(teams) == before:
        return
    state.home_team_id, state.away_team_id = teams
    names = Team.objects.in_bulk([pk for pk in (*before, *teams) if pk])

    def text(pair):
        return " vs ".join(names[pk].name if pk in names else "?" for pk in pair)

    log_change(
        state.match,
        action=LogEntry.Action.UPDATE,
        actor=actor,
        changes={"teams in the live score": [text(before), text(teams)]},
    )


def token(state: LiveState) -> str:
    return snapshot_token(state, [state.teams])


@transaction.atomic
def show(state: LiveState, teams, *, host) -> None:
    """An organizer says who plays. A waiting final result of the teams shown until now was played
    by these teams; one of other teams is another matter."""
    state = (
        LiveState.objects.select_for_update(of=("self",)).select_related("match").get(pk=state.pk)
    )
    before = state.teams
    set_teams(state, teams, actor=host)
    state.save(update_fields=["home_team", "away_team", "follows_plan"])
    new = dict(zip(before, teams, strict=True))
    for final in ControllerUpdate.objects.filter(
        match=state.match_id, is_final=True, final_state=ControllerUpdate.Final.STAGED
    ):
        if set(final.teams) == set(before):
            final.home_team_id, final.away_team_id = (new[team] for team in final.teams)
            final.save(update_fields=["home_team", "away_team"])
    live_push.push(state.match_id)


def follow_plan(match: Match, *, host) -> None:
    """The planned teams that ``match`` just got play in it: as soon as the public sees them."""
    LiveState.objects.filter(match=match).update(follows_plan=True)
    if set(public_teams(match)) == {match.home_team_id, match.away_team_id}:
        published([match], host=host)


def published(matches, *, host) -> None:
    """Tell the open pages, and keep what an organizer said while changing the teams."""
    states = LiveState.objects.filter(match__in=matches).select_related("match")
    for state in states:
        if state.follows_plan:
            show(state, planned(state), host=host)
        else:
            live_push.push(state.match_id)
