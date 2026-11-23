"""Painting a table's playing times from the calendar (#370 C3)."""

import datetime
import json

import pytest
from auditlog.models import LogEntry
from django.urls import reverse

from core.availability import digest
from core.tests.factories import FieldFactory
from soccer.models import FieldAvailability
from soccer.tests.scheduling_helpers import at, open_field, scheduled_match, slot_25

pytestmark = pytest.mark.django_db

T = datetime.time


def paint_url(tournament):
    return reverse("tournament:calendar_paint", kwargs={"slug": tournament.slug})


def payload(tournament, field, **extra):
    return {
        "fields": [field.pk],
        "mode": "available",
        "dates": [tournament.start_date.isoformat()],
        "start": "10:00",
        "end": "12:00",
        "digests": json.dumps({str(field.pk): digest(field.availability.all())}),
        "next": "/t/x/calendar/",
        **extra,
    }


def windows(field, day=None):
    rows = FieldAvailability.objects.filter(field=field)
    if day:
        rows = rows.filter(date=day)
    return [(r.starts_at, r.ends_at) for r in rows.order_by("date", "starts_at")]


@pytest.fixture
def table(tournament, league):
    return open_field(tournament, name="Table 1", start=T(9), end=T(10))


def test_painting_available_adds_or_extends_windows(host_client, tournament, table):
    response = host_client.post(
        paint_url(tournament), payload(tournament, table, start="10:00", end="12:00")
    )
    assert response.status_code == 302
    assert windows(table) == [(T(9), T(12))]  # touches 09:00-10:00: one window, one row updated


def test_painting_a_gap_creates_a_new_window(host_client, tournament, table):
    host_client.post(paint_url(tournament), payload(tournament, table, start="13:00", end="14:00"))
    assert windows(table) == [(T(9), T(10)), (T(13), T(14))]


def test_painting_not_available_splits_a_window(host_client, tournament, table):
    host_client.post(
        paint_url(tournament),
        payload(tournament, table, start="09:15", end="09:30", mode="unavailable"),
    )
    assert windows(table) == [(T(9), T(9, 15)), (T(9, 30), T(10))]


def test_a_range_over_several_days_paints_each(host_client, tournament, table):
    days = [tournament.start_date + datetime.timedelta(days=n) for n in range(3)]
    host_client.post(
        paint_url(tournament),
        payload(tournament, table, dates=[d.isoformat() for d in days], start="14:00", end="15:00"),
    )
    for day in days[1:]:
        assert windows(table, day) == [(T(14), T(15))]


def test_every_changed_row_is_in_the_activity_log(host_client, tournament, table):
    before = LogEntry.objects.count()
    host_client.post(paint_url(tournament), payload(tournament, table, start="10:00", end="11:00"))
    host_client.post(paint_url(tournament), payload(tournament, table, start="13:00", end="14:00"))
    assert LogEntry.objects.count() - before >= 2


def test_stale_times_are_refused_and_nothing_is_written(host_client, tournament, table):
    stale = payload(tournament, table)
    FieldAvailability.objects.create(
        field=table, date=tournament.start_date, starts_at=T(15), ends_at=T(16)
    )
    response = host_client.post(paint_url(tournament), stale)
    assert response.status_code == 409
    assert "changed since you loaded the page" in response.content.decode()
    assert windows(table) == [(T(9), T(10)), (T(15), T(16))]


@pytest.mark.parametrize(
    "extra",
    [
        {"start": "10:03"},
        {"start": "12:00", "end": "11:00"},
        {"mode": "maybe"},
        {"dates": ["2000-01-01"]},
    ],
)
def test_bad_ranges_are_refused(host_client, tournament, table, extra):
    response = host_client.post(paint_url(tournament), payload(tournament, table, **extra))
    assert response.status_code == 400
    assert windows(table) == [(T(9), T(10))]


def test_painting_away_a_match_slot_warns_but_allows(host_client, tournament, stage, table):
    slot_25(tournament)
    scheduled_match(stage, start=at(tournament, 9), field=table)
    response = host_client.post(
        paint_url(tournament),
        payload(tournament, table, mode="unavailable", start="09:00", end="09:30"),
        follow=True,
    )
    messages = [str(m) for m in response.context["messages"]]
    assert any("sit outside the Hours of their field" in m for m in messages)


def test_only_someone_who_may_change_fields_can_paint(
    client_for, schedule_viewer_for, tournament, table
):
    assert (
        schedule_viewer_for(tournament)
        .post(paint_url(tournament), payload(tournament, table))
        .status_code
        == 403
    )
    assert (
        client_for("host").post(paint_url(tournament), payload(tournament, table)).status_code
        == 302
    )


def test_a_table_of_another_tournament_is_not_found(host_client, tournament, table):
    foreign = FieldFactory()
    response = host_client.post(paint_url(tournament), payload(tournament, foreign))
    assert response.status_code == 404


