"""The Rescue stage's Runs page: rounds per stage, generate or import, preview on the calendar,
drag, save, judges; and the calendar's label of a run."""

import io
import json
import zoneinfo
from datetime import date, datetime, time, timedelta

import pytest
from auditlog.models import LogEntry
from django.contrib.messages import get_messages
from django.db import connection
from django.test.utils import CaptureQueriesContext

from core.calendar.page import build_calendar_data
from core.mixins import staff_snapshot
from core.tests.factories import TeamFactory, TournamentFactory, UserFactory
from rescue import schedule_plan
from rescue.calendar_moves import evaluate_run_move
from rescue.constants import RESCUE_STAGE_TYPE_LINE, RESCUE_STAGE_TYPE_SIMULATION
from rescue.models import RescueRound, RescueRun, RunPerson
from rescue.tests.factories import (
    RescueFieldFactory,
    RescueMapFactory,
    RescueRoundFactory,
    RescueRunFactory,
)
from rescue.tests.views_helpers import (
    _judge_url,
    _rescue_league,
    _run_stage,
    _runs_url,
    _staff,
)
from tests.helpers import event, give_permission, pick_rows
from tests.world import module_world

pytestmark = pytest.mark.django_db

DAY = date(2026, 7, 17)


class World:
    """A Line stage with 4 teams, 2 rounds of 12 minutes, 2 fields and 2 maps."""

    def __init__(
        self, client=None, *, teams=4, rounds=2, fields=2, stage_type=RESCUE_STAGE_TYPE_LINE
    ):
        self.t = TournamentFactory(is_public=False, start_date=DAY, end_date=DAY + timedelta(1))
        self.tz = zoneinfo.ZoneInfo(self.t.timezone)
        self.stage = _run_stage(self.t, stage_type=stage_type)
        self.teams = [TeamFactory(league=self.stage.league, name=f"Team {i}") for i in range(teams)]
        self.rounds = [
            RescueRoundFactory(stage=self.stage, name=f"R{i + 1}") for i in range(rounds)
        ]
        self.fields = [
            RescueFieldFactory(tournament=self.t, name=f"F{i + 1}") for i in range(fields)
        ]
        self.maps = (
            []
            if stage_type == RESCUE_STAGE_TYPE_SIMULATION
            else [RescueMapFactory(stage=self.stage, name=f"Map {i + 1}") for i in range(rounds)]
        )
        self.user = _staff(self.t, "rescue.committee")
        if client is not None:
            self.login(client)

    def login(self, client):
        self.client = client
        client.force_login(self.user)
        return self

    @property
    def url(self):
        return _runs_url(self.t, self.stage.league, self.stage)

    def at(self, hour, minute=0):
        return datetime.combine(DAY, time(hour, minute), tzinfo=self.tz)

    def generate(self, **extra):
        data = {
            "action": "generate",
            "teams": [t.pk for t in self.teams],
            "rounds": [r.pk for r in self.rounds],
            "fields_": [f.pk for f in self.fields],
            "maps": [m.pk for m in self.maps],
            "break_minutes": 0,
            "start_time": f"{DAY}T09:00",
            "schedule_mode": "scrambled",
            **extra,
        }
        self.previewed = self.client.post(self.url, data)
        return self.previewed

    def save(self, items, source="generated", plan_state=None):
        return self.client.post(
            self.url,
            {
                "action": "save",
                "source": source,
                "items": json.dumps(items),
                "plan_state": self.previewed.context["plan_state"]
                if plan_state is None
                else plan_state,
            },
        )


def _items(response):
    assert response.status_code == 200, response.content.decode()[:2000]
    return json.loads(response.context["items_json"])


def build_world():
    return World()


world = module_world(
    build_world
)  # the default stage, built once; a test that needs another builds it


def _csv(*rows):
    header = "Round,Team,Map,Field,StartTime,NormalizationGroupId\n"
    file = io.BytesIO((header + "".join(f"{row}\n" for row in rows)).encode())
    file.name = "runs.csv"
    return file


BAD_FORMS = [  # one of each kind: a number, a time, a pick list
    {"break_minutes": -1},
    {"start_time": ""},
    {"teams": []},
]


