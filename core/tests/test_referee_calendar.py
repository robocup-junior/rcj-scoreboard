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
    import re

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


def test_filters_league_experience_and_name(tournament, refs):
    names = lambda **kw: {r.person.first_name for r in rc.filter_referees(tournament, **kw)}  # noqa: E731
    assert names() == {"Anna", "Jonas"}
    assert names(league_ids=[refs["league"].pk]) == {"Anna"}
    assert names(experience="very") == {"Anna"}
    assert names(q="jon") == {"Jonas"}
    assert names(only=[refs["jonas"].pk]) == {"Jonas"}


def test_the_count_blocks_equal_the_window_edges(tournament, refs):
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    referees = rc.filter_referees(tournament)
    blocks = rc.availability_blocks(referees, tournament.start_date, tz)
    spans = [(b["start"], b["end"], b["count"]) for b in blocks]
    assert spans == [(0, 480, 0), (480, 720, 2), (720, 780, 1), (780, 1440, 0)]
    assert sorted(blocks[1]["names"]) == ["Anna Berg", "Jonas Mayer"]


def test_a_referee_on_a_shift_still_counts(tournament, refs):
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    referees = rc.filter_referees(tournament)
    blocks = rc.availability_blocks(
        referees, tournament.start_date, tz, on_shift={refs["anna"].pk: [(600, 630)]}
    )
    block = next(b for b in blocks if b["start"] <= 600 < b["end"])
    assert block["count"] == 2 and block["on_shift"] == ["Anna Berg"]


def test_paint_cuts_and_joins_minutes():
    assert rc.paint_day([(480, 780)], 660, 720, "unavailable") == [(480, 660), (720, 780)]
    assert rc.paint_day([(480, 600)], 600, 660, "available") == [(480, 660)]
    assert rc.paint_day([], 600, 660, "available") == [(600, 660)]
    with pytest.raises(ValueError):
        rc.paint_day([], 700, 600, "available")


def test_the_page_has_one_column_per_referee_and_the_paint_url(host_client, tournament, refs):
    response = host_client.get(page(tournament))
    assert response.status_code == 200
    data = data_of(response)
    assert {t["name"] for t in data["tables"]} == {"Anna Berg", "Jonas Mayer"}
    assert data["by"] == "people" and data["urls"]["paint"].endswith("/calendar/referees/paint/")
    assert response.content.decode().count('id="cal-app"') == 1
    only = data_of(host_client.get(page(tournament, referee=refs["jonas"].pk)))
    assert [t["name"] for t in only["tables"]] == ["Jonas Mayer"]


def test_the_count_mode_draws_blocks_in_one_column(host_client, tournament, refs):
    data = data_of(host_client.get(page(tournament, mode="count", experience="very")))
    assert [t["name"] for t in data["tables"]] == ["Available"] and data["matches"] == []
    first_day = tournament.start_date.isoformat()
    blocks = [e for e in data["events"] if e["segments"][0]["day"] == first_day]
    assert {e["name"] for e in blocks} == {"0", "1"}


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


