"""Placing a match from the calendar: offered slots, the form they open, off-grid warning (#370 C4, C5)."""

import datetime

import pytest
from auditlog.models import LogEntry
from django.urls import reverse

from core.tests.factories import make_event_block
from soccer.models import Match
from soccer.tests.scheduling_helpers import at, open_field, pending_match, scheduled_match, slot_25

pytestmark = pytest.mark.django_db

T = datetime.time


def cal(tournament, **query):
    base = reverse("tournament:calendar", kwargs={"slug": tournament.slug})
    query = {"classic": 1, **query}  # the pick flow lives on the classic renderer
    return base + "?" + "&".join(f"{k}={v}" for k, v in query.items())


def form_url(tournament, match, **query):
    base = reverse(
        "soccer:match_schedule", kwargs={"slug": tournament.slug, "number": match.number}
    )
    return base + ("?" + "&".join(f"{k}={v}" for k, v in query.items()) if query else "")


def offered(response):
    """``{(table name, "HH:MM"): state}`` of the slot buttons on the page."""
    slots = {}
    for item in response.context["grid"].placed:
        if item.item.kind == "candidate":
            slots[(item.lane_label, item.start_label)] = item.item.state
    return slots


@pytest.fixture
def world(tournament, league, stage):
    slot_25(tournament)
    field = open_field(tournament, name="Table 1", start=T(9), end=T(11))
    mover = pending_match(stage)
    return field, mover


def day(tournament, pick):
    return cal(
        tournament,
        view="day",
        date=tournament.start_date,
        pick=pick.code.replace("#", "%23").replace(":", "%3A"),
    )


def test_free_slots_follow_the_leagues_grid(host_client, tournament, world):
    _field, mover = world
    slots = offered(host_client.get(day(tournament, mover)))
    assert slots[("Table 1", "09:00")] == "free"
    assert slots[("Table 1", "09:25")] == "free"
    assert ("Table 1", "09:10") not in slots  # off the 25-minute grid
    assert ("Table 1", "10:50") not in slots  # would end after the table closes


def test_slots_taken_by_another_match_are_not_offered(host_client, tournament, stage, world):
    field, mover = world
    scheduled_match(stage, start=at(tournament, 9, 25), field=field)
    slots = offered(host_client.get(day(tournament, mover)))
    assert ("Table 1", "09:25") not in slots
    assert slots[("Table 1", "09:00")] == "free"
    assert slots[("Table 1", "09:50")] == "free"


def test_a_blocked_period_and_team_rest_are_warnings(host_client, tournament, stage, world):
    _field, mover = world
    make_event_block(
        tournament=tournament,
        name="Photo",
        date=tournament.start_date,
        starts_at=T(10),
        ends_at=T(10, 10),
        kind="blocked",
        grid_after="keep",
    )
    template = tournament.schedule_template
    template.rest_free_slots = 1
    template.save()
    other = open_field(tournament, name="Table 2", start=T(9), end=T(11))
    scheduled_match(stage, start=at(tournament, 9), field=other, home_team=mover.home_team)
    page = host_client.get(day(tournament, mover))
    slots = offered(page)
    assert slots[("Table 1", "09:50")] == "warn"  # 09:50-10:15 meets the photo
    assert slots[("Table 1", "09:25")] == "warn"  # its home team has just played
    assert slots[("Table 1", "10:15")] == "free"


def test_a_table_the_league_cannot_use_is_never_offered(host_client, tournament, stage, world):
    from core.tests.factories import LeagueFactory

    _field, mover = world
    other_league = LeagueFactory(tournament=tournament)
    closed = open_field(tournament, name="Table 9", start=T(9), end=T(11))
    closed.leagues.add(other_league)
    slots = offered(host_client.get(day(tournament, mover)))
    assert not any(table == "Table 9" for table, _ in slots)


def test_a_slot_button_opens_the_match_form_filled_in_and_it_saves(host_client, tournament, world):
    field, mover = world
    page = host_client.get(day(tournament, mover))
    link = next(p.item.url for p in page.context["grid"].placed if p.item.kind == "candidate")
    form = host_client.get(link)
    assert form.status_code == 200
    initial = form.context["form"].initial
    assert initial["field"] == field.pk
    assert (
        initial["scheduled_start"].astimezone(at(tournament, 9).tzinfo).strftime("%H:%M") == "09:00"
    )
    saved = host_client.post(
        link,
        {
            "version": mover.version,
            "scheduled_start": f"{tournament.start_date}T09:00",
            "field": field.pk,
            "next": f"/t/{tournament.slug}/calendar/?view=day",
        },
    )
    assert saved.status_code == 302
    assert saved["Location"] == f"/t/{tournament.slug}/calendar/?view=day"
    mover.refresh_from_db()
    assert mover.scheduled_start == at(tournament, 9) and mover.field_id == field.pk


