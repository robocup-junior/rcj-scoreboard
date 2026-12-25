"""Regression tests for manual scheduling, batch changes and shared timing rules."""

import datetime

import pytest
from auditlog.models import LogEntry
from django.core.exceptions import ValidationError
from django.urls import reverse

from core.forms.league import LeagueForm
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageFactory,
)
from soccer.models import LeagueScheduleOverrides, MatchReferee
from soccer.referees.assignments import assign_referee
from soccer.schedule.autoplace import autoplace_stage
from soccer.schedule.changes import ScheduleChangeError, resolve_match
from soccer.schedule.timing import effective_match_duration, effective_match_timing
from soccer.tests.calendar_moves_helpers import run_variants
from soccer.tests.factories import MatchRefereeFactory, RefereeTeamConflictFactory
from soccer.tests.schedule_changes_helpers import MIN, change, change_schedule
from soccer.tests.scheduling_helpers import (
    at,
    eligible_referee,
    open_field,
    pending_match,
    scheduled_match,
    slot_25,
    with_referees,
)
from soccer.views.autoplace import build_plan
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db


def _league_and_match_overrides_share_timing_and_validation(stage):
    override = LeagueScheduleOverrides.objects.create(league=stage.league, match_duration=18 * MIN)
    match = pending_match(stage, duration=None)
    assert effective_match_duration(match) == 18 * MIN
    timing = effective_match_timing(match)
    assert timing.period_duration == 9 * MIN
    assert timing.half_time_duration == 0 * MIN
    match.duration = 12 * MIN
    assert effective_match_duration(match) == 12 * MIN
    override.match_duration = 0 * MIN
    with pytest.raises(ValidationError):
        override.full_clean()


def _shared_field_allows_back_to_back_slots_of_different_leagues(tournament, league, stage):
    other_league = LeagueFactory(tournament=tournament)
    other_stage = StageFactory(league=other_league)
    for lg in (league, other_league):
        LeagueScheduleOverrides.objects.create(league=lg, match_duration=20 * MIN)
    field = open_field(tournament)
    scheduled_match(other_stage, field=field, duration=None)
    match = pending_match(stage, duration=None)
    report = autoplace_stage(with_referees(stage, 0))
    assert report.placed_count == 1
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 9, 20)


def _slot_ending_exactly_at_the_next_start_does_not_collide(tournament, league, stage):
    field = open_field(tournament, start=datetime.time(10))
    scheduled_match(StageFactory(league=league), field=field, start=at(tournament, 9, 35))
    match = pending_match(stage)
    autoplace_stage(with_referees(stage, 0))
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 10)


def _tournament_zero_ref_setting_places_without_referee_setup(stage):
    template = stage.league.tournament.schedule_template
    template.referees_per_match = 0
    template.save()
    open_field(stage.league.tournament)
    match = pending_match(stage)
    plan = build_plan(stage)
    referee_check = next(
        check for check in plan.preconditions if check.label == "Referee availability present"
    )
    assert referee_check.status == "ok"
    report = autoplace_stage(stage)
    assert report.placed_count == 1
    assert not MatchReferee.objects.filter(match=match).exists()


def _equal_workload_goes_to_the_less_experienced_for_an_ordinary_match(stage):
    open_field(stage.league.tournament)
    eligible_referee(stage.league, experience_level=4)
    low = eligible_referee(stage.league, experience_level=1)
    match = pending_match(stage)
    autoplace_stage(stage)
    assert MatchReferee.objects.get(match=match).referee == low


def _equal_workload_goes_to_the_more_experienced_for_a_knockout_match(league):
    tournament = league.tournament
    open_field(tournament)
    knockout = StageFactory(league=league, stage_type="single_elim")
    high = eligible_referee(league, experience_level=4)
    eligible_referee(league, experience_level=1)
    match = pending_match(knockout)
    autoplace_stage(knockout)
    assert MatchReferee.objects.get(match=match).referee == high


