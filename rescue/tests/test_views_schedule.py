"""The Rescue stage's Runs page: rounds per stage, generate or import, preview on the calendar,
drag, save, judges; and the calendar's label of a run."""

import io
import json
import zoneinfo
from datetime import date, datetime, time, timedelta

import pytest
from auditlog.models import LogEntry
from django.contrib.messages import get_messages
from django.urls import reverse

from core.calendar.page import build_calendar_data
from core.mixins import staff_snapshot
from core.models import TeamEvent
from core.tests.factories import TeamFactory, TournamentFactory, UserFactory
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
from tests.helpers import give_permission, pick_rows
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


def _change_time_block(response):
    html = response.content.decode()
    return html[html.index("data-map-change") :].split(">", 1)[0]


def _starts(response):
    return sorted({i["start"][11:] for i in _items(response)})


def _csv(*rows):
    header = "Round,Team,Map,Field,StartTime,NormalizationGroupId\n"
    file = io.BytesIO((header + "".join(f"{row}\n" for row in rows)).encode())
    file.name = "runs.csv"
    return file


@pytest.mark.sweep
def test_the_generator_form_takes_its_start_from_the_tournament_and_flags_the_night(client, world):
    w = world.login(client)
    # a run in the night on a field without hours is flagged, not clipped
    items = _items(w.generate(start_time=f"{DAY}T23:00"))
    assert any(it["start"].startswith(f"{DAY}T23:") for it in items)
    assert any("is in the night" in r for it in items for r in it["reasons"])
    morning = _items(w.generate(start_time=f"{DAY}T09:00"))
    assert not any("is in the night" in r for it in morning for r in it["reasons"])

    w.t.day_starts_at, w.t.day_ends_at = time(8, 30), time(18)
    w.t.save()
    form = client.get(w.url).context["generator_form"]
    assert 'value="2026-07-17T08:30"' in str(form["start_time"])
    assert form["maps"].value() == [m.pk for m in w.maps]
    # a typed first run is used and kept in the form
    response = w.generate(start_time=f"{DAY}T10:30")
    assert min(it["start"] for it in _items(response)).startswith(f"{DAY}T10:30")
    assert response.context["generator_form"]["start_time"].value() == f"{DAY}T10:30"


BAD_FORMS = [  # one of each kind: a number, a time, a pick list
    {"break_minutes": -1},
    {"start_time": ""},
    {"teams": []},
]


@pytest.mark.sweep
def test_the_map_change_time_is_asked_only_when_a_field_changes_its_map(client):
    w = World(client, rounds=3, fields=2)  # 3 maps move between rounds
    assert "hidden" not in _change_time_block(client.get(w.url))
    first = w.generate()
    assert "hidden" not in _change_time_block(first)
    assert len({i["start"][:10] for i in _items(first)}) == 1
    # empty: the break alone; set: each later round waits 45 minutes to rebuild a field
    assert _starts(first) == ["09:00", "09:12", "09:25", "09:37", "09:50", "10:02"]
    later = w.generate(map_change_minutes=45)
    assert _starts(later) == ["09:00", "09:12", "10:10", "10:22", "11:20", "11:32"]
    assert w.generate(map_change_minutes="0").status_code == 200  # typed zero = empty
    assert w.generate(map_change_minutes="-1").status_code == 400
    for bad in BAD_FORMS:  # what the browser checks before posting
        assert w.generate(**bad).status_code == 400, bad
    for maps in ([], [w.maps[0].pk]):  # a map per round
        assert w.generate(maps=maps).status_code == 400, maps
    assert not RescueRun.objects.exists()
    # as many fields as maps: each keeps its map, so the 45 is not asked and not used ...
    w.fields.append(RescueFieldFactory(tournament=w.t, name="F3"))
    kept = w.generate(map_change_minutes=45)
    assert "hidden" in _change_time_block(kept)
    assert _starts(kept) == ["09:00", "09:12", "09:25", "09:37", "09:50", "10:02"]
    # ... unless the schedule is the fixed-map kind
    assert "hidden" not in _change_time_block(w.generate(schedule_mode="fixedMap"))