def test_the_form_says_the_same_as_the_calendar_about_a_warning(host_client, tournament, world):
    field, mover = world
    make_event_block(
        tournament=tournament,
        name="Photo",
        date=tournament.start_date,
        starts_at=T(10),
        ends_at=T(10, 10),
        kind="blocked",
        grid_after="keep",
    )
    assert offered(host_client.get(day(tournament, mover)))[("Table 1", "09:50")] == "warn"
    data = {
        "version": mover.version,
        "scheduled_start": f"{tournament.start_date}T09:50",
        "field": field.pk,
    }
    first = host_client.post(form_url(tournament, mover), data)
    assert first.status_code == 400 and first.context["schedule_needs_confirm"]
    mover.refresh_from_db()
    assert mover.scheduled_start is None
    shown = {"confirm_blocked": "1", "confirm_kinds": first.context["schedule_confirm_kinds"]}
    assert host_client.post(form_url(tournament, mover), {**data, **shown}).status_code == 302


def test_off_grid_needs_a_confirmation_and_is_logged(host_client, tournament, world):
    field, mover = world
    data = {
        "version": mover.version,
        "scheduled_start": f"{tournament.start_date}T09:10",
        "field": field.pk,
    }
    first = host_client.post(form_url(tournament, mover), data)
    assert first.status_code == 400 and first.context["schedule_needs_confirm"]
    assert "unaligned slot" in " ".join(first.context["schedule_errors"])
    mover.refresh_from_db()
    assert mover.scheduled_start is None
    shown = {"confirm_blocked": "1", "confirm_kinds": first.context["schedule_confirm_kinds"]}
    assert host_client.post(form_url(tournament, mover), {**data, **shown}).status_code == 302
    mover.refresh_from_db()
    assert mover.scheduled_start == at(tournament, 9, 10)
    entry = LogEntry.objects.filter(object_pk=str(mover.pk), action=LogEntry.Action.UPDATE).latest(
        "pk"
    )
    assert "confirmed_off_grid" in entry.changes


def test_an_unchanged_off_grid_time_is_not_warned_about(host_client, tournament, stage, world):
    field, _mover = world
    odd = scheduled_match(stage, start=at(tournament, 9, 10), field=field)
    response = host_client.post(
        form_url(tournament, odd),
        {
            "version": odd.version,
            "scheduled_start": f"{tournament.start_date}T09:10",
            "field": field.pk,
            "slot_minutes": 30,
        },
    )
    assert response.status_code == 302


def test_only_someone_who_may_edit_can_pick(schedule_viewer_for, tournament, world):
    _field, mover = world
    page = schedule_viewer_for(tournament).get(day(tournament, mover))
    assert page.status_code == 200
    assert page.context["pick"] is None and page.context["pick_missing"]
    assert not offered(page)


def test_a_played_match_cannot_be_picked(host_client, tournament, world):
    _field, mover = world
    Match.objects.filter(pk=mover.pk).first()
    mover.status = Match.Status.CANCELLED
    mover.save()
    assert host_client.get(day(tournament, mover)).context["pick"] is None


def test_the_tray_lists_matches_without_a_time(host_client, schedule_viewer_for, tournament, world):
    _field, mover = world
    page = host_client.get(cal(tournament, view="day", date=tournament.start_date))
    assert [m.pk for m, _ in page.context["unplaced"]] == [mover.pk]
    assert (
        not schedule_viewer_for(tournament)
        .get(cal(tournament, view="day", date=tournament.start_date))
        .context["unplaced"]
    )


def test_the_week_view_lists_slots_per_day(host_client, tournament, world):
    _field, mover = world
    page = host_client.get(
        cal(tournament, view="week", pick=mover.code.replace("#", "%23").replace(":", "%3A"))
    )
    first_day = page.context["pick_slots"][0]
    assert first_day[0] == tournament.start_date
    assert any(slot.state == "free" for slot, _link in first_day[1])
    assert "Slots for" in page.content.decode()


def test_the_match_form_links_to_the_calendar(host_client, tournament, world):
    _field, mover = world
    html = host_client.get(form_url(tournament, mover)).content.decode()
    assert "Choose on the calendar" in html and "pick=" in html


def test_a_pending_match_can_be_placed(host_client, tournament, stage, world):
    _field, _mover = world
    pending = scheduled_match(
        stage,
        start=None,
        field=None,
        home_team=None,
        away_team=None,
        home_placeholder="Round 3 pairing",
        away_placeholder="Round 3 pairing",
    )
    assert offered(host_client.get(day(tournament, pending)))[("Table 1", "09:00")] == "free"


def test_the_tray_lists_every_unplaced_match_in_a_fixed_number_of_queries(
    host_client, tournament, stage, world
):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    url = cal(tournament, view="day", date=tournament.start_date)
    host_client.get(url)  # warm caches that are not about the tray
    with CaptureQueriesContext(connection) as few:
        assert len(host_client.get(url).context["unplaced"]) == 1

    for _ in range(59):
        pending_match(stage)
    with CaptureQueriesContext(connection) as many:
        page = host_client.get(url)

    assert len(page.context["unplaced"]) == 60  # no cap of 40, no paging
    assert len(many) == len(few)
    assert page.content.decode().count('class="cal-tray"') == 1