def _a_hand_set_importance_decides_who_gets_the_experienced_referee(stage):
    open_field(stage.league.tournament)
    high = eligible_referee(stage.league, experience_level=4)
    eligible_referee(stage.league, experience_level=1)
    match = pending_match(stage, importance_override=0.9)
    autoplace_stage(stage)
    assert MatchReferee.objects.get(match=match).referee == high


def _a_league_match_that_can_decide_who_qualifies_gets_the_experienced(stage):
    """A 4-team round robin, 2 qualify: A 6, B 3, C 3, D 0 with A-D and B-C left."""
    from core.tests.factories import StageEntryFactory, TeamFactory
    from soccer.models import SoccerStageConfig
    from soccer.tests.factories import (
        MatchFactory,
        SoccerStageConfigFactory,
        feed_cut,
        report_match,
    )

    SoccerStageConfigFactory(stage=stage)
    feed_cut(stage, 2)
    assert SoccerStageConfig.objects.get(stage=stage).stage.order < stage.order + 1
    open_field(stage.league.tournament)
    teams = [TeamFactory(league=stage.league) for _ in range(4)]
    for team in teams:
        StageEntryFactory(stage=stage, team=team)
    for a, b in [(0, 1), (0, 2), (1, 3), (2, 3)]:
        report_match(MatchFactory(stage=stage, home_team=teams[a], away_team=teams[b]), 1, 0)
    high = eligible_referee(stage.league, experience_level=4)
    eligible_referee(stage.league, experience_level=1)
    match = pending_match(stage, home_team=teams[0], away_team=teams[3])
    pending_match(stage, home_team=teams[1], away_team=teams[2])
    autoplace_stage(stage)
    assert MatchReferee.objects.get(match=match).referee == high


def _match_counts_even_out_and_the_report_shows_them(stage):
    tournament = stage.league.tournament
    slot_25(tournament)
    open_field(tournament, end=datetime.time(18))
    first = eligible_referee(stage.league, experience_level=4)
    second = eligible_referee(stage.league, experience_level=1)
    for sequence in range(1, 5):
        pending_match(stage, sequence=sequence)
    report = autoplace_stage(stage)
    counts = dict(report.referee_loads)
    assert counts == {str(first): 2, str(second): 2}


def _autoplace_tries_a_later_referee_availability_boundary(stage):
    tournament = stage.league.tournament
    slot_25(tournament)
    open_field(tournament)
    eligible_referee(stage.league, starts_at=at(tournament, 10))
    match = pending_match(stage)
    report = autoplace_stage(stage)
    assert report.placed_count == 1
    match.refresh_from_db()
    # The referee is free from 10:00; the 25-minute grid from 09:00 has its next point at 10:15.
    assert match.scheduled_start == at(tournament, 10, 15)


def _manual_schedules_without_field_availability_and_bumps_version(stage, host):
    match = pending_match(stage)
    field = FieldFactory(tournament=stage.league.tournament)
    change_schedule([change(match, field, at(stage.league.tournament, 10))], actor=host)
    match.refresh_from_db()
    assert (match.scheduled_start, match.field, match.version) == (
        at(stage.league.tournament, 10),
        field,
        1,
    )
    assert LogEntry.objects.filter(object_pk=str(match.pk), actor=host).exists()


def _schedule_change_audit_entry_is_displayable(stage, host):
    # auditlog's display code calls len() on every value; ints or dicts crash the admin.
    tournament = stage.league.tournament
    field = open_field(tournament)
    match = scheduled_match(stage, field=field)
    on_grid = match.scheduled_start + 40 * MIN
    replaced = MatchRefereeFactory(match=match, referee=eligible_referee(stage.league))
    match.refresh_from_db()
    refs = [eligible_referee(stage.league), eligible_referee(stage.league)]
    change_schedule([change(match, field, on_grid, refs=refs)], actor=host)
    entries = LogEntry.objects.filter(actor=host)
    entry = entries.get(content_type__model="match", object_pk=str(match.pk))
    assert set(entry.changes) == {"scheduled_start", "field"}
    assert all(isinstance(v, str) for pair in entry.changes.values() for v in pair)
    assert set(entry.changes_display_dict) == {"scheduled start", "field"}
    # Referee swaps are logged per assignment row, with ids that resolve on display.
    rows = entries.filter(content_type__model="matchreferee")
    created = rows.filter(action=LogEntry.Action.CREATE)
    assert sorted(e.changes["referee"][1] for e in created) == sorted(str(r.pk) for r in refs)
    assert rows.get(action=LogEntry.Action.DELETE).object_pk == str(replaced.pk)
    for row in rows:
        assert isinstance(row.changes_display_dict, dict)