def test_rounds_belong_to_their_stage_and_a_round_with_runs_is_not_deleted(client):
    w = World(client, rounds=0)
    technical = _run_stage(w.t, league=w.stage.league, name="Technical challenge")

    client.post(w.url, {"action": "add_rounds", "count": 3, "slot_minutes": 12})
    client.post(
        _runs_url(w.t, w.stage.league, technical),
        {"action": "add_rounds", "count": 1, "slot_minutes": 20},
    )

    rows = RescueRound.objects.filter(stage__league__tournament=w.t).values_list(
        "stage_id", "name", "slot_minutes"
    )
    assert sorted(rows) == sorted(
        [(w.stage.pk, f"R{n}", 12) for n in (1, 2, 3)] + [(technical.pk, "R1", 20)]
    )
    # A generated run lasts its own round's run length.
    w.rounds = list(w.stage.rescue_rounds.order_by("name"))[:2]
    w.maps = [RescueMapFactory(stage=w.stage, name=f"Map {n}") for n in (1, 2)]
    w.rounds[1].slot_minutes = 30
    w.rounds[1].save()
    lengths = {
        (it["label"].split(" · ")[0], minutes)
        for it in _items(w.generate())
        for minutes in [
            (datetime.fromisoformat(it["end"]) - datetime.fromisoformat(it["start"])).seconds // 60
        ]
    }
    assert lengths == {("R1", 12), ("R2", 30)}
    # R1 holds a run: deleting it is refused, an empty round goes
    RescueRunFactory(stage=w.stage, round=w.rounds[0], field=w.fields[0], map=w.maps[0])
    client.post(w.url, {"action": "delete_round", "round": w.rounds[0].pk})
    client.post(w.url, {"action": "delete_round", "round": w.rounds[1].pk})
    assert list(w.stage.rescue_rounds.values_list("name", flat=True).order_by("name")) == [
        "R1",
        "R3",
    ]


def test_the_preview_writes_nothing_until_save_and_is_saved_once_as_dragged(client, world):
    w = world.login(client)
    other = RescueFieldFactory(tournament=w.t, name="Maze 1")
    other.leagues.add(_rescue_league(w.t, abbrev="RM"))
    entries = LogEntry.objects.count()

    preview = w.generate()

    tables = preview.context["mini"]["data"]["tables"]
    assert {t["name"] for t in tables} == {"F1", "F2"}  # only this league's fields
    items = _items(preview)
    assert len(items) == 8  # 4 teams x 2 rounds
    assert not RescueRun.objects.exists() and LogEntry.objects.count() == entries
    client.post(w.url, {"action": "save", "source": "generated", "items": json.dumps(items)})
    assert not RescueRun.objects.exists(), "a post without the preview's state saves nothing"

    moved = items[0]
    moved["start"], moved["end"] = f"{DAY}T15:00", f"{DAY}T15:12"
    moved["table"] = next(f.pk for f in w.fields if f.pk != moved["table"])
    checked = client.post(w.url, {"action": "save", "probe": "1", "items": json.dumps(items)})
    assert checked.status_code == 200
    assert checked.json()["items"][0]["when"].endswith("15:00-15:12 BST")  # July in London
    assert not RescueRun.objects.exists()  # a check writes nothing

    state = preview.context["plan_state"]
    assert w.save(items, plan_state=state).status_code == 302
    run = RescueRun.objects.get(team_id=moved["team"], round_id=moved["round"])
    assert (run.start_time, run.field_id) == (w.at(15), moved["table"])  # where it was dropped
    runs = RescueRun.objects.filter(stage=w.stage).order_by("pk")
    # Neither preview nor check took a number.
    assert list(runs.values_list("number", "code")) == [
        (i, f"{w.stage.league.abbrev}#{w.stage.order}:{i:02d}") for i in range(1, 9)
    ]

    second = w.save(items, plan_state=state)  # a double click, a reload of the saved page
    assert second.status_code == 302 and runs.count() == 8
    assert "already saved" in " ".join(str(m) for m in get_messages(second.wsgi_request))

    stale = w.generate()
    RescueRunFactory(stage=w.stage, field=w.fields[0])  # someone adds a run in another tab
    assert w.save(_items(stale), plan_state=stale.context["plan_state"]).status_code == 302
    assert runs.count() == 9, "a preview made before the runs changed is refused"