@pytest.mark.sweep
def test_a_simulation_stage_has_no_map_change_time_and_the_seated_judge_scores_their_run(client):
    w = World(client, teams=4, rounds=3, fields=1, stage_type=RESCUE_STAGE_TYPE_SIMULATION)
    assert "data-map-change" not in client.get(w.url).content.decode()
    response = w.generate(map_change_minutes=45)
    days = {i["start"][:10] for i in _items(response)}
    assert days == {f"{DAY}"}  # the first day: each round follows the last on it
    starts = _starts(response)
    assert starts[0] == "09:00" and len(starts) == 12  # 4 teams x 3 rounds, one field

    run = RescueRunFactory(stage=w.stage, map=None, field=w.fields[0])
    jo = UserFactory()
    give_permission(jo, w.t, "rescue.judge")
    RunPerson.objects.create(run=run, user=jo, role="rescue.judge")
    client.force_login(jo)
    url = reverse(
        "rescue:stage_run_judge_simulation",
        kwargs={
            "slug": w.t.slug,
            "abbrev": w.stage.league.abbrev,
            "pk": w.stage.pk,
            "run_pk": run.pk,
        },
    )

    scored = client.post(url, {"score": 340, "minutes": 7, "seconds": 23})

    run.refresh_from_db()
    assert (run.status, run.score) == (RescueRun.Status.SCORED, 340)
    # Back to the judge screen (the judge has no Runs page), which opens.
    assert scored.status_code == 302 and scored["Location"] == url
    assert client.get(url).status_code == 200
    # Once signed it is locked: the judge is sent back to the screen, nothing changes.
    run.status = RescueRun.Status.SIGNED
    run.save()
    again = client.post(url, {"score": 1, "minutes": 0, "seconds": 0})
    assert again.status_code == 302 and again["Location"] == url
    run.refresh_from_db()
    assert run.score == 340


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


@pytest.mark.parametrize("junk", ["x", "\u00b2", ""])
def test_an_id_that_is_no_number_names_no_round_and_no_run(client, world, junk):
    w = world.login(client)
    for action in ("edit_round", "delete_round"):
        assert client.post(w.url, {"action": action, "round": junk}).status_code == 404
    run = RescueRunFactory(stage=w.stage, field=w.fields[0], map=w.maps[0])
    data = {"action": "delete", "run_id": [junk]}
    assert client.post(w.url, data).status_code == 302
    assert client.post(w.url, {**data, "action": "assign_judge", "judge": junk}).status_code == 302
    assert RescueRun.objects.filter(pk=run.pk).exists()
    # a round named with a digit that is no plain number does not stop new ones
    RescueRoundFactory(stage=w.stage, name="R\u00b2")
    data = {"action": "add_rounds", "count": 1, "slot_minutes": 12}
    assert client.post(w.url, data).status_code == 302
    assert w.stage.rescue_rounds.filter(name=f"R{len(w.rounds) + 1}").exists()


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
    # Preview rolled back both reservations.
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


@pytest.mark.sweep
def test_every_selected_field_is_used_and_an_avoid_lunch_is_skipped(client):
    w = World(client, teams=4, rounds=2, fields=3)
    items = _items(w.generate())
    assert {it["table"] for it in items} == {f.pk for f in w.fields}
    assert len(items) == 8
    TeamEvent.objects.create(
        tournament=w.t,
        name="Lunch",
        kind="lunch",
        scheduling="avoid",
        starts_at=w.at(9, 30),
        ends_at=w.at(10, 30),
    )
    lunch = (w.at(9, 30), w.at(10, 30))
    for it in _items(w.generate()):
        start = datetime.fromisoformat(it["start"]).replace(tzinfo=w.tz)
        end = datetime.fromisoformat(it["end"]).replace(tzinfo=w.tz)
        assert not (start < lunch[1] and lunch[0] < end), it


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


@pytest.mark.sweep
def test_while_a_preview_is_open_the_list_is_unfiltered_and_has_no_paging(
    client, world, monkeypatch
):
    """A filter reloads the page by GET, which has no preview: it would drop the proposed runs
    and every drag and judge pick without a word. A saved filter would hide its bar but still
    cut the list; a page link drops the preview."""
    monkeypatch.setattr("rescue.views.schedule.PAGE_SIZE", 1)
    w = world.login(client)
    for i in range(3):
        RescueRunFactory(stage=w.stage, round=w.rounds[i % 2], field=w.fields[0], map=w.maps[0])
    assert "runs-round" in client.get(w.url).content.decode()
    client.get(w.url + f"?round={w.rounds[0].pk}")  # saved as the user's filter
    filtered = client.get(w.url)
    assert filtered.context["page"].paginator.count == 2 and "Next" in filtered.content.decode()

    previewing = w.generate()

    assert previewing.context["page"].paginator.count == 3
    page = previewing.content.decode()
    assert "Next" not in page and "Proposed runs" in page
    assert "runs-round" not in page and "The filters and the paging wait" in page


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
