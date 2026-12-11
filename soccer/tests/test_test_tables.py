"""R11: a table can be a test table. Auto-place never uses it; a host can still put a match on
it by hand after a soft warning; it is marked in the lists and the calendar."""

import pytest
from auditlog.models import LogEntry
from django.urls import reverse

from core.tests.factories import FieldFactory
from soccer.models import Match
from soccer.schedule.autoplace import autoplace_stage, predict_autoplace
from soccer.schedule.changes import (
    TEST_TABLE,
    ScheduleChange,
    ScheduleChangeError,
    change_schedule,
)
from soccer.schedule.forms import table_label
from soccer.tests.calendar_moves_helpers import api, post
from soccer.tests.scheduling_helpers import at, eligible_referee, open_field, pending_match, slot_25

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _setup(tournament):
    slot_25(tournament)
    template = tournament.schedule_template
    template.rest_free_slots = 0
    template.save()


def _change(match, field, hour=9, minute=0):
    return ScheduleChange(
        match, match.version, at(match.stage.league.tournament, hour, minute), field
    )


def test_autoplace_skips_a_test_table_even_when_it_is_first_and_free(tournament, stage):
    test_table = open_field(tournament, name="Table 1", short_name="T1", is_test=True)
    real = open_field(tournament, name="Table 2", short_name="T2")
    match = pending_match(stage)
    eligible_referee(stage.league)
    autoplace_stage(stage, n_referees_per_match=0)
    match.refresh_from_db()
    assert match.field == real
    assert not Match.objects.filter(field=test_table).exists()


def test_autoplace_with_only_a_test_table_places_nothing(tournament, stage):
    open_field(tournament, name="Table 1", short_name="T1", is_test=True)
    match = pending_match(stage)
    report = autoplace_stage(stage, n_referees_per_match=0)
    match.refresh_from_db()
    assert match.field is None and match.scheduled_start is None
    assert report.unplaced


def test_prediction_never_uses_a_test_table(tournament, stage):
    open_field(tournament, name="Table 1", short_name="T1", is_test=True)
    real = open_field(tournament, name="Table 2", short_name="T2")
    pending_match(stage)
    report = predict_autoplace(stage, n_referees_per_match=0)
    assert [p.field for p in report.placed] == [real]


def test_a_test_table_does_not_set_the_league_grid_anchor(tournament, stage):
    from datetime import time

    open_field(
        tournament, name="Table 1", short_name="T1", start=time(8, 10), end=time(12), is_test=True
    )
    open_field(tournament, name="Table 2", short_name="T2", start=time(9), end=time(12))
    match = pending_match(stage)
    autoplace_stage(stage, n_referees_per_match=0)
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 9)


def test_manual_placement_on_a_test_table_warns_then_confirms_and_logs(tournament, stage):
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
    entry = LogEntry.objects.filter(object_pk=str(match.pk)).latest("timestamp")
    assert "confirmed_test_table" in entry.changes


def test_a_real_table_needs_no_test_table_confirmation(tournament, stage):
    real = open_field(tournament, name="Table 2", short_name="T2")
    match = pending_match(stage)
    change_schedule([_change(match, real)])
    match.refresh_from_db()
    assert match.field == real


def test_moving_a_match_already_on_a_test_table_in_time_does_not_ask_again(tournament, stage):
    test_table = open_field(tournament, name="Table 1", short_name="T1", is_test=True)
    match = pending_match(stage)
    change_schedule([_change(match, test_table)], confirmed_kinds={TEST_TABLE})
    match.refresh_from_db()
    change_schedule([_change(match, test_table, 9, 50)])
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 9, 50)


def test_a_calendar_move_onto_a_test_table_asks_then_confirms(client, tournament, stage, host):
    test_table = open_field(tournament, name="Table 1", short_name="T1", is_test=True)
    match = pending_match(stage)
    client.force_login(host)
    url = api("calendar_move", tournament)
    payload = {
        "match": match.pk,
        "version": match.version,
        "start": f"{tournament.start_date.isoformat()}T09:00",
        "table": test_table.pk,
    }
    first = post(client, url, payload)
    assert first.status_code == 409 and TEST_TABLE in first.json()["kinds"]
    assert any("This is a test field" in line for line in first.json()["warnings"])
    match.refresh_from_db()
    assert match.field is None
    second = post(client, url, {**payload, "confirm": {"kinds": first.json()["kinds"]}})
    assert second.status_code == 200
    match.refresh_from_db()
    assert match.field == test_table


def test_test_tables_are_marked_in_labels(tournament):
    plain = FieldFactory(tournament=tournament, name="Table 2", table_type="1v1")
    test = FieldFactory(tournament=tournament, name="Table 1", table_type="1v1", is_test=True)
    assert "test field" in table_label(test)
    assert "test field" not in table_label(plain)


def test_the_fields_page_marks_the_test_field(client, tournament, league, host):
    test = FieldFactory(tournament=tournament, name="Table 1", short_name="T1", is_test=True)
    FieldFactory(tournament=tournament, name="Table 2", short_name="T2")
    client.force_login(host)
    page = client.get(reverse("tournament:locations", kwargs={"slug": tournament.slug}))
    marked = {t["name"] for t in page.context["data"]["tables"] if t["test"]}
    assert marked == {"Table 1"}
    locations = {loc["id"]: loc for loc in page.context["panel_data"]["locations"]}
    assert locations[test.pk]["test"] is True


def test_the_panel_can_set_the_flag(client, tournament, league, host):
    field = FieldFactory(tournament=tournament, name="Table 9", short_name="T9")
    client.force_login(host)
    response = client.post(
        reverse("tournament:locations", kwargs={"slug": tournament.slug}),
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
