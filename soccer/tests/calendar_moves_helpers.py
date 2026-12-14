"""Calendar world, request helpers and fixtures shared by the ``test_calendar_moves*`` modules."""

import datetime
import json

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import TeamEvent
from core.tests.factories import TeamFactory
from soccer.tests.factories import MatchFactory
from soccer.tests.scheduling_helpers import at, open_field, slot_25
from tests.calendar_tokens import with_tokens

MIN25 = datetime.timedelta(minutes=25)


def api(name, tournament):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug})


def minutes(h, m=0):
    return h * 60 + m


def play(stage, tournament, start, field, home, away, **kwargs):
    return MatchFactory(
        stage=stage,
        home_team=home,
        away_team=away,
        scheduled_start=at(tournament, *start),
        field=field,
        duration=MIN25,
        **kwargs,
    )


def _world(tournament, league, stage):
    slot_25(tournament)
    f1 = open_field(tournament, name="Table 1")
    f2 = open_field(tournament, name="Table 2")
    teams = {n: TeamFactory(league=league, name=n) for n in "ABCDEF"}
    w = type("W", (), {})()
    w.t, w.league, w.stage, w.f1, w.f2, w.teams = tournament, league, stage, f1, f2, teams
    # m (C-D) at 09:00 on Table 2; o (A-B) at 09:00 on Table 1: the swap target;
    # x (C-E) at 09:50 on Table 1: C is busy there, so Table 2 at 09:50 is red for m.
    w.m = play(stage, tournament, (9, 0), f2, teams["C"], teams["D"])
    w.o = play(stage, tournament, (9, 0), f1, teams["A"], teams["B"])
    w.x = play(stage, tournament, (9, 50), f1, teams["C"], teams["E"])
    return w


@pytest.fixture
def w(tournament, league, stage):
    return _world(tournament, league, stage)


def marks(host_client, w, match, **extra):
    day = w.t.start_date.isoformat()
    r = host_client.get(
        api("calendar_marks", w.t), {"kind": "match", "id": match.pk, "days": day, **extra}
    )
    assert r.status_code == 200, r.content
    data = r.json()
    return data, {(m["table"], m["start"]): m for m in data["marks"]}


def post(client, url, payload):
    return client.post(
        url, json.dumps(with_tokens(payload, client, url)), content_type="application/json"
    )


def move_payload(w, match, start, field, **extra):
    match.refresh_from_db()
    day = w.t.start_date.isoformat()
    return {
        "match": match.pk,
        "version": match.version,
        "start": f"{day}T{start}",
        "table": field.pk,
        **extra,
    }


def swap_payload(a, b, **extra):
    a.refresh_from_db()
    b.refresh_from_db()
    return {"a": a.pk, "b": b.pk, "versions": {"a": a.version, "b": b.version}, **extra}


@pytest.fixture
def interview(w, tournament):
    event = TeamEvent.objects.create(
        tournament=tournament,
        name="Interview",
        kind="interview",
        starts_at=at(tournament, 14),
        ends_at=at(tournament, 14, 30),
        published_at=timezone.now(),
    )
    event.teams.set([w.teams["D"]])
    return event


def unplace_payload(match, **extra):
    match.refresh_from_db()
    return {"match": match.pk, "version": match.version, **extra}


def shift_body(w, matches, minutes, **extra):
    rows = []
    for m in matches:
        m.refresh_from_db()
        rows.append({"id": m.pk, "version": m.version})
    return {"matches": rows, "minutes": minutes, **extra}


def resolve(client, match, confirm=None):
    """The match panel's Schedule automatically for ``match`` (at its version in memory)."""
    payload = {"match": match.pk, "version": match.version}
    if confirm is not None:
        payload["confirm"] = confirm
    return post(client, api("calendar_resolve", match.stage.league.tournament), payload)


def set_importance(client, match, choice):
    """The match panel's Important pick list for ``match``, at its current version."""
    match.refresh_from_db()
    payload = {"match": match.pk, "version": match.version, "importance": choice}
    return post(client, api("calendar_importance", match.stage.league.tournament), payload)