# A team in two places at once is not here: it is confirmed, not refused (test_warning_registry).
def _manual_rejects_conflicts_without_writing(stage, problem):
    tournament = stage.league.tournament
    field = open_field(tournament)
    match = pending_match(stage)
    other_field = open_field(tournament)
    existing = scheduled_match(
        StageFactory(league=stage.league),
        start=at(tournament, 10),
        field=field if problem == "field" else other_field,
    )
    refs = None
    if problem == "referee":
        ref = eligible_referee(stage.league)
        MatchRefereeFactory(match=existing, referee=ref)
        refs = [ref]
    if problem == "window":
        with unlogged_writes("test data: a shorter field window"):
            field.availability.update(ends_at=datetime.time(10, 10))
    if problem == "foreign":
        field = FieldFactory()
    if problem == "league":
        field.leagues.add(LeagueFactory(tournament=tournament))
    version = match.version
    with pytest.raises(ScheduleChangeError):
        change_schedule([change(match, field, at(tournament, 10), refs=refs)])
    match.refresh_from_db()
    assert match.scheduled_start is None
    assert match.version == version
    assert not match.match_referees.exists()


def _manual_names_a_conflict_of_interest_and_writes_nothing(stage):
    tournament = stage.league.tournament
    field = open_field(tournament)
    match = pending_match(stage)
    ref = eligible_referee(stage.league)
    RefereeTeamConflictFactory(referee=ref, team=match.away_team)
    with pytest.raises(ScheduleChangeError) as exc:
        change_schedule([change(match, field, at(tournament, 10), refs=[ref])])
    assert exc.value.errors == [
        f"{match.code}: {ref}: conflict of interest with the away team ({match.away_team.name})."
    ]
    assert not match.match_referees.exists()


def _a_confirmed_conflicted_referee_moves_with_the_match(stage):
    tournament = stage.league.tournament
    field = open_field(tournament)
    match = pending_match(stage)
    ref = eligible_referee(stage.league)
    change_schedule([change(match, field, at(tournament, 10))])
    match.refresh_from_db()
    RefereeTeamConflictFactory(referee=ref, team=match.away_team)
    assign_referee(match, ref, confirm_conflict=True)  # confirmed on the match page
    match.refresh_from_db()

    change_schedule([change(match, field, at(tournament, 11))])

    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 11)
    assert list(match.match_referees.values_list("referee_id", flat=True)) == [ref.pk]


def _existing_referee_is_checked_on_kickoff_change(stage):
    tournament = stage.league.tournament
    field = open_field(tournament)
    ref = eligible_referee(stage.league, ends_at=at(tournament, 10))
    match = scheduled_match(stage, field=field)
    MatchRefereeFactory(match=match, referee=ref)
    with pytest.raises(ScheduleChangeError, match="unavailable"):
        change_schedule([change(match, field, at(tournament, 10))])
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 9)
    assert match.match_referees.get().referee == ref


def _batch_shift_ignores_selected_old_slots_and_preserves_spacing(stage):
    tournament = stage.league.tournament
    field = open_field(tournament)
    matches = [
        scheduled_match(stage, field=field, start=at(tournament, 9, minute)) for minute in (0, 30)
    ]
    change_schedule([change(m, field, m.scheduled_start + 30 * MIN) for m in matches])
    for match, minute in zip(matches, (30, 60), strict=True):
        match.refresh_from_db()
        assert match.scheduled_start == at(tournament, 9) + minute * MIN
        assert match.version == 1


