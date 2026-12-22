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

pytestmark = pytest.mark.django_db

DAY = date(2026, 7, 17)


class World:
    """A Line stage with 4 teams, 2 rounds of 12 minutes, 2 fields and 2 maps."""

    def __init__(self, client, *, teams=4, rounds=2, fields=2, stage_type=RESCUE_STAGE_TYPE_LINE):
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
        self.client = client
        client.force_login(_staff(self.t, "rescue.committee"))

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


def test_the_generator_starts_on_the_first_day_at_its_start_time_with_every_map(client):
    w = World(client)
    w.t.day_starts_at, w.t.day_ends_at = time(8, 30), time(18)
    w.t.save()
    form = client.get(w.url).context["generator_form"]
    assert 'value="2026-07-17T08:30"' in str(form["start_time"])
    assert form["maps"].value() == [m.pk for m in w.maps]


def _change_time_block(response):
    html = response.content.decode()
    return html[html.index("data-map-change") :].split(">", 1)[0]


def test_the_map_change_time_is_shown_when_a_field_changes_its_map(client):
    w = World(client, rounds=3, fields=2)  # 3 maps
    assert "hidden" not in _change_time_block(client.get(w.url))
    assert "hidden" not in _change_time_block(w.generate())
    # As many fields as maps: each keeps its map, hidden. 4 fields and 3 maps change: shown.
    w.fields.append(RescueFieldFactory(tournament=w.t, name="F3"))
    assert "hidden" in _change_time_block(w.generate())
    w.fields.append(RescueFieldFactory(tournament=w.t, name="F4"))
    assert "hidden" not in _change_time_block(w.generate())


def test_the_map_change_time_is_shown_in_fixed_map_mode_too(client):
    w = World(client, rounds=2, fields=2)  # 2 maps on 2 fields: Scrambled keeps each map
    assert "hidden" in _change_time_block(w.generate())
    assert "hidden" not in _change_time_block(w.generate(schedule_mode="fixedMap"))


def test_a_simulation_stage_has_no_map_change_time_and_plays_its_rounds_on_one_day(client):
    w = World(client, teams=4, rounds=3, fields=1, stage_type=RESCUE_STAGE_TYPE_SIMULATION)
    assert "data-map-change" not in client.get(w.url).content.decode()
    response = w.generate(map_change_minutes=45)
    days = {i["start"][:10] for i in _items(response)}
    assert days == {f"{DAY}"}  # the first day: each round follows the last on it
    starts = sorted({i["start"][11:] for i in _items(response)})
    assert starts[0] == "09:00" and len(starts) == 12  # 4 teams x 3 rounds, one field


def test_a_typed_zero_map_change_time_is_accepted_like_an_empty_one(client):
    w = World(client)
    assert w.generate(map_change_minutes="0").status_code == 200
    assert w.generate(map_change_minutes="-1").status_code == 400


def test_a_run_in_the_night_on_a_field_without_hours_is_flagged_not_clipped(client):
    w = World(client)

    items = _items(w.generate(start_time=f"{DAY}T23:00", break_minutes=0))

    assert any(it["start"].startswith(f"{DAY}T23:") for it in items)  # not clipped
    assert any("is in the night" in r for it in items for r in it["reasons"])
    morning = _items(w.generate(start_time=f"{DAY}T09:00"))
    assert not any("is in the night" in r for it in morning for r in it["reasons"])


def test_an_empty_map_change_time_is_the_break_alone_and_a_set_one_adds_the_gap(client):
    w = World(client, teams=4, rounds=3, fields=2)  # 3 maps move between rounds
    days = lambda response: {i["start"][:10] for i in _items(response)}  # noqa: E731
    first = w.generate()
    assert len(days(first)) == 1
    starts = sorted({i["start"][11:] for i in _items(first)})
    assert starts == ["09:00", "09:12", "09:25", "09:37", "09:50", "10:02"]
    # 45 minutes to rebuild a field: R2 and R3 each wait for it.
    later = sorted({i["start"][11:] for i in _items(w.generate(map_change_minutes=45))})
    assert later == ["09:00", "09:12", "10:10", "10:22", "11:20", "11:32"]
    # With as many fields as maps nothing changes map: the 45 is not asked and not used.
    w.fields.append(RescueFieldFactory(tournament=w.t, name="F3"))
    kept = sorted({i["start"][11:] for i in _items(w.generate(map_change_minutes=45))})
    assert kept == ["09:00", "09:12", "09:25", "09:37", "09:50", "10:02"]


