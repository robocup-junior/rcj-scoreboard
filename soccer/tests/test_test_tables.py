"""R11: a table can be a test table. Auto-place never uses it; a host can still put a match on
it by hand after a soft warning; it is marked in the lists and the calendar."""

import pytest

from core.tests.factories import FieldFactory
from soccer.models import Match
from soccer.schedule.autoplace import autoplace_stage, predict_autoplace
from soccer.schedule.changes import ScheduleChange, ScheduleChangeError
from soccer.schedule.warnings import TEST_TABLE
from soccer.tests.audit_helpers import log_entries
from soccer.tests.schedule_changes_helpers import change_schedule
from soccer.tests.scheduling_helpers import (
    at,
    eligible_referee,
    open_field,
    pending_match,
    slot_25,
    with_referees,
)
from tests.facets import scenario
from tests.helpers import url

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


@pytest.fixture(autouse=True)
def _setup(tournament):
    slot_25(tournament)


def _change(match, field, hour=9, minute=0):
    return ScheduleChange(
        match, match.version, at(match.stage.league.tournament, hour, minute), field
    )


def facet_autoplace_skips_a_test_table_even_when_it_is_first_and_free(tournament, stage):
    test_table = open_field(tournament, name="Table 1", short_name="T1", is_test=True)
    real = open_field(tournament, name="Table 2", short_name="T2")
    match = pending_match(stage)
    eligible_referee(stage.league)
    predicted = predict_autoplace(with_referees(stage, 0))
    assert [p.field for p in predicted.placed] == [real]
    autoplace_stage(with_referees(stage, 0))
    match.refresh_from_db()
    assert match.field == real
    assert not Match.objects.filter(field=test_table).exists()


def facet_autoplace_with_only_a_test_table_places_nothing(tournament, stage):
    open_field(tournament, name="Table 1", short_name="T1", is_test=True)
    match = pending_match(stage)
    report = autoplace_stage(with_referees(stage, 0))
    match.refresh_from_db()
    assert match.field is None and match.scheduled_start is None
    assert report.unplaced


def facet_a_test_table_does_not_set_the_league_grid_anchor(tournament, stage):
    from datetime import time

    open_field(
        tournament, name="Table 1", short_name="T1", start=time(8, 10), end=time(12), is_test=True
    )
    open_field(tournament, name="Table 2", short_name="T2", start=time(9), end=time(12))
    match = pending_match(stage)
    autoplace_stage(with_referees(stage, 0))
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 9)


def facet_manual_placement_on_a_test_table_warns_then_confirms_and_logs(tournament, stage):
    test_table = open_field(tournament, name="Table 1", short_name="T1", is_test=True)
    match = pending_match(stage)
    with pytest.raises(ScheduleChangeError) as caught:
        change_schedule([_change(match, test_table)])
    assert caught.value.needs_confirm
    assert "This is a test field" in caught.value.errors[0]
    assert TEST_TABLE in caught.value.confirm_kinds
    match.refresh_from_db()
    assert match.field is None

    change_schedule([_change(match, test_table)], confirmed_kinds={TEST_TABLE})
    match.refresh_from_db()
    assert match.field == test_table
    entry = log_entries(match).last()
    assert "confirmed_test_table" in entry.changes


def facet_moving_a_match_already_on_a_test_table_in_time_does_not_ask_again(tournament, stage):
    test_table = open_field(tournament, name="Table 1", short_name="T1", is_test=True)
    match = pending_match(stage)
    change_schedule([_change(match, test_table)], confirmed_kinds={TEST_TABLE})
    match.refresh_from_db()
    change_schedule([_change(match, test_table, 9, 50)])
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 9, 50)


def facet_the_fields_page_marks_the_test_field(host_client, tournament, league):
    test = FieldFactory(tournament=tournament, name="Table 1", short_name="T1", is_test=True)
    FieldFactory(tournament=tournament, name="Table 2", short_name="T2")
    page = host_client.get(url("locations", tournament))
    marked = {t["name"] for t in page.context["data"]["tables"] if t["test"]}
    assert marked == {"Table 1"}
    locations = {loc["id"]: loc for loc in page.context["panel_data"]["locations"]}
    assert locations[test.pk]["test"] is True


def facet_the_panel_can_set_the_flag(host_client, tournament, league):
    field = FieldFactory(tournament=tournament, name="Table 9", short_name="T9")
    response = host_client.post(
        url("locations", tournament),
        {
            "action": "save",
            "pk": field.pk,
            "name": "Table 9",
            "table_type": "other",
            "is_test": "on",
        },
    )
    assert response.status_code == 302
    assert tournament.fields.get(name="Table 9").is_test is True


test_test_tables = scenario("stage", "client", "host")
