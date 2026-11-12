"""Calendar and capacity readers keep test tables and closed days distinct."""

import datetime as dt

import pytest

from core.calendar_page import build_calendar_data
from core.scopes import StaffSnapshot
from core.tests.factories import FieldFactory
from core.views.league import format_suggestion_inputs
from soccer.models import FieldHoursDay
from soccer.tests.scheduling_helpers import open_field
from soccer.views.autoplace import _field_window_summary

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("surface", ["calendar", "capacity", "summary"])
def test_test_tables_stay_visible_but_do_not_supply_automatic_grid_or_capacity(
    tournament, league, stage, surface
):
    tournament.end_date = tournament.start_date
    tournament.save()
    template = tournament.schedule_template
    template.grid_anchor = None
    template.default_match_duration = dt.timedelta(minutes=40)
    template.save()
    real = open_field(tournament, start=dt.time(9), end=dt.time(12))
    test = open_field(tournament, start=dt.time(8, 10), end=dt.time(18), is_test=True)
    if surface == "calendar":
        data = build_calendar_data(tournament, StaffSnapshot(everything=True))
        assert {t["id"] for t in data["tables"]} == {real.pk, test.pk}
        found = next(lg for lg in data["leagues"] if lg["id"] == league.pk)
        assert found["anchors"][tournament.start_date.isoformat()] == 9 * 60
    elif surface == "capacity":
        result = format_suggestion_inputs(league)
        assert result["n_fields"] == 1 and result["available_minutes"] == 180
    else:
        assert _field_window_summary(stage) == (1, 3.0)


@pytest.mark.parametrize("closed", [True, False])
def test_calendar_retains_closed_day_keys_without_inventing_unset_hours(tournament, league, closed):
    tournament.end_date = tournament.start_date
    tournament.save()
    table = FieldFactory(tournament=tournament)
    if closed:
        FieldHoursDay.objects.create(field=table, date=tournament.start_date)
    data = build_calendar_data(tournament, StaffSnapshot(everything=True))
    (shown,) = data["tables"]
    # The existing renderer draws closed shading for a present day with no open spans.
    assert shown["windows"] == ({tournament.start_date.isoformat(): []} if closed else {})


def test_closed_shading_uses_the_current_day_not_another_days_openings():
    import json
    import re
    import subprocess
    from pathlib import Path

    source = Path("static/js/calendar_app.js").read_text()
    expression = re.search(r"if \((.*?)\) \{ // closed outside the playing times", source)[1]
    # A decided closed day and a genuinely unconfigured day in the same payload.
    script = (
        'const t={windows:{"2027-01-01":[]}};'
        'const result=["2027-01-01","2027-01-02"].map(date=>{const day={date};return Boolean('
        + expression
        + ");});process.stdout.write(JSON.stringify(result));"
    )
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
    assert json.loads(result.stdout) == [True, False]
