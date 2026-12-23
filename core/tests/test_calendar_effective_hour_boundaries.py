"""Calendar and capacity readers keep test tables and closed days distinct."""

import datetime as dt

import pytest

from core.calendar.page import build_calendar_data
from core.scopes import StaffSnapshot
from core.tests.factories import FieldFactory
from core.views.league import format_suggestion_inputs
from soccer.models import FieldHoursDay
from soccer.tests.scheduling_helpers import open_field
from soccer.views.autoplace import _field_window_summary

pytestmark = pytest.mark.django_db


def test_test_tables_stay_visible_but_do_not_supply_automatic_grid_or_capacity(
    tournament, league, stage
):
    tournament.end_date = tournament.start_date
    tournament.save()
    template = tournament.schedule_template
    template.grid_anchor = None
    template.default_match_duration = dt.timedelta(minutes=40)
    template.save()
    real = open_field(tournament, start=dt.time(9), end=dt.time(12))
    test = open_field(tournament, start=dt.time(8, 10), end=dt.time(18), is_test=True)
    data = build_calendar_data(tournament, StaffSnapshot(everything=True))
    assert {t["id"] for t in data["tables"]} == {real.pk, test.pk}
    found = next(lg for lg in data["leagues"] if lg["id"] == league.pk)
    assert found["anchors"][tournament.start_date.isoformat()] == 9 * 60
    result = format_suggestion_inputs(league)
    assert result["n_fields"] == 1 and result["available_minutes"] == 180
    assert _field_window_summary(stage) == (1, 3.0)


@pytest.mark.sweep
def test_calendar_retains_closed_day_keys_without_inventing_unset_hours(tournament, league):
    tournament.end_date = tournament.start_date
    tournament.save()
    closed = FieldFactory(tournament=tournament)
    unset = FieldFactory(tournament=tournament)
    FieldHoursDay.objects.create(field=closed, date=tournament.start_date)
    data = build_calendar_data(tournament, StaffSnapshot(everything=True))
    shown = {t["id"]: t for t in data["tables"]}
    # The existing renderer draws closed shading for a present day with no open spans.
    assert shown[closed.pk]["windows"] == {tournament.start_date.isoformat(): []}
    assert shown[unset.pk]["windows"] == {}