def _planned(w, n, judge=None):
    """``n`` proposed runs of 12 minutes, 5 minutes apart, so each clashes with the next ones."""
    return [
        schedule_plan.Planned(
            round=w.rounds[i % 2],
            team=w.teams[i % 4],
            field=w.fields[i % 2],
            map=w.maps[0],
            start=w.at(9) + timedelta(minutes=5 * i),
            judge=judge if i % 3 != 1 else None,
        )
        for i in range(n)
    ]


def test_the_check_before_saving_says_what_the_saved_runs_clash_with(world):
    """Proposed runs on each other and on a saved run, an Avoid period and a calendar item, some
    without a judge: the check reads only, asks as much for 24 runs as for one, and says what the
    move check says of the runs once they are saved."""
    w = world
    jo = UserFactory(first_name="Jo", last_name="Judge")
    first = _run_stage(w.t, league=w.stage.league, name="Before", order=w.stage.order - 1)
    there = RescueRunFactory(stage=first, team=w.teams[0], field=w.fields[1], start_time=w.at(9))
    RunPerson.objects.create(run=there, user=jo, role="rescue.judge")
    event(
        w.t,
        name="Lunch",
        leagues=[w.stage.league],
        scheduling="avoid",
        starts_at=w.at(9),
        ends_at=w.at(9, 20),
    )
    photos = event(
        w.t,
        name="Photos",
        teams=[w.teams[1]],
        field=w.fields[0],
        starts_at=w.at(9),
        ends_at=w.at(9, 20),
    )
    photos.staff_users.add(jo)
    sent = []
    for n in (1, 24):
        with CaptureQueriesContext(connection) as ctx:
            schedule_plan.check(w.stage, _planned(w, n, jo))
        assert not [q["sql"] for q in ctx if not q["sql"].startswith("SELECT")]
        sent.append(len(ctx))
    assert sent[0] == sent[1]

    planned = _planned(w, 8, jo)
    schedule_plan.check(w.stage, planned)
    checked = [p.verdict for p in planned]
    runs = schedule_plan.save(w.stage, planned, actor=w.user, imported=False)

    def named(line):
        """The line with each new run called by its label: before the save it has no number."""
        for run, p in zip(runs, planned, strict=True):
            line = line.replace(f"run {run.reference} ({run.team.name})", p.label)
            line = line.replace(f"run {run.reference}", p.label)
        return line

    for run, verdict in zip(runs, checked, strict=True):
        after = evaluate_run_move(run, run.start_time, run.field, resized=True)
        soft = list(dict.fromkeys(named(t) for t in after.soft))
        assert (verdict.soft, verdict.kinds) == (soft, after.kinds)
    assert {kind for v in checked for kind in v.kinds} == {
        "run_location_busy",
        "run_team_busy",
        "run_judge_busy",
        "run_in_avoid_period",
    }
    assert any(f"already has run {there.reference} on F2" in t for v in checked for t in v.soft)


def test_proposed_runs_either_side_of_a_clock_change_clash_as_the_saved_ones_do(world):
    """02:00 becomes 03:00 in Berlin that night: a run of 12 minutes from 01:55 ends at 03:07, so
    it is still on the field when the next one starts at 03:00."""
    w = world
    w.t.timezone = "Europe/Berlin"
    w.t.start_date = w.t.end_date = date(2027, 3, 28)
    w.t.save()
    tz = zoneinfo.ZoneInfo(w.t.timezone)
    planned = _planned(w, 2)
    for p, moment in zip(planned, (time(1, 55), time(3)), strict=True):
        p.start, p.field = datetime.combine(w.t.start_date, moment, tzinfo=tz), w.fields[0]

    schedule_plan.check(w.stage, planned)

    assert [row["end"][-5:] for row in schedule_plan.to_json(w.t, planned)] == ["03:07", "03:12"]
    assert ["run_location_busy" in p.verdict.kinds for p in planned] == [True, True]