def test_a_typed_first_run_is_used_and_kept_in_the_form(client):
    w = World(client)
    response = w.generate(start_time=f"{DAY}T10:30")
    assert min(it["start"] for it in _items(response)).startswith(f"{DAY}T10:30")
    assert response.context["generator_form"]["start_time"].value() == f"{DAY}T10:30"


def test_rounds_belong_to_their_stage_with_their_own_count_and_run_length(client):
    w = World(client, rounds=0)
    technical = _run_stage(w.t, league=w.stage.league, name="Technical challenge")

    client.post(w.url, {"action": "add_rounds", "count": 3, "slot_minutes": 12})
    client.post(
        _runs_url(w.t, w.stage.league, technical),
        {"action": "add_rounds", "count": 1, "slot_minutes": 20},
    )

    rows = RescueRound.objects.values_list("stage_id", "name", "slot_minutes")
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


def test_a_round_with_runs_is_not_deleted(client):
    w = World(client)
    RescueRunFactory(stage=w.stage, round=w.rounds[0], field=w.fields[0], map=w.maps[0])
    client.post(w.url, {"action": "delete_round", "round": w.rounds[0].pk})
    client.post(w.url, {"action": "delete_round", "round": w.rounds[1].pk})
    assert list(w.stage.rescue_rounds.values_list("name", flat=True)) == ["R1"]


def test_the_preview_writes_nothing_until_save(client):
    w = World(client)
    entries = LogEntry.objects.count()

    items = _items(w.generate())

    assert len(items) == 8  # 4 teams x 2 rounds
    assert not RescueRun.objects.exists() and LogEntry.objects.count() == entries
    response = w.save(items)
    assert response.status_code == 302
    runs = RescueRun.objects.filter(stage=w.stage).order_by("pk")
    # Preview rolled back both reservations.
    assert list(runs.values_list("number", "code")) == [
        (i, f"{w.stage.league.abbrev}#{w.stage.order}:{i:02d}") for i in range(1, 9)
    ]


def test_the_preview_calendar_has_only_this_leagues_fields(client):
    w = World(client)
    other = RescueFieldFactory(tournament=w.t, name="Maze 1")
    other.leagues.add(_rescue_league(w.t, abbrev="RM"))

    tables = w.generate().context["mini"]["data"]["tables"]

    assert {t["name"] for t in tables} == {"F1", "F2"}


def test_an_imported_run_on_another_leagues_field_keeps_its_column(client):
    w = World(client)
    other = RescueFieldFactory(tournament=w.t, name="Maze 1")
    other.leagues.add(_rescue_league(w.t, abbrev="RM"))
    header = "Round,Team,Map,Field,StartTime,NormalizationGroupId\n"
    csv = io.BytesIO((header + f"R1,Team 0,Map 1,Maze 1,{DAY}T10:00,1\n").encode())
    csv.name = "runs.csv"

    tables = client.post(w.url, {"action": "import_csv", "file": csv}).context["mini"]["data"][
        "tables"
    ]

    assert {t["name"] for t in tables} == {"F1", "F2", "Maze 1"}


def test_every_selected_field_is_used_when_rounds_are_fewer_than_fields(client):
    w = World(client, teams=8, rounds=3, fields=4)
    items = _items(w.generate())
    assert {it["table"] for it in items} == {f.pk for f in w.fields}
    assert len(items) == 24


