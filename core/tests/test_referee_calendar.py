"""P-C9: the referee calendar: filters, count blocks, painting, the shift pop-up."""

import datetime
import datetime as dt
import json
import re
import zoneinfo
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from django.db import connection
from django.urls import reverse

from core.archive import lock_tournament
from core.models import PersonAvailability
from core.referees import calendar as rc
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
)
from soccer.models import MatchReferee, Referee, RefereeLeagueEligibility
from soccer.schedule import warnings
from soccer.tests.factories import MatchFactory, MatchRefereeFactory, RefereeFactory
from tests.helpers import make_caller, race_writes

pytestmark = pytest.mark.django_db


def local(tournament, hour, minute=0, day=0):
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    return datetime.datetime.combine(
        tournament.start_date + datetime.timedelta(days=day), datetime.time(hour, minute), tzinfo=tz
    )


def window(tournament, referee, start, end, day=0):
    return PersonAvailability.objects.create(
        person=referee.person,
        starts_at=local(tournament, *start, day=day),
        ends_at=local(tournament, *end, day=day),
    )


def page(tournament, **query):
    query = {"by": "people", **query}
    return reverse("tournament:calendar", kwargs={"slug": tournament.slug}) + (
        "?" + "&".join(f"{k}={v}" for k, v in query.items())
    )


def data_of(response):
    raw = re.search(
        r'<script id="cal-data" type="application/json">(.*?)</script>',
        response.content.decode(),
        re.S,
    )
    return json.loads(raw.group(1))


@pytest.fixture
def refs(tournament):
    league = LeagueFactory(tournament=tournament, league_type="soccer", abbrev="SE")
    other = LeagueFactory(tournament=tournament, league_type="soccer", abbrev="SL")
    anna = RefereeFactory(
        tournament=tournament,
        person__first_name="Anna",
        person__last_name="Berg",
        experience_level="4.5",
    )
    jonas = RefereeFactory(
        tournament=tournament,
        person__first_name="Jonas",
        person__last_name="Mayer",
        experience_level="1.0",
    )
    RefereeLeagueEligibility.objects.create(referee=anna, league=league)
    RefereeLeagueEligibility.objects.create(referee=jonas, league=other)
    window(tournament, anna, (8, 0), (13, 0))
    window(tournament, jonas, (8, 0), (12, 0))
    return {"league": league, "other": other, "anna": anna, "jonas": jonas}


def test_the_filters_and_the_count_blocks_follow_the_windows(tournament, refs):
    names = lambda **kw: {r.person.first_name for r in rc.filter_referees(tournament, **kw)}  # noqa: E731
    assert names() == {"Anna", "Jonas"}
    assert names(league_ids=[refs["league"].pk]) == {"Anna"}
    assert names(experience="very") == {"Anna"}
    assert names(q="jon") == {"Jonas"}
    assert names(only=[refs["jonas"].pk]) == {"Jonas"}

    tz = zoneinfo.ZoneInfo(tournament.timezone)
    referees = rc.filter_referees(tournament)
    blocks = rc.availability_blocks(referees, tournament.start_date, tz)
    spans = [(b["start"], b["end"], b["count"]) for b in blocks]
    assert spans == [(0, 480, 0), (480, 720, 2), (720, 780, 1), (780, 1440, 0)]
    assert sorted(blocks[1]["names"]) == ["Anna Berg", "Jonas Mayer"]
    # A referee on a shift still counts.
    blocks = rc.availability_blocks(
        referees, tournament.start_date, tz, on_shift={refs["anna"].pk: [(600, 630)]}
    )
    block = next(b for b in blocks if b["start"] <= 600 < b["end"])
    assert block["count"] == 2 and block["on_shift"] == ["Anna Berg"]

    assert rc.paint_day([(480, 780)], 660, 720, "unavailable") == [(480, 660), (720, 780)]
    assert rc.paint_day([(480, 600)], 600, 660, "available") == [(480, 660)]
    assert rc.paint_day([], 600, 660, "available") == [(600, 660)]
    with pytest.raises(ValueError):
        rc.paint_day([], 700, 600, "available")