def test_csv_import_is_previewed_then_saved_and_unknown_names_are_refused(client, world):
    w = world.login(client)
    other = RescueFieldFactory(tournament=w.t, name="Maze 1")
    other.leagues.add(_rescue_league(w.t, abbrev="RM"))
    elsewhere = client.post(
        w.url, {"action": "import_csv", "file": _csv(f"R1,Team 0,Map 1,Maze 1,{DAY}T10:00,1")}
    )
    # a run on another league's field keeps its column
    tables = elsewhere.context["mini"]["data"]["tables"]
    assert {t["name"] for t in tables} == {"F1", "F2", "Maze 1"}

    w.previewed = client.post(
        w.url, {"action": "import_csv", "file": _csv(f"R1,Team 0,Map 1,F1,{DAY}T10:00,1")}
    )
    items = _items(w.previewed)
    assert not RescueRun.objects.exists()
    w.save(items, source="csv")
    run = RescueRun.objects.get()
    assert (run.round, run.team.name, run.start_time) == (w.rounds[0], "Team 0", w.at(10))

    bad = client.post(
        w.url, {"action": "import_csv", "file": _csv(f"R9,Nobody,Map 1,F1,{DAY}T10:00,1")}
    )
    assert bad.status_code == 400
    assert "unknown round" in bad.content.decode()


def test_a_judge_seated_while_scheduling_or_later_is_flagged_when_double_booked(client, world):
    w = world.login(client)
    jo = UserFactory(first_name="Jo", last_name="Judge")
    give_permission(jo, w.t, "rescue.judge")

    # One judge for both fields: the runs that start together clash on Jo.
    items = _items(w.generate(judges=[jo.pk]))
    assert all(it["judge"] == str(jo.pk) for it in items)
    assert any("Jo Judge is already on" in r for it in items for r in it["reasons"])
    w.save(items)
    assert RunPerson.objects.filter(user=jo, role="rescue.judge").count() == 8
    page = client.get(w.url).content.decode()
    assert "judge busy" in page

    # Later, in bulk on the runs list: the ticked runs get the judge; nobody is not refused.
    later = [
        RescueRunFactory(
            stage=w.stage,
            round=w.rounds[1],
            team=w.teams[0],
            field=f,
            map=w.maps[0],
            start_time=w.at(16),
        )
        for f in w.fields
    ]
    other = RescueRunFactory(stage=w.stage, field=w.fields[0], map=w.maps[0])  # nobody is seated
    assert "no judge" in client.get(w.url).content.decode()
    response = client.post(
        w.url, {"action": "assign_judge", "judge": jo.pk, "run_id": [r.pk for r in later]}
    )
    assert {r.run_id for r in RunPerson.objects.filter(run__in=later, user=jo)} == {
        r.pk for r in later
    }
    texts = [str(m) for m in get_messages(response.wsgi_request)]
    assert any(t.startswith("Judge busy:") and "Jo Judge is already on" in t for t in texts)

    # The calendar labels a run with its number, round and team.
    data = build_calendar_data(w.t, staff_snapshot(w.user, w.t))
    item = next(m for m in data["matches"] if m["kind"] == "run" and m["id"] == later[0].pk)
    assert (item["code"], item["home"]) == (f"#{later[0].reference} · R2", "Team 0")

    # The seated judge opens the judge screen of their run only.
    client.force_login(jo)
    assert client.get(_judge_url(w.stage, later[0])).status_code == 200
    assert client.get(_judge_url(w.stage, other)).status_code == 403


def test_the_generator_lists_and_deals_rounds_fields_and_maps_in_natural_order(client):
    """R2 before R10, Line 2 before Line 10, Map 2 before Map 10: in its lists, in the order the
    rounds are played and the fields and maps are dealt, and in the preview."""
    w = World(client, teams=2, rounds=0, fields=0)
    r10, r2 = w.rounds = [RescueRoundFactory(stage=w.stage, name=n) for n in ("R10", "R2")]
    f10, f2 = w.fields = [RescueFieldFactory(tournament=w.t, name=n) for n in ("Line 10", "Line 2")]
    m10, m2 = w.maps = [RescueMapFactory(stage=w.stage, name=n) for n in ("Map 10", "Map 2")]
    page = client.get(w.url).content.decode()
    for name, natural in (("rounds", (r2, r10)), ("fields_", (f2, f10)), ("maps", (m2, m10))):
        assert [value for value, _, _ in pick_rows(page, name)] == [str(o.pk) for o in natural]

    items = _items(w.generate())

    assert [(i["round"], i["table"], i["map"]) for i in items] == [
        (r2.pk, f2.pk, m2.pk),
        (r2.pk, f10.pk, m10.pk),
        (r10.pk, f2.pk, m2.pk),
        (r10.pk, f10.pk, m10.pk),
    ]
