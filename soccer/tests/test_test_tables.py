"""R11: a table can be a test table. Auto-place never uses it; a host can still put a match on
it by hand after a soft warning; it is marked in the lists and the calendar."""

import pytest
from auditlog.models import LogEntry
from django.urls import reverse

from core.tests.factories import FieldFactory
from soccer.calendar.provider import table_badge
from soccer.models import Match
from soccer.schedule.autoplace import autoplace_stage, predict_autoplace
from soccer.schedule.changes import (
    CONFIRMABLE_KINDS,
    TEST_TABLE,
    ScheduleChange,
    ScheduleChangeError,
    change_schedule,
)
from soccer.schedule.forms import table_label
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


def test_test_table_is_a_confirmable_kind():
    assert TEST_TABLE in CONFIRMABLE_KINDS


def test_the_schedule_page_confirms_through_the_view(client, tournament, stage, host):
    test_table = open_field(tournament, name="Table 1", short_name="T1", is_test=True)
    match = pending_match(stage)
    client.force_login(host)
    url = reverse("soccer:match_schedule", kwargs={"slug": tournament.slug, "number": match.number})
    post = {
        "version": match.version,
        "scheduled_start": at(tournament, 9).strftime("%Y-%m-%dT%H:%M"),
        "field": test_table.pk,
    }
    first = client.post(url, post)
    assert "This is a test field" in first.content.decode()
    match.refresh_from_db()
    assert match.field is None
    second = client.post(url, {**post, "confirm_kinds": TEST_TABLE, "confirm_blocked": "1"})
    assert second.status_code == 302
    match.refresh_from_db()
    assert match.field == test_table


def test_test_tables_are_marked_in_labels_and_calendar_badges(tournament):
    plain = FieldFactory(tournament=tournament, name="Table 2", table_type="1v1")
    test = FieldFactory(tournament=tournament, name="Table 1", table_type="1v1", is_test=True)
    other = FieldFactory(tournament=tournament, name="Table 3", is_test=True)
    assert table_badge(plain) == "1v1"
    assert table_badge(test) == "1v1 · Test field"
    assert table_badge(other) == "Test field"
    assert "test field" in table_label(test)
    assert "test field" not in table_label(plain)


def test_field_lists_and_detail_show_the_mark(client, tournament, league, host):
    test = FieldFactory(tournament=tournament, name="Table 1", short_name="T1", is_test=True)
    FieldFactory(tournament=tournament, name="Table 2", short_name="T2")
    client.force_login(host)
    kw = {"slug": tournament.slug}
    html = client.get(reverse("tournament:field_list_all", kwargs=kw)).content.decode()
    assert html.count("Test field") == 1
    html = client.get(
        reverse("tournament:field_list", kwargs={**kw, "abbrev": league.abbrev})
    ).content.decode()
    assert html.count("Test field") == 1
    html = client.get(
        reverse("tournament:field_detail", kwargs={**kw, "abbrev": league.abbrev, "pk": test.pk})
    ).content.decode()
    assert "Test field" in html


def test_the_field_form_can_set_the_flag(client, tournament, league, host):
    client.force_login(host)
    url = reverse(
        "tournament:field_create", kwargs={"slug": tournament.slug, "abbrev": league.abbrev}
    )
    response = client.post(
        url,
        {
            "name": "Table 9",
            "short_name": "T9",
            "table_type": "other",
            "scope": "any",
            "is_test": "on",
        },
    )
    assert response.status_code == 302
    assert tournament.fields.get(name="Table 9").is_test is True
