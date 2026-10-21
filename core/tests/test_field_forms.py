import datetime

import pytest

from core.forms.field import FieldAvailabilityForm, FieldForm
from core.tests.factories import FieldFactory, LeagueFactory

pytestmark = pytest.mark.django_db


def test_field_form_pins_tournament_and_league_on_create():
    league = LeagueFactory()
    form = FieldForm(data={"name": "Field 01", "short_name": "F1"}, league=league)
    assert form.is_valid(), form.errors
    field = form.save()
    assert field.tournament_id == league.tournament_id
    assert list(field.leagues.all()) == [league]


@pytest.mark.parametrize("offset_days,warning_count", [(0, 0), (5, 1)])
def test_availability_form_warns_outside_range_but_stays_valid(offset_days, warning_count):
    field = FieldFactory()
    date = field.tournament.start_date + datetime.timedelta(days=offset_days)
    form = FieldAvailabilityForm(
        data={"date": date.isoformat(), "starts_at": "09:00", "ends_at": "12:00"}, field=field
    )
    assert form.is_valid(), form.errors
    assert len(form.warnings) == warning_count
    if warning_count:
        assert "outside the tournament window" in form.warnings[0]


def test_availability_form_rejects_ends_at_not_after_starts_at():
    field = FieldFactory()
    form = FieldAvailabilityForm(
        data={
            "date": field.tournament.start_date.isoformat(),
            "starts_at": "12:00",
            "ends_at": "12:00",
        },
        field=field,
    )
    assert not form.is_valid()
    assert "ends_at" in form.errors
