"""Schedule change tests for team rest, played matches and red confirmations."""

import datetime

import pytest
from auditlog.models import LogEntry

from core.tests.factories import StageFactory
from soccer.models import Match, MatchReferee
from soccer.schedule.changes import (
    ScheduleChange,
    ScheduleChangeError,
    change_schedule,
)
from soccer.schedule.problems import TEAM_REST
from soccer.tests.calendar_moves_helpers import api, post, run_variants
from soccer.tests.schedule_changes_helpers import MIN, change, stage_url
from soccer.tests.scheduling_helpers import (
    at,
    eligible_referee,
    open_field,
    pending_match,
    scheduled_match,
    slot_25,
)
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db


def _rest_pair(stage):
    tournament = stage.league.tournament
    slot_25(tournament)
    tournament.schedule_template.rest_threshold_minutes = 25  # one slot, as these tests count
    tournament.schedule_template.save(update_fields=["rest_threshold_minutes"])
    field = open_field(tournament)
    team = scheduled_match(stage, start=at(tournament, 9), field=field).home_team
    other = pending_match(stage, home_team=team)
    return tournament, field, other


def _breaking_team_rest_by_hand_warns_then_confirms_and_logs(stage):
    tournament, field, match = _rest_pair(stage)
    # 09:25 directly after the team's 09:00-09:25 match: no free slot between them.
    with pytest.raises(ScheduleChangeError) as caught:
        change_schedule([change(match, field, at(tournament, 9, 25))])
    assert caught.value.needs_confirm and "dangerously close" in caught.value.errors[0]
    match.refresh_from_db()
    assert match.scheduled_start is None

    change_schedule([change(match, field, at(tournament, 9, 25))], confirmed_kinds={TEAM_REST})

    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 9, 25)
    entry = LogEntry.objects.filter(object_pk=str(match.pk)).latest("timestamp")
    assert "confirmed_team_rest" in entry.changes


def _a_slot_with_the_rest_needs_no_confirmation(stage):
    tournament, field, match = _rest_pair(stage)
    change_schedule([change(match, field, at(tournament, 9, 50))])
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 9, 50)


def _back_to_back(stage):
    """Two matches of one team placed directly after each other (a schedule from before rest)."""
    tournament = stage.league.tournament
    slot_25(tournament)
    field = open_field(tournament)
    first = scheduled_match(stage, start=at(tournament, 9), field=field)
    second = scheduled_match(
        stage, start=at(tournament, 9, 25), field=field, home_team=first.home_team
    )
    return tournament, field, second


def _staffing_a_match_that_is_already_back_to_back_needs_no_rest_confirmation(stage):
    tournament, field, match = _back_to_back(stage)
    ref = eligible_referee(stage.league)

    change_schedule([change(match, field, at(tournament, 9, 25), refs=[ref])])

    assert MatchReferee.objects.filter(match=match, referee=ref).exists()


def _a_changed_slot_length_still_asks_about_rest(stage):
    tournament, field, match = _back_to_back(stage)

    with pytest.raises(ScheduleChangeError) as caught:
        change_schedule(
            [ScheduleChange(match, match.version, at(tournament, 9, 25), field, None, 20 * MIN)]
        )

    assert caught.value.needs_confirm and "dangerously close" in caught.value.errors[0]


def _moving_a_back_to_back_match_still_asks_about_rest(stage):
    tournament, field, match = _back_to_back(stage)

    with pytest.raises(ScheduleChangeError) as caught:
        change_schedule([change(match, field, at(tournament, 9, 30))])

    assert caught.value.needs_confirm


# --- W-3: a played match can be moved and re-staffed, with the red confirmation -----------------

PLAYED_SENTENCE = (
    "This match has already been played. Its result stays; only the schedule record changes."
)


def played_match(stage, field, *, hour=9):
    match = scheduled_match(stage, field=field, start=at(stage.league.tournament, hour))
    win = stage.league.scoring().points_win
    with unlogged_writes("test data: a played match"):
        Match.objects.filter(pk=match.pk).update(
            status=Match.Status.COMPLETED,
            home_goals=2,
            away_goals=1,
            home_points=win,
            away_points=0,
        )
    match.refresh_from_db()
    return match


def _moving_a_played_match_asks_red_and_writes_nothing_until_confirmed(stage):
    tournament = stage.league.tournament
    field = open_field(tournament)
    match = played_match(stage, field)
    with pytest.raises(ScheduleChangeError) as exc:
        change_schedule([change(match, field, at(tournament, 11))])
    assert exc.value.needs_confirm and exc.value.level == "red"
    assert exc.value.errors == [f"{match.code}: {PLAYED_SENTENCE}"]
    assert "played_match" in exc.value.confirm_kinds
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 9) and match.version == 0

    # The preview (dry run) asks the same and still writes nothing.
    with pytest.raises(ScheduleChangeError) as exc:
        change_schedule([change(match, field, at(tournament, 11))], persist=False)
    assert exc.value.needs_confirm

    change_schedule([change(match, field, at(tournament, 11))], confirmed_kinds={"played_match"})
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 11) and match.version == 1
    assert (match.status, match.home_goals, match.away_goals) == (Match.Status.COMPLETED, 2, 1)
    entry = LogEntry.objects.filter(
        object_pk=str(match.pk), changes__has_key="confirmed_played_match"
    )
    assert entry.exists()  # the confirmation is on the audit trail


