"""Painting a table's playing times from the calendar (#370 C3)."""

import datetime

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


def cal(tournament, field, **extra):
    base = reverse("tournament:calendar", kwargs={"slug": tournament.slug})
    return (
        base
        + f"?paint=field:{field.pk}&date={tournament.start_date}"
        + "".join(f"&{k}={v}" for k, v in extra.items())
    )


def payload(tournament, field, **extra):
    return {
        "field": field.pk,
        "mode": "available",
        "dates": [tournament.start_date.isoformat()],
        "start": "10:00",
        "end": "12:00",
        "digest": digest(field.availability.all()),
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


def test_paint_mode_shows_a_labelled_cell_per_quarter_hour(host_client, tournament, table):
    page = host_client.get(cal(tournament, table))
    html = page.content.decode()
    cells = [p for p in page.context["grid"].placed if p.item.kind == "cell"]
    assert len(cells) >= 56
    assert html.count('tabindex="0"') >= 1
    assert 'aria-label="Table 1, 09:00 to 09:15, available"' in html
    assert 'aria-label="Table 1, 10:00 to 10:15, not available"' in html
    assert 'role="status"' in html and "aria-live" in html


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
    assert any("sit outside its playing times" in m for m in messages)


def test_only_someone_who_may_change_fields_can_paint(client_for, tournament, table):
    assert (
        client_for("soccer.scorekeeper")
        .post(paint_url(tournament), payload(tournament, table))
        .status_code
        == 403
    )
    assert client_for("soccer.scorekeeper").get(cal(tournament, table)).context["paint"] is None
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
    assert host_client.get(cal(tournament, table)).context["paint"] is None


def test_the_field_page_links_to_paint_mode(host_client, tournament, table):
    url = reverse("tournament:field_detail_all", kwargs={"slug": tournament.slug, "pk": table.pk})
    assert f"paint=field:{table.pk}" in host_client.get(url).content.decode()
