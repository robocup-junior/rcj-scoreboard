"""A game controller as the live feed API sees it, for its tests."""

import datetime as dt
import json
from pathlib import Path

from soccer.models import ControllerUpdate, LiveFeedToken, Match
from soccer.services.live_feed import confirm_final

FIXTURES = Path(__file__).parent / "fixtures" / "live_feed"
URL = "/api/v1/live/events/"
BASE = dt.datetime(2026, 6, 18, 10, 15, tzinfo=dt.UTC)  # past: a later time is cut to now


def fixture(name, match):
    """The recorded updates, about ``match``."""
    lines = [json.loads(line) for line in (FIXTURES / name).read_text().splitlines() if line]
    return [line | {"subject": subject(match)} for line in lines]


def mint(tournament, user, **limits):
    return LiveFeedToken.mint(
        tournament=tournament, created_by=user, label="GC", ttl=dt.timedelta(hours=4), **limits
    )


def subject(match, *, swap=False):
    """The ids as the controller loaded them; ``swap``: its home side is the match's away team."""
    teams = [match.home_team_id, match.away_team_id] if match else [2, 3]
    home, away = reversed(teams) if swap else teams
    return {"match_id": match.pk if match else 1, "home": home, "away": away}


def body(match, seq=1, *, session="9f0c", swap=False, **fields):
    return {
        "v": 1,
        "source": "test-gc",
        "event_id": f"test-gc-{session}-{seq}",
        "seq": seq,
        "sent_at": (BASE + dt.timedelta(seconds=seq)).isoformat(),
        "subject": subject(match, swap=swap),
        "state": "running",
        "final": False,
        **fields,
    }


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