def test_generated_runs_skip_an_avoid_lunch(client):
    w = World(client, teams=4, rounds=2, fields=1)
    TeamEvent.objects.create(
        tournament=w.t,
        name="Lunch",
        kind="lunch",
        scheduling="avoid",
        starts_at=w.at(9, 30),
        ends_at=w.at(10, 30),
    )
    items = _items(w.generate())
    lunch = (w.at(9, 30), w.at(10, 30))
    for it in items:
        start = datetime.fromisoformat(it["start"]).replace(tzinfo=w.tz)
        end = datetime.fromisoformat(it["end"]).replace(tzinfo=w.tz)
        assert not (start < lunch[1] and lunch[0] < end), it


def test_a_dragged_run_saves_where_it_was_dropped(client):
    w = World(client)
    items = _items(w.generate())
    moved = items[0]
    moved["start"], moved["end"] = f"{DAY}T15:00", f"{DAY}T15:12"
    moved["table"] = next(f.pk for f in w.fields if f.pk != moved["table"])

    checked = client.post(w.url, {"action": "save", "probe": "1", "items": json.dumps(items)})
    assert checked.status_code == 200
    assert checked.json()["items"][0]["when"].endswith("15:00-15:12 BST")  # July in London
    assert not RescueRun.objects.exists()  # a check writes nothing

    w.save(items)
    run = RescueRun.objects.get(team_id=moved["team"], round_id=moved["round"])
    assert (run.start_time, run.field_id) == (w.at(15), moved["table"])


def test_a_judge_seated_while_scheduling_and_later_and_two_runs_at_once_are_flagged(client):
    w = World(client)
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
        RescueRunFactory(stage=w.stage, round=w.rounds[0], field=f, start_time=w.at(16))
        for f in w.fields
    ]
    assert "no judge" in client.get(w.url).content.decode()
    response = client.post(
        w.url, {"action": "assign_judge", "judge": jo.pk, "run_id": [r.pk for r in later]}
    )
    assert {r.run_id for r in RunPerson.objects.filter(run__in=later, user=jo)} == {
        r.pk for r in later
    }
    texts = [str(m) for m in get_messages(response.wsgi_request)]
    assert any(t.startswith("Judge busy:") and "Jo Judge is already on" in t for t in texts)


def test_csv_import_is_previewed_then_saved_and_unknown_names_are_refused(client):
    w = World(client)
    header = "Round,Team,Map,Field,StartTime,NormalizationGroupId\n"
    good = io.BytesIO((header + f"R1,Team 0,Map 1,F1,{DAY}T10:00,1\n").encode())
    good.name = "runs.csv"
    w.previewed = client.post(w.url, {"action": "import_csv", "file": good})
    items = _items(w.previewed)
    assert not RescueRun.objects.exists()
    w.save(items, source="csv")
    run = RescueRun.objects.get()
    assert (run.round, run.team.name, run.start_time) == (w.rounds[0], "Team 0", w.at(10))

    bad = io.BytesIO((header + f"R9,Nobody,Map 1,F1,{DAY}T10:00,1\n").encode())
    bad.name = "runs.csv"
    response = client.post(w.url, {"action": "import_csv", "file": bad})
    assert response.status_code == 400
    assert "unknown round" in response.content.decode()


def test_the_calendar_shows_the_run_number_round_and_team(client):
    w = World(client)
    run = RescueRunFactory(
        stage=w.stage, round=w.rounds[1], team=w.teams[0], field=w.fields[0], start_time=w.at(9)
    )
    host = _staff(w.t, "rescue.committee")
    data = build_calendar_data(w.t, staff_snapshot(host, w.t))
    item = next(m for m in data["matches"] if m["kind"] == "run" and m["id"] == run.pk)
    assert (item["code"], item["home"]) == (f"#{run.reference} · R2", "Team 0")


def test_the_seated_judge_opens_the_judge_screen_of_their_run_only(client):
    w = World(client)
    seated, other = (
        RescueRunFactory(stage=w.stage, field=w.fields[0], map=w.maps[0]) for _ in range(2)
    )
    jo = UserFactory()
    give_permission(jo, w.t, "rescue.judge")
    RunPerson.objects.create(run=seated, user=jo, role="rescue.judge")
    client.force_login(jo)

    assert client.get(_judge_url(w.stage, seated)).status_code == 200
    assert client.get(_judge_url(w.stage, other)).status_code == 403