def test_painting_not_available_splits_the_window_and_undo_puts_it_back(
    host_client, tournament, refs
):
    response = paint(host_client, tournament, [refs["anna"]])
    assert response.status_code == 200 and response.json()["ok"]
    rows = list(PersonAvailability.objects.filter(person=refs["anna"].person).order_by("starts_at"))
    assert [(r.starts_at, r.ends_at) for r in rows] == [
        (local(tournament, 8), local(tournament, 10)),
        (local(tournament, 11), local(tournament, 13)),
    ]
    undo = response.json()["undo"]
    back = host_client.post(
        reverse("tournament:calendar_referees_paint", kwargs={"slug": tournament.slug}),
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
    rows = list(PersonAvailability.objects.filter(person=refs["anna"].person).order_by("starts_at"))
    assert [(r.starts_at, r.ends_at) for r in rows] == [
        (local(tournament, 8), local(tournament, 13))
    ]


def test_painting_available_extends_hours(host_client, tournament, refs):
    paint(host_client, tournament, [refs["jonas"]], mode="available", start="12:00", end="14:00")
    rows = PersonAvailability.objects.filter(person=refs["jonas"].person)
    assert [(r.starts_at, r.ends_at) for r in rows] == [
        (local(tournament, 8), local(tournament, 14))
    ]


def test_a_window_across_midnight_keeps_its_other_day(host_client, tournament, refs):
    if tournament.end_date == tournament.start_date:
        pytest.skip("a one-day tournament")
    PersonAvailability.objects.all().delete()
    PersonAvailability.objects.create(
        person=refs["anna"].person,
        starts_at=local(tournament, 22),
        ends_at=local(tournament, 2, day=1),
    )
    paint(host_client, tournament, [refs["anna"]], start="23:00", end="23:30")
    spans = sorted(
        (r.starts_at, r.ends_at)
        for r in PersonAvailability.objects.filter(person=refs["anna"].person)
    )
    assert spans[0] == (local(tournament, 22), local(tournament, 23))
    assert spans[-1][1] == local(tournament, 2, day=1)


def test_painting_over_a_shift_asks_then_unassigns_or_keeps(host_client, tournament, refs):
    stage = StageFactory(league=refs["league"])
    team_a, team_b = TeamFactory(league=refs["league"]), TeamFactory(league=refs["league"])
    match = MatchFactory(stage=stage, home_team=team_a, away_team=team_b)
    match.scheduled_start = local(tournament, 10, 20)
    match.save()
    MatchReferee.objects.create(match=match, referee=refs["anna"])
    asked = paint(host_client, tournament, [refs["anna"]])
    assert asked.status_code == 409 and asked.json()["assigned"][0]["referee"] == "Anna Berg"
    assert (
        PersonAvailability.objects.filter(person=refs["anna"].person).count() == 1
    )  # nothing changed
    kept = paint(host_client, tournament, [refs["anna"]], keep="1")
    assert kept.status_code == 200 and kept.json()["stranded"] == 1
    assert MatchReferee.objects.filter(referee=refs["anna"]).exists()
    # Back to available, then paint again and unassign.
    paint(host_client, tournament, [refs["anna"]], mode="available", start="08:00", end="13:00")
    second = MatchFactory(stage=stage, scheduled_start=local(tournament, 10, 40))
    MatchReferee.objects.create(match=second, referee=refs["anna"])
    again = paint(
        host_client, tournament, [refs["anna"]], unassign=asked.json()["assignment_token"]
    )
    assert again.status_code == 409 and len(again.json()["assigned"]) == 2
    assert MatchReferee.objects.filter(referee=refs["anna"]).count() == 2
    gone = paint(host_client, tournament, [refs["anna"]], unassign=again.json()["assignment_token"])
    assert (
        gone.status_code == 200 and not MatchReferee.objects.filter(referee=refs["anna"]).exists()
    )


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
    from core.archive import lock_tournament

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


def test_a_stale_page_and_a_foreign_referee_are_refused(host_client, tournament, refs):
    stale = host_client.post(
        reverse("tournament:calendar_referees_paint", kwargs={"slug": tournament.slug}),
        {
            "fields": [refs["anna"].pk],
            "dates": [tournament.start_date.isoformat()],
            "start": "10:00",
            "end": "11:00",
            "mode": "unavailable",
            "digests": json.dumps({str(refs["anna"].pk): "old"}),
        },
        HTTP_ACCEPT="application/json",
    )
    assert stale.status_code == 409 and stale.json()["stale"] is True
    other = RefereeFactory()
    assert paint(host_client, tournament, [other]).status_code == 404


def test_the_referees_list_and_page_point_to_the_calendar(host_client, tournament, refs):
    listing = host_client.get(
        reverse("tournament:referee_list", kwargs={"slug": tournament.slug})
    ).content.decode()
    assert "Calendar by people" in listing
    detail = host_client.get(
        reverse(
            "tournament:referee_detail", kwargs={"slug": tournament.slug, "pk": refs["anna"].pk}
        ),
        follow=True,
    ).content.decode()
    assert "Show in the People view" in detail and "Add a window" not in detail


# --- P-C9b: the leftovers -------------------------------------------------------------------


def test_league_and_name_are_pick_lists(host_client, tournament, refs):
    html = host_client.get(page(tournament)).content.decode()
    assert 'id="ref-league"' in html and 'id="ref-name"' in html
    assert 'name="league"' in html and 'name="referee"' in html
    assert "Anna Berg" in html and "Jonas Mayer" in html
    # Leagues only (no discipline or team rows), and the names are grouped by league.
    league_part = html.split('id="ref-league"')[1].split('id="ref-name"')[0]
    assert "(SE)" in league_part and "(SL)" in league_part and "data-pl-group" not in league_part
    name_part = html.split('id="ref-name"')[1]
    assert name_part.count("data-pl-group") >= 2  # SE and SL


def test_referee_presets_the_name_pick_list_and_several_are_allowed(host_client, tournament, refs):
    response = host_client.get(page(tournament, referee=refs["jonas"].pk))
    html = response.content.decode()
    assert [t["name"] for t in data_of(response)["tables"]] == ["Jonas Mayer"]
    jonas_row = html.split('id="ref-name"')[1].split(f'value="{refs["jonas"].pk}"')[1][:80]
    assert "checked" in jonas_row
    both = host_client.get(
        f"{page(tournament)}&referee={refs['jonas'].pk}&referee={refs['anna'].pk}"
    )
    assert {t["name"] for t in data_of(both)["tables"]} == {"Anna Berg", "Jonas Mayer"}
    assert {
        t["name"]
        for t in data_of(host_client.get(page(tournament, league=refs["league"].pk)))["tables"]
    } == {"Anna Berg"}


def test_hovering_a_count_block_lists_who_is_available_and_who_is_on_a_shift(
    host_client, tournament, refs
):
    stage = StageFactory(league=refs["league"])
    match = MatchFactory(
        stage=stage,
        home_team=TeamFactory(league=refs["league"]),
        away_team=TeamFactory(league=refs["league"]),
    )
    match.scheduled_start = local(tournament, 9, 0)
    match.field = FieldFactory(tournament=tournament)
    match.save()
    MatchReferee.objects.create(match=match, referee=refs["anna"])
    data = data_of(host_client.get(page(tournament, mode="count")))
    first = tournament.start_date.isoformat()
    labels = [e["kindLabel"] for e in data["events"] if e["segments"][0]["day"] == first]
    assert "2 available · 1 on a shift: Anna Berg" in labels
    assert "1 available" in labels  # 12:00-13:00: only Anna


def test_clicking_a_count_block_opens_per_referee_filtered_to_those_referees(
    host_client, tournament, refs
):
    data = data_of(host_client.get(page(tournament, mode="count", league=refs["league"].pk)))
    first = tournament.start_date.isoformat()
    block = next(e for e in data["events"] if e["segments"][0]["day"] == first and e["name"] == "1")
    assert f"mode=per&league={refs['league'].pk}" in block["url"]
    assert block["url"].endswith(f"&referee={refs['anna'].pk}")
    followed = host_client.get(block["url"])
    assert [t["name"] for t in data_of(followed)["tables"]] == ["Anna Berg"]
    assert data_of(followed)["mode"] == "per"


def test_a_kept_shift_shows_the_existing_availability_warning(host_client, tournament, refs):
    stage = StageFactory(league=refs["league"])
    match = MatchFactory(
        stage=stage,
        home_team=TeamFactory(league=refs["league"]),
        away_team=TeamFactory(league=refs["league"]),
    )
    match.scheduled_start = local(tournament, 10, 20)
    match.field = FieldFactory(tournament=tournament)
    match.save()
    MatchReferee.objects.create(match=match, referee=refs["anna"])
    shift = lambda: next(  # noqa: E731
        m
        for m in data_of(host_client.get(page(tournament)))["matches"]
        if m["table"] == f"referee:{refs['anna'].pk}"
    )
    assert shift()["problem"] == ""
    assert paint(host_client, tournament, [refs["anna"]], keep="1").status_code == 200
    from soccer.schedule import warnings

    assert shift()["problem"] == warnings.sentence(warnings.REFEREE_OVERLAP, referee="Anna Berg")
    assert "cannot take this match at this time" in shift()["problem"]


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


@pytest.mark.parametrize("shift_day", [0, 1])
def test_count_calendar_marks_a_shift_only_on_its_actual_day(world, shift_day):
    shift(world, world.anna, day=shift_day, hour=10)
    data = count_data(world)
    assigned = block_at(world, data, shift_day, 10 * 60 + 15)
    other = block_at(world, data, 1 - shift_day, 10 * 60 + 15)
    assert assigned["name"] == other["name"] == "2"
    assert assigned["kindLabel"] == "2 available · 1 on a shift: Anna Berg"
    assert other["kindLabel"] == "2 available"


@pytest.mark.parametrize(
    "minute,busy", [(540, False), (600, True), (629, True), (630, False), (660, False)]
)
def test_short_shift_changes_labels_only_inside_its_half_open_interval(world, minute, busy):
    shift(world, world.anna, day=0, hour=10)
    event = block_at(world, count_data(world), 0, minute)
    assert event["name"] == "2"  # A referee on shift still counts as available.
    expected = "2 available · 1 on a shift: Anna Berg" if busy else "2 available"
    assert event["kindLabel"] == expected


def test_adjacent_shifts_with_different_busy_referees_remain_distinct(world):
    shift(world, world.anna, day=0, hour=10)
    shift(world, world.jonas, day=0, hour=10, minute=30)
    data = count_data(world)
    anna = block_at(world, data, 0, 615)
    jonas = block_at(world, data, 0, 645)
    assert anna["name"] == jonas["name"] == "2"
    assert anna["kindLabel"] == "2 available · 1 on a shift: Anna Berg"
    assert jonas["kindLabel"] == "2 available · 1 on a shift: Jonas Mayer"
    assert anna["segments"][0]["end"] == jonas["segments"][0]["start"] == 630


def test_no_shift_counts_stay_correct_on_both_days(world):
    data = count_data(world)
    for day in (0, 1):
        assert block_at(world, data, day, 420)["kindLabel"] == "0 available"
        assert block_at(world, data, day, 540)["kindLabel"] == "2 available"
        assert block_at(world, data, day, 780)["kindLabel"] == "0 available"