def _batch_shift_rejects_every_row_when_one_clashes(stage):
    tournament = stage.league.tournament
    field = open_field(tournament)
    matches = [
        scheduled_match(stage, field=field, start=at(tournament, 9, minute)) for minute in (0, 30)
    ]
    scheduled_match(StageFactory(league=stage.league), field=field, start=at(tournament, 10))
    with pytest.raises(ScheduleChangeError):
        change_schedule([change(m, field, m.scheduled_start + 30 * MIN) for m in matches])
    for match, minute in zip(matches, (0, 30), strict=True):
        match.refresh_from_db()
        assert match.scheduled_start == at(tournament, 9, minute)
        assert match.version == 0


def _stale_version_rejects_including_referee_assignment_changes(stage):
    tournament = stage.league.tournament
    field = open_field(tournament)
    match = scheduled_match(stage, field=field)
    assign_referee(match, eligible_referee(stage.league))
    with pytest.raises(ScheduleChangeError) as exc:
        change_schedule([change(match, field, at(tournament, 10))])
    assert exc.value.stale
    match.refresh_from_db()
    assert match.version == 1
    assert match.scheduled_start == at(tournament, 9)


def _match_code_is_scoped_to_tournament(host_client, tournament):
    foreign = pending_match(StageFactory())
    path = reverse(
        "soccer:match_schedule", kwargs={"slug": tournament.slug, "number": foreign.number}
    )
    assert host_client.get(path).status_code == 404


def _resolve_changes_only_requested_match_and_obeys_setting(stage):
    tournament = stage.league.tournament
    slot_25(tournament)
    template = tournament.schedule_template
    template.referees_per_match = 0
    template.save()
    field = open_field(tournament)
    blocker = scheduled_match(stage, field=field)
    match = pending_match(stage)
    other = pending_match(stage)
    resolve_match(match, version=0)
    match.refresh_from_db()
    blocker.refresh_from_db()
    other.refresh_from_db()
    assert match.scheduled_start == at(tournament, 9, 25)
    assert match.version == 1
    assert blocker.scheduled_start == at(tournament, 9) and blocker.version == 0
    assert other.scheduled_start is None and other.version == 0


def _league_form_roundtrip_null_and_override(league):
    payload = {
        "name": league.name,
        "abbrev": league.abbrev,
        "league_type": "soccer",
        "points_win": 3,
        "points_draw": 1,
        "points_loss": 0,
        "bye_home_goals": 10,
        "match_duration_minutes": 17,
    }
    form = LeagueForm(payload, instance=league)
    assert form.is_valid(), form.errors
    form.save()
    override = LeagueScheduleOverrides.objects.get(league=league)
    assert override.match_duration == 17 * MIN
    payload.update(match_duration_minutes="")
    form = LeagueForm(payload, instance=league)
    assert form.is_valid(), form.errors
    form.save()
    assert not LeagueScheduleOverrides.objects.filter(league=league).exists()


def _league_form_preserves_short_stored_slots(league, seconds):
    LeagueScheduleOverrides.objects.create(
        league=league, match_duration=datetime.timedelta(seconds=seconds)
    )
    initial = LeagueForm(instance=league)
    payload = {
        "name": league.name,
        "abbrev": league.abbrev,
        "league_type": "soccer",
        "points_win": 3,
        "points_draw": 1,
        "points_loss": 0,
        "bye_home_goals": 10,
        "match_duration_minutes": initial.initial["match_duration_minutes"],
    }
    form = LeagueForm(payload, instance=league)
    assert form.is_valid(), form.errors
    form.save()
    assert LeagueScheduleOverrides.objects.get(league=league).match_duration == datetime.timedelta(
        seconds=seconds
    )