def test_archived_tournaments_cannot_be_painted(host_client, tournament, table):
    tournament.is_archived = True
    tournament.save()
    assert host_client.post(paint_url(tournament), payload(tournament, table)).status_code == 423
    assert windows(table) == [(T(9), T(10))]


def test_the_field_page_links_to_the_calendar_on_that_table(host_client, tournament, table):
    url = reverse("tournament:field_detail_all", kwargs={"slug": tournament.slug, "pk": table.pk})
    assert f"?tables={table.pk}" in host_client.get(url).content.decode()


def test_the_calendar_page_shows_only_the_asked_for_table_in_hours_mode(
    host_client, tournament, table
):
    other = open_field(tournament, name="Table 2")
    url = reverse("tournament:calendar", kwargs={"slug": tournament.slug})
    html = host_client.get(url, {"tables": str(table.pk)}).content.decode()
    assert f'data-slice-tables="{table.pk}"' in html and 'data-slice-paint="1"' in html
    assert f'data-slice-tables="{other.pk}"' not in html
    assert "data-slice-tables" not in host_client.get(url).content.decode()


# --- Hours mode without a dialog (P-C5): several tables, one digest each, an undo --------------


def ajax(client, tournament, tables, **extra):
    body = {
        "fields": [t.pk for t in tables],
        "mode": "unavailable",
        "dates": [tournament.start_date.isoformat()],
        "start": "12:00",
        "end": "13:00",
        "digests": json.dumps({str(t.pk): digest(t.availability.all()) for t in tables}),
        **extra,
    }
    return client.post(paint_url(tournament), body, HTTP_ACCEPT="application/json")


def test_one_drag_over_three_tables_writes_every_table_day(host_client, tournament, league):
    tables = [open_field(tournament, name=f"Table {n}", start=T(9), end=T(17)) for n in (3, 4, 5)]
    days = [tournament.start_date + datetime.timedelta(days=n) for n in range(3)]
    r = ajax(host_client, tournament, tables, dates=[d.isoformat() for d in days], mode="available")
    assert r.status_code == 200 and r.json()["ok"]
    assert FieldAvailability.objects.filter(field__in=tables).count() >= 9
    stale = {str(t.pk): "0000" for t in tables}
    r = ajax(host_client, tournament, tables, digests=json.dumps(stale))
    assert r.status_code == 409  # a drag from a page that is out of date saves nothing


def test_the_reply_names_the_tables_and_carries_an_undo_that_restores_them(
    host_client, tournament, league
):
    a = open_field(tournament, name="Table 3", start=T(9), end=T(17))
    b = open_field(tournament, name="Table 4", start=T(9), end=T(17))
    day = tournament.start_date
    before = windows(a, day), windows(b, day)
    reply = ajax(host_client, tournament, [a, b]).json()
    assert reply["message"].startswith("Table 3, Table 4: closed 12:00\N{EN DASH}13:00 on ")
    assert windows(a, day) == [(T(9), T(12)), (T(13), T(17))]
    undo = reply["undo"]
    assert undo["mode"] == "restore"
    r = host_client.post(paint_url(tournament), undo, HTTP_ACCEPT="application/json")
    assert r.status_code == 200 and r.json()["undo"] is None
    assert (windows(a, day), windows(b, day)) == before


def test_an_undo_after_someone_else_changed_the_hours_is_refused(host_client, tournament, league):
    a = open_field(tournament, name="Table 3", start=T(9), end=T(17))
    undo = ajax(host_client, tournament, [a]).json()["undo"]
    FieldAvailability.objects.create(
        field=a, date=tournament.start_date, starts_at=T(18), ends_at=T(19)
    )
    r = host_client.post(paint_url(tournament), undo, HTTP_ACCEPT="application/json")
    assert r.status_code == 409 and not r.json()["ok"]
    assert (T(12), T(13)) not in windows(a, tournament.start_date)  # the paint stays


def test_every_day_is_said_so_in_the_message(host_client, tournament, league):
    tournament.end_date = tournament.start_date + datetime.timedelta(days=2)
    tournament.save()
    a = open_field(tournament, name="Table 3", start=T(9), end=T(17))
    days = [(tournament.start_date + datetime.timedelta(days=n)).isoformat() for n in range(3)]
    assert ajax(host_client, tournament, [a], dates=days).json()["message"].endswith("every day")


def test_a_table_the_caller_may_not_change_stops_the_whole_drag(
    schedule_viewer_for, tournament, league
):
    a = open_field(tournament, name="Table 3", start=T(9), end=T(17))
    r = ajax(schedule_viewer_for(tournament), tournament, [a])
    assert r.status_code == 403
    assert (T(12), T(13)) not in windows(a, tournament.start_date)