def test_the_page_draws_people_and_count_blocks_with_their_filters(host_client, tournament, refs):
    response = host_client.get(page(tournament))
    assert response.status_code == 200
    data = data_of(response)
    assert {t["name"] for t in data["tables"]} == {"Anna Berg", "Jonas Mayer"}
    assert data["by"] == "people" and data["urls"]["paint"].endswith("/calendar/referees/paint/")
    assert response.content.decode().count('id="cal-app"') == 1
    only = data_of(host_client.get(page(tournament, referee=refs["jonas"].pk)))
    assert [t["name"] for t in only["tables"]] == ["Jonas Mayer"]

    # League and name are pick lists: leagues only, names grouped by league, a preset is checked.
    response = host_client.get(page(tournament, referee=refs["jonas"].pk))
    html = response.content.decode()
    assert 'id="ref-league"' in html and 'id="ref-name"' in html
    assert 'name="league"' in html and 'name="referee"' in html
    league_part = html.split('id="ref-league"')[1].split('id="ref-name"')[0]
    assert "(SE)" in league_part and "(SL)" in league_part and "data-pl-group" not in league_part
    assert html.split('id="ref-name"')[1].count("data-pl-group") >= 2  # SE and SL
    jonas_row = html.split('id="ref-name"')[1].split(f'value="{refs["jonas"].pk}"')[1][:80]
    assert "checked" in jonas_row
    both = host_client.get(
        f"{page(tournament)}&referee={refs['jonas'].pk}&referee={refs['anna'].pk}"
    )
    assert {t["name"] for t in data_of(both)["tables"]} == {"Anna Berg", "Jonas Mayer"}
    league_only = data_of(host_client.get(page(tournament, league=refs["league"].pk)))
    assert {t["name"] for t in league_only["tables"]} == {"Anna Berg"}

    # The count mode draws blocks in one column.
    data = data_of(host_client.get(page(tournament, mode="count", experience="very")))
    assert [t["name"] for t in data["tables"]] == ["Available"] and data["matches"] == []
    first = tournament.start_date.isoformat()
    blocks = [e for e in data["events"] if e["segments"][0]["day"] == first]
    assert {e["name"] for e in blocks} == {"0", "1"}

    # A click on a block opens per referee, filtered to the referees it counts.
    data = data_of(host_client.get(page(tournament, mode="count", league=refs["league"].pk)))
    block = next(e for e in data["events"] if e["segments"][0]["day"] == first and e["name"] == "1")
    assert f"mode=per&league={refs['league'].pk}" in block["url"]
    assert block["url"].endswith(f"&referee={refs['anna'].pk}")
    followed = host_client.get(block["url"])
    assert [t["name"] for t in data_of(followed)["tables"]] == ["Anna Berg"]
    assert data_of(followed)["mode"] == "per"

    # Hovering a block lists who is available and who is on a shift.
    match = MatchFactory(
        stage=StageFactory(league=refs["league"]),
        home_team=TeamFactory(league=refs["league"]),
        away_team=TeamFactory(league=refs["league"]),
    )
    match.scheduled_start = local(tournament, 9, 0)
    match.field = FieldFactory(tournament=tournament)
    match.save()
    MatchReferee.objects.create(match=match, referee=refs["anna"])
    data = data_of(host_client.get(page(tournament, mode="count")))
    labels = [e["kindLabel"] for e in data["events"] if e["segments"][0]["day"] == first]
    assert "2 available · 1 on a shift: Anna Berg" in labels
    assert "1 available" in labels  # 12:00-13:00: only Anna


def paint(client, tournament, referees, **extra):
    digests = {str(r.pk): rc.digest(Referee.objects.get(pk=r.pk)) for r in referees}
    body = {
        "fields": [r.pk for r in referees],
        "dates": [tournament.start_date.isoformat()],
        "start": "10:00",
        "end": "11:00",
        "mode": "unavailable",
        "digests": json.dumps(digests),
        **extra,
    }
    return client.post(
        reverse("tournament:calendar_referees_paint", kwargs={"slug": tournament.slug}),
        body,
        HTTP_ACCEPT="application/json",
    )