def _a_save_that_changes_nothing_on_a_played_match_does_not_ask(stage):
    tournament = stage.league.tournament
    field = open_field(tournament)
    match = played_match(stage, field)
    change_schedule([change(match, field, at(tournament, 9))])  # same slot, same referees
    match.refresh_from_db()
    assert match.version == 1


def _referees_of_a_played_match_change_through_the_schedule_with_the_red_confirmation(stage):
    tournament = stage.league.tournament
    field = open_field(tournament)
    match = played_match(stage, field)
    ref = eligible_referee(stage.league)
    with pytest.raises(ScheduleChangeError) as exc:
        change_schedule([change(match, field, at(tournament, 9), refs=[ref])])
    assert exc.value.needs_confirm and exc.value.level == "red"
    assert not match.match_referees.exists()
    change_schedule(
        [change(match, field, at(tournament, 9), refs=[ref])], confirmed_kinds={"played_match"}
    )
    assert match.match_referees.filter(referee=ref).exists()


def _a_played_match_still_cannot_be_put_where_it_physically_cannot_be(stage):
    """The red confirmation covers the played match, not a table used twice."""
    tournament = stage.league.tournament
    field = open_field(tournament)
    match = played_match(stage, field)
    scheduled_match(StageFactory(league=stage.league), start=at(tournament, 11), field=field)
    with pytest.raises(ScheduleChangeError) as exc:
        change_schedule(
            [change(match, field, at(tournament, 11))], confirmed_kinds={"played_match"}
        )
    assert not exc.value.needs_confirm


def _a_cancelled_match_is_refused_with_a_clear_message(stage):
    tournament = stage.league.tournament
    field = open_field(tournament)
    match = scheduled_match(stage, field=field)
    with unlogged_writes("test data: a cancelled match"):
        Match.objects.filter(pk=match.pk).update(status=Match.Status.CANCELLED)
    match.refresh_from_db()
    with pytest.raises(ScheduleChangeError) as exc:
        change_schedule([change(match, field, at(tournament, 11))])
    assert "Only scheduled or played, non-bye matches can be rescheduled." in exc.value.errors[0]


def _moving_a_played_match_on_the_calendar_asks_in_red_and_keeps_its_result(host_client, stage):
    tournament = stage.league.tournament
    field = open_field(tournament)
    match = played_match(stage, field)
    url = api("calendar_move", tournament)
    payload = {
        "match": match.pk,
        "version": match.version,
        "start": f"{tournament.start_date.isoformat()}T11:00",
        "table": field.pk,
    }
    asked = post(host_client, url, payload)
    assert asked.status_code == 409 and asked.json()["strong"]
    assert any(PLAYED_SENTENCE in line for line in asked.json()["warnings"])
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 9)

    # The amber answer (the kinds alone) never covers it; the red one does.
    payload["confirm"] = {"kinds": asked.json()["kinds"]}
    assert post(host_client, url, payload).status_code == 409
    payload["confirm"] = {"kinds": asked.json()["kinds"], "accepted": asked.json()["accepted"]}
    assert post(host_client, url, payload).status_code == 200
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 11)
    assert match.status == Match.Status.COMPLETED


def _an_out_of_window_refusal_names_the_hours_the_field_is_open(stage):
    tournament = stage.league.tournament
    field = open_field(tournament, start=datetime.time(10))
    match = pending_match(stage)
    with pytest.raises(ScheduleChangeError) as caught:
        change_schedule([change(match, field, at(tournament, 20))])
    text = str(caught.value)
    assert f"{field.name} is open" in text and "10:00-12:00" in text


def _the_old_stage_schedule_page_sends_everyone_to_the_fixtures_calendar(host_client, stage):
    from soccer.views.schedule import stage_schedule_url

    page = stage_url(stage)
    for response in (host_client.get(page), host_client.post(page, {"minutes": "5"})):
        assert response.status_code == 302 and response["Location"] == stage_schedule_url(stage)
    assert stage_schedule_url(stage).endswith("/entries/#fx-calendar")


def test_schedule_changes_confirmations(stage, host_client, host):
    """One world, each case a variant rolled back afterwards: building the world per test costs more than
    most cases spend checking."""
    run_variants(
        [
            _breaking_team_rest_by_hand_warns_then_confirms_and_logs,
            _a_slot_with_the_rest_needs_no_confirmation,
            _staffing_a_match_that_is_already_back_to_back_needs_no_rest_confirmation,
            _a_changed_slot_length_still_asks_about_rest,
            _moving_a_back_to_back_match_still_asks_about_rest,
            _moving_a_played_match_asks_red_and_writes_nothing_until_confirmed,
            _a_save_that_changes_nothing_on_a_played_match_does_not_ask,
            _referees_of_a_played_match_change_through_the_schedule_with_the_red_confirmation,
            _a_played_match_still_cannot_be_put_where_it_physically_cannot_be,
            _a_cancelled_match_is_refused_with_a_clear_message,
            _moving_a_played_match_on_the_calendar_asks_in_red_and_keeps_its_result,
            _an_out_of_window_refusal_names_the_hours_the_field_is_open,
            _the_old_stage_schedule_page_sends_everyone_to_the_fixtures_calendar,
        ],
        stage=stage,
        host_client=host_client,
        host=host,
    )
