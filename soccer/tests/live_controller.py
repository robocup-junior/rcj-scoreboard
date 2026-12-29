"""A game controller as the live feed API sees it, for its tests."""

import datetime as dt
import json
from pathlib import Path

from soccer.models import ControllerUpdate, LiveFeedToken, Match
from soccer.services.live_feed import confirm_final

FIXTURES = Path(__file__).parent / "fixtures" / "live_feed"
URL = "/api/v1/live/events/"
BASE = dt.datetime(2026, 6, 18, 10, 15, tzinfo=dt.UTC)  # past: a later time is cut to now


def fixture(name):
    return [json.loads(line) for line in (FIXTURES / name).read_text().splitlines() if line]


def mint(tournament, user, **limits):
    return LiveFeedToken.mint(
        tournament=tournament, created_by=user, label="GC", ttl=dt.timedelta(hours=4), **limits
    )


def body(seq=1, *, session="9f0c", kind="match", code="", field="", teams=(), **fields):
    return {
        "v": 1,
        "source": "test-gc",
        "event_id": f"test-gc-{session}-{seq}",
        "seq": seq,
        "sent_at": (BASE + dt.timedelta(seconds=seq)).isoformat(),
        "subject": {"kind": kind, "match_code": code, "field": field, "teams": list(teams)},
        "state": "running",
        "final": False,
        **fields,
    }


def sides(match, *, swap=False):
    home, away = (match.away_team, match.home_team) if swap else (match.home_team, match.away_team)
    return [{"side": "home", "name": home.name}, {"side": "away", "name": away.name}]


def send(client, secret, payload, **extra):
    data = payload if isinstance(payload, str | bytes) else json.dumps(payload)
    return client.post(
        URL,
        data=data,
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {secret}",
        **extra,
    )


def staged_then_confirmed(match, host):
    """The waiting final leaves the match alone until the host confirms it."""
    event = ControllerUpdate.objects.get(match=match, is_final=True)
    assert event.final_state == ControllerUpdate.Final.STAGED
    match.refresh_from_db()
    assert match.status == Match.Status.SCHEDULED
    assert confirm_final(event, host=host)
    match.refresh_from_db()
    return match