def test_painting_changes_the_hours_and_asks_before_it_strands_a_shift(
    host_client, tournament, refs
):
    anna, jonas = refs["anna"], refs["jonas"]
    spans = lambda referee: [  # noqa: E731
        (r.starts_at, r.ends_at)
        for r in PersonAvailability.objects.filter(person=referee.person).order_by("starts_at")
    ]
    paint_url = reverse("tournament:calendar_referees_paint", kwargs={"slug": tournament.slug})

    paint(host_client, tournament, [jonas], mode="available", start="12:00", end="14:00")
    assert spans(jonas) == [(local(tournament, 8), local(tournament, 14))], "painting extends"

    response = paint(host_client, tournament, [anna])
    assert response.status_code == 200 and response.json()["ok"]
    assert spans(anna) == [
        (local(tournament, 8), local(tournament, 10)),
        (local(tournament, 11), local(tournament, 13)),
    ]
    undo = response.json()["undo"]
    back = host_client.post(
        paint_url,
        {
            "fields": undo["fields"],
            "mode": "restore",
            "digests": undo["digests"],
            "snapshot": undo["snapshot"],
            "dates": [tournament.start_date.isoformat()],
        },
        HTTP_ACCEPT="application/json",
    )
    assert back.status_code == 200
    assert spans(anna) == [(local(tournament, 8), local(tournament, 13))], "undo puts it back"

    if tournament.end_date != tournament.start_date:  # a window across midnight keeps its other day
        PersonAvailability.objects.filter(person=anna.person).delete()
        PersonAvailability.objects.create(
            person=anna.person, starts_at=local(tournament, 22), ends_at=local(tournament, 2, day=1)
        )
        paint(host_client, tournament, [anna], start="23:00", end="23:30")
        painted = spans(anna)
        assert painted[0] == (local(tournament, 22), local(tournament, 23))
        assert painted[-1][1] == local(tournament, 2, day=1)
        PersonAvailability.objects.filter(person=anna.person).delete()
        window(tournament, anna, (8, 0), (13, 0))

    stage = StageFactory(league=refs["league"])
    match = MatchFactory(
        stage=stage,
        home_team=TeamFactory(league=refs["league"]),
        away_team=TeamFactory(league=refs["league"]),
    )
    match.scheduled_start = local(tournament, 10, 20)
    match.field = FieldFactory(tournament=tournament)
    match.save()
    MatchReferee.objects.create(match=match, referee=anna)
    shift_problem = lambda: next(  # noqa: E731
        m["problem"]
        for m in data_of(host_client.get(page(tournament)))["matches"]
        if m["table"] == f"referee:{anna.pk}"
    )
    assert shift_problem() == ""
    asked = paint(host_client, tournament, [anna])
    assert asked.status_code == 409 and asked.json()["assigned"][0]["referee"] == "Anna Berg"
    assert len(spans(anna)) == 1  # nothing changed
    kept = paint(host_client, tournament, [anna], keep="1")
    assert kept.status_code == 200 and kept.json()["stranded"] == 1
    assert MatchReferee.objects.filter(referee=anna).exists()
    # A kept shift shows the existing availability warning.
    assert shift_problem() == warnings.sentence(warnings.REFEREE_OVERLAP, referee="Anna Berg")
    assert "cannot take this match at this time" in shift_problem()
    # Back to available, then paint again and unassign.
    paint(host_client, tournament, [anna], mode="available", start="08:00", end="13:00")
    second = MatchFactory(stage=stage, scheduled_start=local(tournament, 10, 40))
    MatchReferee.objects.create(match=second, referee=anna)
    again = paint(host_client, tournament, [anna], unassign=asked.json()["assignment_token"])
    assert again.status_code == 409 and len(again.json()["assigned"]) == 2
    assert MatchReferee.objects.filter(referee=anna).count() == 2
    gone = paint(host_client, tournament, [anna], unassign=again.json()["assignment_token"])
    assert gone.status_code == 200 and not MatchReferee.objects.filter(referee=anna).exists()

    # A stale page and a foreign referee are refused.
    stale = host_client.post(
        paint_url,
        {
            "fields": [anna.pk],
            "dates": [tournament.start_date.isoformat()],
            "start": "10:00",
            "end": "11:00",
            "mode": "unavailable",
            "digests": json.dumps({str(anna.pk): "old"}),
        },
        HTTP_ACCEPT="application/json",
    )
    assert stale.status_code == 409 and stale.json()["stale"] is True
    assert paint(host_client, tournament, [RefereeFactory()]).status_code == 404


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(connection.vendor != "postgresql", reason="SQLite ignores row locks.")
def test_a_second_paint_from_the_same_page_waits_and_is_refused(host_client, tournament, refs):
    """The second paint reads the hours only once the first one has committed."""
    anna = refs["anna"]
    opened = json.dumps({str(anna.pk): rc.digest(Referee.objects.get(pk=anna.pk))})
    second = race_writes(
        lambda: paint(host_client, tournament, [anna], digests=opened),
        lambda: paint(host_client, tournament, [anna], digests=opened, start="12:00", end="13:00"),
    )
    assert second.status_code == 409 and second.json()["stale"] is True


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(connection.vendor != "postgresql", reason="SQLite ignores row locks.")
def test_unassign_keeps_a_shift_moved_out_of_the_painted_hours(host_client, tournament, refs):
    """Wait for a competing write to move a match while the paint is blocked."""
    match = MatchFactory(
        stage=StageFactory(league=refs["league"]), scheduled_start=local(tournament, 10, 20)
    )
    shift = MatchReferee.objects.create(match=match, referee=refs["anna"])

    def move():
        lock_tournament(tournament.pk)
        match.scheduled_start = local(tournament, 14)
        match.save()

    result = race_writes(move, lambda: paint(host_client, tournament, [refs["anna"]], unassign="1"))
    assert result.status_code == 200
    assert MatchReferee.objects.filter(pk=shift.pk).exists()


