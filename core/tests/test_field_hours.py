"""W-11: the bulk field-hours editor (days x fields, with apply to all)."""

import datetime

import pytest
from django.urls import reverse

from core.tests.factories import FieldFactory
from soccer.models import FieldAvailability
from soccer.tests.factories import FieldAvailabilityFactory

pytestmark = pytest.mark.django_db


def url(t):
    return reverse("tournament:field_hours", kwargs={"slug": t.slug})


@pytest.fixture
def world(tournament):
    tournament.end_date = tournament.start_date + datetime.timedelta(days=2)
    tournament.save()
    fields = [FieldFactory(tournament=tournament, name=f"Field {n}") for n in (1, 2, 3)]
    return tournament, fields


def save(client, t, body, **kwargs):
    """A save, past the confirmation that names what it replaces."""
    return client.post(url(t), {**body, "confirm_replace": "1"}, **kwargs)


def windows(field):
    return [
        (str(w.date), f"{w.starts_at:%H:%M}", f"{w.ends_at:%H:%M}")
        for w in field.availability.order_by("date")
    ]


def test_the_grid_lists_every_field_and_day(host_client, world):
    t, fields = world
    html = host_client.get(url(t)).content.decode()
    for f in fields:
        assert f.name in html
    assert html.count('name="all_start_') == 3


def test_apply_to_all_fields_sets_a_day_on_every_field(host_client, world):
    t, fields = world
    day = t.start_date.isoformat()
    response = save(host_client, t, {f"all_start_{day}": "09:20", f"all_end_{day}": "18:00"})
    assert response.status_code == 302
    for f in fields:
        assert windows(f) == [(day, "09:20", "18:00")]


def test_cells_and_all_days_on_one_field(host_client, world):
    t, (a, b, c) = world
    d0 = t.start_date
    body = {f"row_start_{a.pk}": "10:00", f"row_end_{a.pk}": "12:40"}
    body[f"start_{b.pk}_{d0}"], body[f"end_{b.pk}_{d0}"] = "09:00", "11:00"
    save(host_client, t, body)
    assert len(windows(a)) == 3  # every day
    assert windows(b) == [(str(d0), "09:00", "11:00")]
    assert windows(c) == []


def test_emptying_a_cell_closes_that_day_and_other_windows_stay(host_client, world):
    t, (a, _b, _c) = world
    d0, d1 = t.start_date, t.start_date + datetime.timedelta(days=1)
    FieldAvailabilityFactory(
        field=a, date=d0, starts_at=datetime.time(9), ends_at=datetime.time(12)
    )
    FieldAvailabilityFactory(
        field=a, date=d1, starts_at=datetime.time(9), ends_at=datetime.time(12)
    )
    save(
        host_client,
        t,
        {
            f"start_{a.pk}_{d0}": "",
            f"end_{a.pk}_{d0}": "",
            f"start_{a.pk}_{d1}": "09:00",
            f"end_{a.pk}_{d1}": "12:00",
        },
    )
    assert [w[0] for w in windows(a)] == [str(d1)]


def test_a_day_with_several_windows_is_left_alone(host_client, world):
    t, (a, *_rest) = world
    d0 = t.start_date
    FieldAvailabilityFactory(
        field=a, date=d0, starts_at=datetime.time(9), ends_at=datetime.time(11)
    )
    FieldAvailabilityFactory(
        field=a, date=d0, starts_at=datetime.time(13), ends_at=datetime.time(17)
    )
    day = d0.isoformat()
    save(host_client, t, {f"all_start_{day}": "08:00", f"all_end_{day}": "09:00"})
    assert FieldAvailability.objects.filter(field=a, date=d0).count() == 2


def test_a_half_filled_cell_saves_nothing(host_client, world):
    t, (a, b, _c) = world
    day = t.start_date
    response = save(
        host_client,
        t,
        {
            f"all_start_{day}": "09:00",
            f"all_end_{day}": "10:00",
            f"start_{a.pk}_{day}": "09:00",
            f"end_{b.pk}_{day}": "",
        },
    )
    assert response.status_code == 400
    assert FieldAvailability.objects.count() == 0


def test_a_closing_time_before_the_opening_time_is_refused(host_client, world):
    t, _fields = world
    day = t.start_date.isoformat()
    response = save(host_client, t, {f"all_start_{day}": "18:00", f"all_end_{day}": "09:00"})
    assert response.status_code == 400
    assert FieldAvailability.objects.count() == 0
    assert "closing time must be after" in response.content.decode()


def test_a_save_first_says_which_hours_it_replaces_and_writes_nothing(host_client, world):
    t, (a, _b, _c) = world
    d0 = t.start_date
    FieldAvailabilityFactory(
        field=a, date=d0, starts_at=datetime.time(9), ends_at=datetime.time(12)
    )
    body = {f"start_{a.pk}_{d0}": "10:00", f"end_{a.pk}_{d0}": "18:00"}
    response = host_client.post(url(t), body)
    html = response.content.decode()
    assert response.status_code == 200
    assert "<strong>Replaces:</strong>" in html
    assert f"Field 1 {d0:%a %d %b}: 09:00 to 12:00 becomes 10:00 to 18:00" in html
    assert 'name="confirm_replace"' in html
    assert windows(a) == [(str(d0), "09:00", "12:00")]  # nothing written yet
    # Posting what the page carries (hidden fields) applies it.
    assert save(host_client, t, body).status_code == 302
    assert windows(a) == [(str(d0), "10:00", "18:00")]


def test_closing_a_day_is_named_in_the_confirmation(host_client, world):
    t, (a, _b, _c) = world
    d0 = t.start_date
    FieldAvailabilityFactory(
        field=a, date=d0, starts_at=datetime.time(9), ends_at=datetime.time(12)
    )
    html = host_client.post(
        url(t), {f"start_{a.pk}_{d0}": "", f"end_{a.pk}_{d0}": ""}
    ).content.decode()
    assert f"Field 1 {d0:%a %d %b}: 09:00 to 12:00 becomes closed" in html
