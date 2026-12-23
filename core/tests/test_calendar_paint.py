"""Painting a table's playing times from the calendar (#370 C3)."""

import datetime
import json

import pytest
from auditlog.models import LogEntry
from django.urls import reverse

from core.calendar.availability import digest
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


def table(tournament, name="Table 1"):
    return open_field(tournament, name=name, start=T(9), end=T(10))


def test_painting_a_tables_playing_times_from_the_form(host_client, tournament, stage):
    # Painting available adds or extends windows: 10-12 touches 09-10, so one window.
    t = table(tournament, "Table 1")
    response = host_client.post(
        paint_url(tournament), payload(tournament, t, start="10:00", end="12:00")
    )
    assert response.status_code == 302
    assert windows(t) == [(T(9), T(12))]  # one window, one row updated
    # A gap creates a new window, and every changed row is in the activity log.
    before = LogEntry.objects.count()
    t = table(tournament, "Table 2")
    host_client.post(paint_url(tournament), payload(tournament, t, start="13:00", end="14:00"))
    assert windows(t) == [(T(9), T(10)), (T(13), T(14))]
    assert LogEntry.objects.count() > before
    # Painting not available splits a window.
    t = table(tournament, "Table 3")
    host_client.post(
        paint_url(tournament),
        payload(tournament, t, start="09:15", end="09:30", mode="unavailable"),
    )
    assert windows(t) == [(T(9), T(9, 15)), (T(9, 30), T(10))]
    # A range over several days paints each.
    t = table(tournament, "Table 4")
    days = [tournament.start_date + datetime.timedelta(days=n) for n in range(3)]
    host_client.post(
        paint_url(tournament),
        payload(tournament, t, dates=[d.isoformat() for d in days], start="14:00", end="15:00"),
    )
    for day in days[1:]:
        assert windows(t, day) == [(T(14), T(15))]

    # Stale times are refused and nothing is written.
    t = table(tournament, "Table 5")
    stale = payload(tournament, t)
    FieldAvailability.objects.create(
        field=t, date=tournament.start_date, starts_at=T(15), ends_at=T(16)
    )
    response = host_client.post(paint_url(tournament), stale)
    assert response.status_code == 409
    assert "changed since you loaded the page" in response.content.decode()
    assert windows(t) == [(T(9), T(10)), (T(15), T(16))]
    # Bad ranges are refused.
    t = table(tournament, "Table 6")
    for extra in (
        {"start": "10:03"},
        {"start": "12:00", "end": "11:00"},
        {"mode": "maybe"},
        {"dates": ["2000-01-01"]},
    ):
        response = host_client.post(paint_url(tournament), payload(tournament, t, **extra))
        assert response.status_code == 400, extra
        assert windows(t) == [(T(9), T(10))], extra
    # Painting away a match slot warns but allows.
    slot_25(tournament)
    t = table(tournament, "Table 7")
    scheduled_match(stage, start=at(tournament, 9), field=t)
    response = host_client.post(
        paint_url(tournament),
        payload(tournament, t, mode="unavailable", start="09:00", end="09:30"),
        follow=True,
    )
    messages = [str(m) for m in response.context["messages"]]
    assert any("sit outside the Hours of their field" in m for m in messages)
    # A table of another tournament is not found.
    response = host_client.post(paint_url(tournament), payload(tournament, FieldFactory()))
    assert response.status_code == 404
    # Archived tournaments cannot be painted.
    t = table(tournament, "Table 8")
    tournament.is_archived = True
    tournament.save()
    assert host_client.post(paint_url(tournament), payload(tournament, t)).status_code == 423
    assert windows(t) == [(T(9), T(10))]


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


def test_a_drag_over_several_tables_names_them_and_can_be_undone(
    host_client, schedule_viewer_for, tournament, league
):
    tables = [open_field(tournament, name=f"Table {n}", start=T(9), end=T(17)) for n in (3, 4, 5)]
    days = [tournament.start_date + datetime.timedelta(days=n) for n in range(3)]
    r = ajax(host_client, tournament, tables, dates=[d.isoformat() for d in days], mode="available")
    assert r.status_code == 200 and r.json()["ok"]
    assert FieldAvailability.objects.filter(field__in=tables).count() >= 9
    stale = {str(t.pk): "0000" for t in tables}
    r = ajax(host_client, tournament, tables, digests=json.dumps(stale))
    assert r.status_code == 409  # a drag from a page that is out of date saves nothing

    # The reply names the tables and carries an undo that restores them.
    a = open_field(tournament, name="Table 6", start=T(9), end=T(17))
    b = open_field(tournament, name="Table 7", start=T(9), end=T(17))
    day = tournament.start_date
    before = windows(a, day), windows(b, day)
    reply = ajax(host_client, tournament, [a, b]).json()
    assert reply["message"].startswith("Table 6, Table 7: closed 12:00\N{EN DASH}13:00 on ")
    assert windows(a, day) == [(T(9), T(12)), (T(13), T(17))]
    undo = reply["undo"]
    assert undo["mode"] == "restore"
    r = host_client.post(paint_url(tournament), undo, HTTP_ACCEPT="application/json")
    assert r.status_code == 200 and r.json()["undo"] is None
    assert (windows(a, day), windows(b, day)) == before

    # An undo after someone else changed the hours is refused, and the paint stays.
    c = open_field(tournament, name="Table 8", start=T(9), end=T(17))
    undo = ajax(host_client, tournament, [c]).json()["undo"]
    FieldAvailability.objects.create(field=c, date=day, starts_at=T(18), ends_at=T(19))
    r = host_client.post(paint_url(tournament), undo, HTTP_ACCEPT="application/json")
    assert r.status_code == 409 and not r.json()["ok"]
    assert (T(12), T(13)) not in windows(c, day)

    # A table the caller may not change stops the whole drag.
    d = open_field(tournament, name="Table 9", start=T(9), end=T(17))
    assert ajax(schedule_viewer_for(tournament), tournament, [d]).status_code == 403
    assert (T(12), T(13)) not in windows(d, day)

    # Every day is said so in the message.
    tournament.end_date = day + datetime.timedelta(days=2)
    tournament.save()
    e = open_field(tournament, name="Table 10", start=T(9), end=T(17))
    days = [(day + datetime.timedelta(days=n)).isoformat() for n in range(3)]
    assert ajax(host_client, tournament, [e], dates=days).json()["message"].endswith("every day")