def local_on_day(world, day, hour, minute=0):
    return dt.datetime.combine(
        world.tournament.start_date + dt.timedelta(days=day),
        dt.time(hour, minute),
        tzinfo=ZoneInfo(world.tournament.timezone),
    )


@pytest.fixture
def world(client):
    tournament = TournamentFactory(
        timezone="Europe/Bratislava", start_date=dt.date(2030, 3, 14), end_date=dt.date(2030, 3, 15)
    )
    league = LeagueFactory(tournament=tournament)
    anna = RefereeFactory(
        tournament=tournament, person__first_name="Anna", person__last_name="Berg"
    )
    jonas = RefereeFactory(
        tournament=tournament, person__first_name="Jonas", person__last_name="Mayer"
    )
    result = SimpleNamespace(
        tournament=tournament,
        stage=StageFactory(league=league, status="open"),
        field=FieldFactory(tournament=tournament),
        home=TeamFactory(league=league),
        away=TeamFactory(league=league),
        anna=anna,
        jonas=jonas,
        client=client,
    )
    for referee in (anna, jonas):
        for day in (0, 1):
            PersonAvailability.objects.create(
                person=referee.person,
                starts_at=local_on_day(result, day, 8),
                ends_at=local_on_day(result, day, 12),
            )
    client.force_login(make_caller("host", tournament))
    return result


def shift(world, referee, *, day, hour, minute=0):
    match = MatchFactory(
        stage=world.stage,
        home_team=world.home,
        away_team=world.away,
        field=world.field,
        scheduled_start=local_on_day(world, day, hour, minute),
        duration=dt.timedelta(minutes=30),
    )
    MatchRefereeFactory(match=match, referee=referee)


def count_data(world):
    response = world.client.get(
        reverse("tournament:calendar", kwargs={"slug": world.tournament.slug}),
        {"by": "people", "mode": "count"},
    )
    assert response.status_code == 200
    embedded = re.search(
        r'<script id="cal-data" type="application/json">(.*?)</script>',
        response.content.decode(),
        re.S,
    )
    assert embedded is not None
    return json.loads(embedded.group(1))


def block_at(world, data, day, minute):
    date = (world.tournament.start_date + dt.timedelta(days=day)).isoformat()
    return next(
        event
        for event in data["events"]
        if any(
            segment["day"] == date and segment["start"] <= minute < segment["end"]
            for segment in event["segments"]
        )
    )


def test_count_calendar_marks_a_shift_only_inside_its_interval_on_its_day(world):
    shift(world, world.anna, day=0, hour=10)
    shift(world, world.jonas, day=0, hour=10, minute=30)
    shift(world, world.jonas, day=1, hour=10)
    data = count_data(world)

    def label(day, minute):
        event = block_at(world, data, day, minute)
        assert event["name"] == "2"  # A referee on shift still counts as available.
        return event["kindLabel"]

    on_anna, on_jonas = (
        "2 available · 1 on a shift: Anna Berg",
        "2 available · 1 on a shift: Jonas Mayer",
    )
    # Half-open: from the start up to, not including, the end; adjacent shifts stay distinct.
    assert [label(0, m) for m in (540, 600, 629, 630, 659, 660)] == [
        "2 available",
        on_anna,
        on_anna,
        on_jonas,
        on_jonas,
        "2 available",
    ]
    anna_block, jonas_block = block_at(world, data, 0, 615), block_at(world, data, 0, 645)
    assert anna_block["segments"][0]["end"] == jonas_block["segments"][0]["start"] == 630
    # Only on the shift's actual day.
    assert [label(1, m) for m in (540, 615, 645)] == ["2 available", on_jonas, "2 available"]
    for day in (0, 1):  # no shift: the counts stay correct
        for minute, expected in ((420, "0 available"), (780, "0 available")):
            assert block_at(world, data, day, minute)["kindLabel"] == expected, (day, minute)