def _field_deleted_after_the_form_is_refused_under_the_lock(stage, host):
    """The form validated the field before the lock; a field gone by then is a clean error."""
    match = pending_match(stage)
    field = FieldFactory(tournament=stage.league.tournament)
    stale = change(match, field, at(stage.league.tournament, 10))
    type(field).objects.filter(pk=field.pk).delete()  # between form validation and the lock
    with pytest.raises(ScheduleChangeError) as exc:
        change_schedule([stale], actor=host)
    assert "Choose a field in this tournament" in exc.value.errors[0] and not exc.value.stale
    match.refresh_from_db()
    assert match.scheduled_start is None


def _a_pairing_pending_match_can_be_scheduled_and_given_a_referee(stage):
    tournament = stage.league.tournament
    field = open_field(tournament)
    ref = eligible_referee(stage.league)
    match = pending_match(stage, home_team=None, away_team=None, home_placeholder="Round 2 pairing")
    assert match.is_pairing_pending

    change_schedule([change(match, field, at(tournament, 10), refs=[ref])])

    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 10)
    assert match.status_label == "Pairing pending"
    row = MatchReferee.objects.get(match=match)
    row.full_clean()  # the conflict check skips the sides that are not known yet
    assert row.referee == ref


@pytest.mark.sweep
def test_schedule_changes_part_1(stage, tournament, league, host, host_client):
    """One world, each case a variant rolled back afterwards: building the world per test costs more than
    most cases spend checking. (Part 1 of 2.)"""
    run_variants(
        [
            _shared_field_allows_back_to_back_slots_of_different_leagues,
            _equal_workload_goes_to_the_more_experienced_for_a_knockout_match,
            _a_hand_set_importance_decides_who_gets_the_experienced_referee,
            _a_league_match_that_can_decide_who_qualifies_gets_the_experienced,
            (_manual_rejects_conflicts_without_writing, {"problem": "field"}),
            (_manual_rejects_conflicts_without_writing, {"problem": "window"}),
            (_manual_rejects_conflicts_without_writing, {"problem": "league"}),
            _batch_shift_ignores_selected_old_slots_and_preserves_spacing,
            _batch_shift_rejects_every_row_when_one_clashes,
            _stale_version_rejects_including_referee_assignment_changes,
            _resolve_changes_only_requested_match_and_obeys_setting,
            (_league_form_preserves_short_stored_slots, {"seconds": 90}),
            _field_deleted_after_the_form_is_refused_under_the_lock,
            _a_pairing_pending_match_can_be_scheduled_and_given_a_referee,
        ],
        stage=stage,
        tournament=tournament,
        league=league,
        host=host,
        host_client=host_client,
    )


def test_schedule_changes_part_2(stage, tournament, league, host, host_client):
    """One world, each case a variant rolled back afterwards: building the world per test costs more than
    most cases spend checking. (Part 2 of 2.)"""
    run_variants(
        [
            _league_and_match_overrides_share_timing_and_validation,
            _slot_ending_exactly_at_the_next_start_does_not_collide,
            _tournament_zero_ref_setting_places_without_referee_setup,
            _equal_workload_goes_to_the_less_experienced_for_an_ordinary_match,
            _match_counts_even_out_and_the_report_shows_them,
            _autoplace_tries_a_later_referee_availability_boundary,
            _manual_schedules_without_field_availability_and_bumps_version,
            _schedule_change_audit_entry_is_displayable,
            (_manual_rejects_conflicts_without_writing, {"problem": "referee"}),
            (_manual_rejects_conflicts_without_writing, {"problem": "foreign"}),
            _manual_names_a_conflict_of_interest_and_writes_nothing,
            _a_confirmed_conflicted_referee_moves_with_the_match,
            _existing_referee_is_checked_on_kickoff_change,
            _match_code_is_scoped_to_tournament,
            _league_form_roundtrip_null_and_override,
            (_league_form_preserves_short_stored_slots, {"seconds": 20}),
        ],
        stage=stage,
        tournament=tournament,
        league=league,
        host=host,
        host_client=host_client,
    )
