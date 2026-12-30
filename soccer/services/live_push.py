"""The live state of a match as public pages see it, and its way to them.

Every change is sent through PostgreSQL's NOTIFY, so all web processes hear it, whichever one
the phone reached (``soccer.services.live_socket`` passes it on). Pages without a WebSocket read the same
states from ``soccer.views.live``.
"""

from __future__ import annotations

import datetime
import json

from django.core import signing
from django.db import connection, transaction
from django.utils import timezone

from soccer.models import LiveState, Match
from soccer.publish.snapshot import (
    another_team_played,
    cancelled_in_public,
    public_teams,
    published_view,
    turned,
)
from soccer.results.scoring import result_text

CHANNEL = "soccer_live"
#: A phone silent for this long is no longer followed.
FOLLOWED_FOR = datetime.timedelta(hours=12)
#: A match heard from this recently is still being played, whatever the schedule says.
PLAYING_FOR = datetime.timedelta(minutes=10)
#: How long a page follows the scores before the server checks again that it may see them.
#: Its connection may last as long again, so losing access counts within the hour.
PASS_MAX_AGE = datetime.timedelta(minutes=30)
_PASS_SALT = "soccer.live"


def _ms(moment) -> int:
    return int(moment.timestamp() * 1000)


def _state(live) -> dict | None:
    """What the public may see of ``live``: None while its match is not shown as it is played."""
    match = live.match
    if not match.is_published or cancelled_in_public(match):
        return None
    has_result = match.status in Match.REPORTED_STATUSES
    if has_result and another_team_played(match):
        return None
    shown = public_teams(match)
    others_play = set(live.teams) != set(shown)
    if others_play and set(live.teams) == {match.home_team_id, match.away_team_id}:
        return None  # the change of teams waits for Publish
    names = [team.name if team else "?" for team in (live.home_team, live.away_team)]
    goals = [live.home, live.away]
    if turned(live.teams, shown):
        names.reverse()
        goals.reverse()
    return {
        "id": match.pk,
        "home": goals[0],
        "away": goals[1],
        # Who plays, if they are not the teams that the page has in this match.
        "teams": names if others_play and not has_result else None,
        "stage": live.game_stage,
        "ms": live.game_ms,
        "left": live.remaining_ms,
        # Game controllers count down; some (SSL) never send the time played.
        "down": live.source == LiveState.Source.CONTROLLER and live.remaining_ms is not None,
        "running": live.running,
        "as_of": _ms(live.as_of),
        "seen": _ms(live.last_seen),
        "final": (
            # A forfeit may have no goals: its status says it is over.
            result_text(match, match.stage.league.goal_diff_cap) or match.get_status_display()
            if has_result
            else None
        ),
    }


def followed():
    """The live scores that somebody has reported lately."""
    return LiveState.objects.filter(last_seen__gt=timezone.now() - FOLLOWED_FOR).select_related(
        "match__stage__league", "home_team", "away_team"
    )


def states_of(tournament) -> list[dict]:
    rows = followed().filter(match__stage__league__tournament=tournament)
    return [state for live in rows if (state := _state(live))]


def playing_now(tournament) -> dict[int, int | None]:
    """The matches that have started and have no result yet, late and early ones included,
    each with the field it holds in the published schedule."""
    heard_after = _ms(timezone.now() - PLAYING_FOR)
    started = [
        state["id"]
        for state in states_of(tournament)
        if state["final"] is None
        and state["seen"] > heard_after
        and (state["running"] or state["ms"] > 0 or (state["down"] and state["stage"] != "pre"))
    ]
    return {
        match.pk: match.field_id for match in published_view(Match.objects.filter(pk__in=started))
    }


def all_states() -> dict[int, dict[int, dict]]:
    """``{tournament pk: {match pk: state}}``."""
    found = {}
    for live in followed():
        if state := _state(live):
            found.setdefault(live.match.stage.league.tournament_id, {})[state["id"]] = state
    return found


def push(match_pk):
    """Tell every web process the match's current state; sent when the transaction commits."""
    if connection.vendor != "postgresql":
        return
    with transaction.atomic(), connection.cursor() as cursor:
        # The row lock keeps an older state from being sent after a newer one.
        live = (
            LiveState.objects.select_for_update(of=("self",))
            .select_related("match__stage__league")
            .filter(match=match_pk)
            .first()
        )
        if live is None:
            return
        followed = live.last_seen > timezone.now() - FOLLOWED_FOR
        message = {
            "tournament": live.match.stage.league.tournament_id,
            "id": match_pk,
            "state": _state(live) if followed else None,
        }
        cursor.execute("SELECT pg_notify(%s, %s)", [CHANNEL, json.dumps(message)])


def live_pass(tournament) -> str:
    """Lets a page that the server showed follow the tournament's scores for ``PASS_MAX_AGE``."""
    return signing.dumps(tournament.pk, salt=_PASS_SALT)


def tournament_of_pass(text) -> int | None:
    try:
        return signing.loads(text, salt=_PASS_SALT, max_age=PASS_MAX_AGE)
    except signing.BadSignature:
        return None