def test_the_seated_judge_scores_their_run_and_stays_on_its_judge_screen(client):
    t = TournamentFactory(is_public=False)
    stage = _run_stage(t, stage_type="simulation")
    run = RescueRunFactory(stage=stage, map=None, field=RescueFieldFactory(tournament=t))
    jo = UserFactory()
    give_permission(jo, t, "rescue.judge")
    RunPerson.objects.create(run=run, user=jo, role="rescue.judge")
    client.force_login(jo)
    url = reverse(
        "rescue:stage_run_judge_simulation",
        kwargs={"slug": t.slug, "abbrev": stage.league.abbrev, "pk": stage.pk, "run_pk": run.pk},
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


@pytest.mark.parametrize(
    "bad",
    [
        {"break_minutes": -1},
        {"map_change_minutes": -1},
        {"map_change_minutes": "abc"},
        {"start_time": ""},
        {"teams": []},
        {"rounds": []},
        {"fields_": []},
        {"maps": []},
    ],
)
def test_the_generator_refuses_what_the_browser_checks_before_posting(client, bad):
    w = World(client, rounds=3, fields=2)  # 3 maps: the change time is asked
    response = w.generate(**bad)
    assert response.status_code == 400
    assert not RescueRun.objects.exists()


def test_a_preview_is_saved_once_a_second_post_of_the_same_save_writes_nothing(client):
    w = World(client)
    response = w.generate()
    state = response.context["plan_state"]
    items = _items(response)

    assert w.save(items, plan_state=state).status_code == 302
    assert RescueRun.objects.filter(stage=w.stage).count() == 8

    second = w.save(items, plan_state=state)  # a double click, a reload of the saved page
    assert second.status_code == 302
    assert RescueRun.objects.filter(stage=w.stage).count() == 8
    assert "already saved" in " ".join(str(m) for m in get_messages(second.wsgi_request))


def test_a_preview_made_before_the_runs_changed_is_refused(client):
    w = World(client)
    response = w.generate()
    RescueRunFactory(stage=w.stage, field=w.fields[0])  # someone adds a run in another tab
    assert w.save(_items(response), plan_state=response.context["plan_state"]).status_code == 302
    assert RescueRun.objects.filter(stage=w.stage).count() == 1


def test_a_post_without_the_previews_state_saves_nothing(client):
    w = World(client)
    items = _items(w.generate())
    client.post(w.url, {"action": "save", "source": "generated", "items": json.dumps(items)})
    assert not RescueRun.objects.filter(stage=w.stage).exists()


def test_the_runs_filters_wait_while_a_preview_is_open(client):
    """A filter reloads the page by GET, which has no preview: it would drop the proposed runs
    and every drag and judge pick without a word."""
    w = World(client)
    RescueRunFactory(stage=w.stage, round=w.rounds[0], field=w.fields[0], map=w.maps[0])
    assert "runs-round" in client.get(w.url).content.decode()

    preview = w.generate().content.decode()
    assert "Proposed runs" in preview
    assert "runs-round" not in preview and "The filters and the paging wait" in preview


def test_while_a_preview_is_open_the_list_is_unfiltered_and_has_no_paging(client, monkeypatch):
    """A saved filter would hide its bar but still cut the list; a page link drops the preview."""
    monkeypatch.setattr("rescue.views.schedule.PAGE_SIZE", 1)
    w = World(client)
    for i in range(3):
        RescueRunFactory(stage=w.stage, round=w.rounds[i % 2], field=w.fields[0], map=w.maps[0])
    client.get(w.url + f"?round={w.rounds[0].pk}")  # saved as the user's filter
    filtered = client.get(w.url)
    assert filtered.context["page"].paginator.count == 2 and "Next" in filtered.content.decode()

    previewing = w.generate()

    assert previewing.context["page"].paginator.count == 3
    assert "Next" not in previewing.content.decode()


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
