"""Regression tests for manual scheduling, batch changes and shared timing rules."""

import datetime
import re
import zoneinfo

import pytest
from auditlog.models import LogEntry
from django.core.exceptions import ValidationError
from django.urls import reverse

from core.forms.tournament import LeagueForm
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageFactory,
    TournamentFactory,
)
from soccer.assignments import assign_referee
from soccer.models import LeagueScheduleOverrides, Match, MatchReferee
from soccer.schedule_changes import (
    ScheduleChange,
    ScheduleChangeError,
    change_schedule,
    resolve_match,
)
from soccer.schedule_forms import MatchScheduleForm
from soccer.schedule_problems import TEAM_REST
from soccer.scheduling import autoplace_stage, effective_match_duration, effective_match_timing
from soccer.tests.factories import MatchRefereeFactory, RefereeTeamConflictFactory
from soccer.tests.scheduling_helpers import (
    at,
    eligible_referee,
    open_field,
    pending_match,
    scheduled_match,
    slot_25,
)
from soccer.views.autoplace import build_plan
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db
MIN = datetime.timedelta(minutes=1)


def url(match):
    return reverse(
        "soccer:match_schedule",
        kwargs={"slug": match.stage.league.tournament.slug, "code": match.code},
    )


def stage_url(stage):
    return reverse(
        "soccer:stage_schedule",
        kwargs={
            "slug": stage.league.tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
        },
    )


def data(match, field, *, hour=10, **kwargs):
    return {
        "version": match.version,
        "scheduled_start": at(match.stage.league.tournament, hour).strftime("%Y-%m-%dT%H:%M"),
        "field": field.pk,
        **kwargs,
    }


def change(match, field, start, *, version=None, refs=None):
    return ScheduleChange(match, match.version if version is None else version, start, field, refs)


def test_league_and_match_overrides_share_timing_and_validation(stage):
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


def test_shared_field_allows_back_to_back_slots_of_different_leagues(tournament, league, stage):
    other_league = LeagueFactory(tournament=tournament)
    other_stage = StageFactory(league=other_league)
    for lg in (league, other_league):
        LeagueScheduleOverrides.objects.create(league=lg, match_duration=20 * MIN)
    field = open_field(tournament)
    scheduled_match(other_stage, field=field, duration=None)
    match = pending_match(stage, duration=None)
    report = autoplace_stage(stage, n_referees_per_match=0)
    assert report.placed_count == 1
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 9, 20)


def test_slot_ending_exactly_at_the_next_start_does_not_collide(tournament, league, stage):
    field = open_field(tournament, start=datetime.time(10))
    scheduled_match(StageFactory(league=league), field=field, start=at(tournament, 9, 35))
    match = pending_match(stage)
    autoplace_stage(stage, n_referees_per_match=0)
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 10)


def test_tournament_zero_ref_setting_places_without_referee_setup(stage):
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


def test_equal_workload_goes_to_the_less_experienced_for_an_ordinary_match(stage):
    open_field(stage.league.tournament)
    eligible_referee(stage.league, experience_level=4)
    low = eligible_referee(stage.league, experience_level=1)
    match = pending_match(stage)
    autoplace_stage(stage)
    assert MatchReferee.objects.get(match=match).referee == low


def test_equal_workload_goes_to_the_more_experienced_for_a_knockout_match(league):
    tournament = league.tournament
    open_field(tournament)
    knockout = StageFactory(league=league, stage_type="single_elim")
    high = eligible_referee(league, experience_level=4)
    eligible_referee(league, experience_level=1)
    match = pending_match(knockout)
    autoplace_stage(knockout)
    assert MatchReferee.objects.get(match=match).referee == high


def test_a_hand_set_importance_decides_who_gets_the_experienced_referee(stage):
    open_field(stage.league.tournament)
    high = eligible_referee(stage.league, experience_level=4)
    eligible_referee(stage.league, experience_level=1)
    match = pending_match(stage, importance_override=0.9)
    autoplace_stage(stage)
    assert MatchReferee.objects.get(match=match).referee == high


def test_a_knockout_set_to_normal_by_hand_goes_to_the_less_experienced(league):
    open_field(league.tournament)
    knockout = StageFactory(league=league, stage_type="single_elim")
    eligible_referee(league, experience_level=4)
    low = eligible_referee(league, experience_level=1)
    match = pending_match(knockout, importance_override=0.1)
    autoplace_stage(knockout)
    assert MatchReferee.objects.get(match=match).referee == low


def test_a_league_match_that_can_decide_who_qualifies_gets_the_experienced(stage):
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


def test_match_counts_even_out_and_the_report_shows_them(stage):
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


def test_autoplace_tries_a_later_referee_availability_boundary(stage):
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


def test_manual_schedules_without_field_availability_and_bumps_version(stage, host):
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


def test_schedule_change_audit_entry_is_displayable(stage, host):
    # auditlog's display code calls len() on every value; ints or dicts crash the admin.
    tournament = stage.league.tournament
    field = open_field(tournament)
    match = scheduled_match(stage, field=field)
    replaced = MatchRefereeFactory(match=match, referee=eligible_referee(stage.league))
    match.refresh_from_db()
    refs = [eligible_referee(stage.league), eligible_referee(stage.league)]
    change_schedule([change(match, field, at(tournament, 10), refs=refs)], actor=host)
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
@pytest.mark.parametrize("problem", ["field", "referee", "window", "foreign", "league"])
def test_manual_rejects_conflicts_without_writing(stage, problem):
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


def test_manual_names_a_conflict_of_interest_and_writes_nothing(stage):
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


def test_a_confirmed_conflicted_referee_moves_with_the_match(stage):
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


def test_existing_referee_is_checked_on_kickoff_change(stage):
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


def test_batch_shift_ignores_selected_old_slots_and_preserves_spacing(stage):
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


def test_batch_shift_rejects_every_row_when_one_clashes(stage):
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


def test_stale_version_rejects_including_referee_assignment_changes(stage):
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


def test_preview_never_writes_and_names_overlapping_matches(stage, host_client):
    tournament = stage.league.tournament
    field = open_field(tournament)
    match = pending_match(stage)
    blocker = scheduled_match(stage, field=field, start=at(tournament, 10))
    response = host_client.post(url(match) + "?preview=1", data(match, field))
    assert response.status_code == 200
    body = response.json()
    assert not body["valid"]
    assert body["overlaps"] == [{"code": blocker.code, "url": url(blocker)}]
    match.refresh_from_db()
    assert match.scheduled_start is None and match.version == 0


def test_quick_edit_and_batch_routes_work(stage, host_client):
    tournament = stage.league.tournament
    field = FieldFactory(tournament=tournament)
    match = pending_match(stage)
    assert host_client.get(stage_url(stage)).status_code == 200
    assert host_client.get(url(match)).status_code == 200
    response = host_client.post(url(match), data(match, field))
    assert response.status_code == 302
    match.refresh_from_db()
    response = host_client.post(
        stage_url(stage),
        {"matches": [match.pk], f"version_{match.pk}": match.version, "minutes": -15},
    )
    assert response.status_code == 302
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 9, 45)


def test_stale_http_submission_is_409(stage, host_client):
    match = pending_match(stage)
    field = FieldFactory(tournament=stage.league.tournament)
    Match.objects.filter(pk=match.pk).update(version=1)
    response = host_client.post(url(match), data(match, field))
    assert response.status_code == 409
    assert b"changed since" in response.content


def test_result_staff_cannot_schedule(stage, scorer_client):
    match = pending_match(stage)
    field = FieldFactory(tournament=stage.league.tournament)
    assert scorer_client.get(url(match)).status_code == 403
    assert scorer_client.post(url(match), data(match, field)).status_code == 403
    assert scorer_client.get(stage_url(stage)).status_code == 403


def test_match_code_is_scoped_to_tournament(host_client, tournament):
    foreign = pending_match(StageFactory())
    path = reverse("soccer:match_schedule", kwargs={"slug": tournament.slug, "code": foreign.code})
    assert host_client.get(path).status_code == 404


def test_ambiguous_local_time_rejected():
    tournament = TournamentFactory(
        timezone="Europe/Bratislava",
        start_date=datetime.date(2026, 10, 25),
        end_date=datetime.date(2026, 10, 25),
    )
    match = pending_match(StageFactory(league=LeagueFactory(tournament=tournament)))
    field = FieldFactory(tournament=tournament)
    form = MatchScheduleForm(data(match, field, scheduled_start="2026-10-25T02:30"), match=match)
    assert not form.is_valid()
    assert "scheduled_start" in form.errors


def test_failed_resolve_keeps_persisted_schedule_in_form(host_client, stage):
    tournament = stage.league.tournament
    field = open_field(tournament)
    match = scheduled_match(stage, field=field)
    template = tournament.schedule_template
    template.autoplace_enabled = False
    template.save()
    before = (match.scheduled_start, match.field_id, match.version)

    response = host_client.post(url(match), {"action": "resolve", "version": match.version})

    assert response.status_code == 400
    assert b"Automatic placement is disabled" in response.content
    assert b"This field is required" not in response.content
    assert response.context["form"]["field"].value() == field.pk
    local_start = match.scheduled_start.astimezone(zoneinfo.ZoneInfo(tournament.timezone))
    assert response.context["form"]["scheduled_start"].value() == local_start.replace(tzinfo=None)
    match.refresh_from_db()
    assert (match.scheduled_start, match.field_id, match.version) == before


def test_resolve_changes_only_requested_match_and_obeys_setting(stage):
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


def test_league_form_roundtrip_null_and_override(league):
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


@pytest.mark.parametrize("seconds", [20, 90])
def test_league_form_preserves_short_stored_slots(league, seconds):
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


def test_rejected_batch_keeps_selection_and_shift(host_client, stage):
    tournament = stage.league.tournament
    field = open_field(tournament)
    match = scheduled_match(stage, field=field)
    scheduled_match(StageFactory(league=stage.league), field=field, start=at(tournament, 9, 30))
    response = host_client.post(
        stage_url(stage),
        {
            "matches": [match.pk],
            f"version_{match.pk}": match.version,
            "minutes": "15",
        },
    )
    assert response.status_code == 400
    assert response.context["batch_form"]["minutes"].value() == "15"
    assert response.context["selected_count"] == 1
    assert next(row for row in response.context["rows"] if row["match"].pk == match.pk)["selected"]
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 9)


def test_stale_batch_keeps_old_versions_until_explicit_reload(host_client, stage):
    tournament = stage.league.tournament
    field = open_field(tournament)
    match = scheduled_match(stage, field=field)
    Match.objects.filter(pk=match.pk).update(version=1)
    payload = {"matches": [match.pk], f"version_{match.pk}": 0, "minutes": "15"}
    response = host_client.post(stage_url(stage), payload)
    assert response.status_code == 409
    assert response.context["schedule_stale"]
    row = next(row for row in response.context["rows"] if row["match"].pk == match.pk)
    assert row["selected"]
    assert str(row["submitted_version"]) == "0"
    assert response.context["batch_form"]["minutes"].value() == "15"
    assert host_client.post(stage_url(stage), payload).status_code == 409
    match.refresh_from_db()
    assert match.version == 1 and match.scheduled_start == at(tournament, 9)


def test_native_conflict_check_keeps_edits_without_saving(host_client, stage):
    match = pending_match(stage)
    field = FieldFactory(tournament=stage.league.tournament)
    payload = data(match, field, action="preview")
    response = host_client.post(url(match), payload)
    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/html")
    assert response.context["schedule_checked"]
    assert response.context["form"]["scheduled_start"].value() == payload["scheduled_start"]
    match.refresh_from_db()
    assert match.scheduled_start is None and match.version == 0


def test_timetable_groups_local_dates_and_disables_unscheduled_batch_rows(host_client, stage):
    tournament = stage.league.tournament
    field = open_field(tournament)
    pending = pending_match(stage)
    local_start = at(tournament, 0, 30)
    scheduled = scheduled_match(stage, field=field, start=local_start.astimezone(datetime.UTC))
    response = host_client.get(stage_url(stage))
    assert response.status_code == 200
    rows = {row["match"].pk: row for row in response.context["rows"]}
    assert rows[scheduled.pk]["day"] == tournament.start_date
    assert rows[scheduled.pk]["can_shift"]
    assert rows[pending.pk]["day"] is None
    assert not rows[pending.pk]["can_shift"]


def test_generated_match_reads_not_scheduled_on_schedule_and_match_pages(host_client, stage):
    """D-SCH-1 (#376): status stays "scheduled"; every page derives "Not scheduled"."""
    tournament = stage.league.tournament
    field = open_field(tournament)
    pending = pending_match(stage)
    placed = scheduled_match(stage, field=field, start=at(tournament, 10).astimezone(datetime.UTC))
    assert (pending.status, pending.is_unscheduled, pending.status_label) == (
        Match.Status.SCHEDULED,
        True,
        "Not scheduled",
    )
    assert (placed.is_unscheduled, placed.status_label) == (False, "Scheduled")

    body = host_client.get(stage_url(stage)).content.decode()
    assert "1 not scheduled" in body
    assert "Needs scheduling" not in body and ">Adjust<" not in body
    # The badge links to the same page as the row's Schedule button.
    assert f'<a class="soccer-status" data-status="unscheduled" href="{url(pending)}"' in body
    assert f'aria-label="Schedule {pending.code}">Schedule<' in body
    assert '<span class="soccer-status" data-status="scheduled">Scheduled</span>' in body
    assert "<span>Time</span>" in body

    schedule_page = host_client.get(url(pending)).content.decode()
    assert 'data-status="scheduled">Not scheduled</span>' in schedule_page
    edit_url = reverse("soccer:match_edit", kwargs={"slug": tournament.slug, "code": pending.code})
    match_page = host_client.get(edit_url).content.decode()
    assert "<span>Not scheduled</span>" in match_page
    assert "Schedule time, field and referees" in match_page


def test_match_schedule_page_says_time_not_kickoff(host_client, stage):
    pending = pending_match(stage)
    page = host_client.get(url(pending)).content.decode()
    assert "<h2>Time &amp; field</h2>" in page
    assert "<dt>Time</dt>" in page
    assert "Time, field and referees are checked as you edit." in page
    assert "Automatically choose a time, field and referees" in page
    assert "kickoff" not in page.lower()


def test_match_schedule_page_for_a_finished_match_says_it_cannot_be_scheduled(host_client, stage):
    match = pending_match(stage)
    with unlogged_writes("test data: a cancelled match"):
        Match.objects.filter(pk=match.pk).update(status=Match.Status.CANCELLED)
    page = host_client.get(url(match)).content.decode()
    assert "Only matches that are scheduled or played can be rescheduled." in page
    assert "adjusted" not in page


def test_stage_schedule_keeps_not_scheduled_for_matches_still_to_be_played(host_client, stage):
    tournament = stage.league.tournament
    cancelled = pending_match(stage)
    with unlogged_writes("test data: a cancelled match"):
        Match.objects.filter(pk=cancelled.pk).update(status=Match.Status.CANCELLED)
    pending = pending_match(stage)
    placed = scheduled_match(
        stage, field=open_field(tournament), start=at(tournament, 10).astimezone(datetime.UTC)
    )
    body = host_client.get(stage_url(stage)).content.decode()
    headings = re.findall(r'<h2 class="soccer-day">([^<]*)</h2>', body)
    assert headings[:2] == ["Not scheduled", "No time"]
    assert len(headings) == 3  # then the placed match's day
    # Each row sits under its own heading: the pending match first, the cancelled one after.
    order = [body.index(f'data-match-code="{m.code}"') for m in (pending, cancelled, placed)]
    assert order == sorted(order)
    cancelled_row = body[order[1] : order[2]]
    assert '<div class="soccer-fixture-time">—</div>' in cancelled_row
    assert '<strong class="soccer-missing">Not set</strong>' not in cancelled_row


def test_field_deleted_after_the_form_is_refused_under_the_lock(stage, host):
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


def test_q3_field_restricted_to_other_leagues_asks_for_a_red_confirmation(stage, host):
    from core.tests.factories import LeagueFactory
    from soccer import warnings as registry

    match = pending_match(stage)
    field = FieldFactory(tournament=stage.league.tournament)
    stale = change(match, field, at(stage.league.tournament, 10))
    field.leagues.set([LeagueFactory(tournament=stage.league.tournament)])
    with pytest.raises(ScheduleChangeError) as exc:
        change_schedule([stale], actor=host)
    assert exc.value.needs_confirm and exc.value.level == registry.RED
    assert "is not set up for" in exc.value.errors[0]
    assert registry.WRONG_LEAGUE_TABLE in exc.value.confirm_kinds
    match.refresh_from_db()
    assert match.scheduled_start is None
    change_schedule([stale], actor=host, confirmed_kinds=exc.value.confirm_kinds)
    match.refresh_from_db()
    assert match.field_id == field.pk and match.scheduled_start is not None


def test_importance_is_set_kept_and_cleared_from_the_match_editor(stage, host_client):
    field = FieldFactory(tournament=stage.league.tournament)
    match = pending_match(stage)
    # A form that never sends the field leaves the value alone.
    host_client.post(url(match), data(match, field))
    match.refresh_from_db()
    assert match.importance_override is None
    host_client.post(url(match), data(match, field, importance="important"))
    match.refresh_from_db()
    assert match.importance_override == 0.8
    entry = LogEntry.objects.filter(object_pk=str(match.pk)).latest("pk")
    assert entry.changes_dict["importance_override"] == ["None", "0.8"]
    # Untouched, or sent as the choice it already is: a finer value set elsewhere is kept.
    Match.objects.filter(pk=match.pk).update(importance_override=0.65)
    match.refresh_from_db()
    host_client.post(url(match), data(match, field, importance="important"))
    match.refresh_from_db()
    assert match.importance_override == 0.65
    host_client.post(url(match), data(match, field, importance="normal"))
    match.refresh_from_db()
    assert match.importance_override == 0.2
    host_client.post(url(match), data(match, field, importance=""))
    match.refresh_from_db()
    assert match.importance_override is None


def test_a_pairing_pending_match_can_be_scheduled_and_given_a_referee(stage):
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


def _rest_pair(stage):
    tournament = stage.league.tournament
    slot_25(tournament)
    tournament.schedule_template.rest_threshold_minutes = 25  # one slot, as these tests count
    tournament.schedule_template.save(update_fields=["rest_threshold_minutes"])
    field = open_field(tournament)
    team = scheduled_match(stage, start=at(tournament, 9), field=field).home_team
    other = pending_match(stage, home_team=team)
    return tournament, field, other


def test_breaking_team_rest_by_hand_warns_then_confirms_and_logs(stage):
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


def test_a_slot_with_the_rest_needs_no_confirmation(stage):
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


def test_staffing_a_match_that_is_already_back_to_back_needs_no_rest_confirmation(stage):
    tournament, field, match = _back_to_back(stage)
    ref = eligible_referee(stage.league)

    change_schedule([change(match, field, at(tournament, 9, 25), refs=[ref])])

    assert MatchReferee.objects.filter(match=match, referee=ref).exists()


def test_a_changed_slot_length_still_asks_about_rest(stage):
    tournament, field, match = _back_to_back(stage)

    with pytest.raises(ScheduleChangeError) as caught:
        change_schedule(
            [ScheduleChange(match, match.version, at(tournament, 9, 25), field, None, 20 * MIN)]
        )

    assert caught.value.needs_confirm and "dangerously close" in caught.value.errors[0]


def test_moving_a_back_to_back_match_still_asks_about_rest(stage):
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


def test_moving_a_played_match_asks_red_and_writes_nothing_until_confirmed(stage):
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


def test_a_save_that_changes_nothing_on_a_played_match_does_not_ask(stage):
    tournament = stage.league.tournament
    field = open_field(tournament)
    match = played_match(stage, field)
    change_schedule([change(match, field, at(tournament, 9))])  # same slot, same referees
    match.refresh_from_db()
    assert match.version == 1


def test_referees_of_a_played_match_change_through_the_schedule_with_the_red_confirmation(stage):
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


def test_a_played_match_still_cannot_be_put_where_it_physically_cannot_be(stage):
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


def test_a_cancelled_match_is_refused_with_a_clear_message(stage):
    tournament = stage.league.tournament
    field = open_field(tournament)
    match = scheduled_match(stage, field=field)
    with unlogged_writes("test data: a cancelled match"):
        Match.objects.filter(pk=match.pk).update(status=Match.Status.CANCELLED)
    match.refresh_from_db()
    with pytest.raises(ScheduleChangeError) as exc:
        change_schedule([change(match, field, at(tournament, 11))])
    assert "Only scheduled or played, non-bye matches can be rescheduled." in exc.value.errors[0]


def test_match_schedule_page_for_a_played_match_shows_the_red_note_and_confirms_red(
    host_client, stage
):
    tournament = stage.league.tournament
    field = open_field(tournament)
    match = played_match(stage, field)
    page = host_client.get(url(match)).content.decode()
    assert "data-played-note" in page and PLAYED_SENTENCE in page
    assert "Resolve automatically" not in page  # auto-resolve is for matches still to play

    payload = data(match, field, hour=11)
    asked = host_client.post(url(match), payload)
    assert asked.status_code == 400
    body = asked.content.decode()
    assert PLAYED_SENTENCE in body and 'data-confirm-level="red"' in body
    assert "the match was already played" in body
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 9)

    # The amber button never covers it.
    amber = host_client.post(
        url(match), {**payload, "confirm_blocked": "1", "confirm_kinds": "played_match"}
    )
    assert amber.status_code == 400
    done = host_client.post(
        url(match), {**payload, "confirm_red": "1", "confirm_kinds": "played_match"}
    )
    assert done.status_code == 302
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 11)
    assert match.status == Match.Status.COMPLETED


def test_stage_schedule_offers_played_matches_for_edit_and_shift(host_client, stage):
    tournament = stage.league.tournament
    field = open_field(tournament)
    match = played_match(stage, field)
    response = host_client.get(stage_url(stage))
    row = next(r for r in response.context["rows"] if r["match"].pk == match.pk)
    assert row["can_shift"]
    page = response.content.decode()
    assert f'data-quick-edit-toggle aria-controls="editor-{match.pk}"' in page


def test_the_schedule_pages_show_the_field_opening_hours(host_client, stage):
    """W-9: the hours are visible before placing or shifting, not only in the refusal."""
    tournament = stage.league.tournament
    field = open_field(tournament, start=datetime.time(10))
    match = pending_match(stage)
    for page in (url(match), stage_url(stage)):
        body = host_client.get(page).content.decode()
        assert "Field opening hours" in body
        assert field.name in body
        assert "10:00-" in body


def test_an_out_of_window_refusal_names_the_hours_the_field_is_open(stage):
    tournament = stage.league.tournament
    field = open_field(tournament, start=datetime.time(10))
    match = pending_match(stage)
    with pytest.raises(ScheduleChangeError) as caught:
        change_schedule([change(match, field, at(tournament, 20))])
    text = str(caught.value)
    assert f"{field.name} is open" in text and "10:00-12:00" in text


def test_q3_match_form_offers_every_table_and_a_wrong_league_one_asks_in_red(host_client, stage):
    from core.tests.factories import LeagueFactory

    tournament = stage.league.tournament
    own = open_field(tournament, name="Table 1")
    other_league = LeagueFactory(tournament=tournament, abbrev="OTH", league_type="soccer")
    foreign = open_field(tournament, name="Table 9")
    foreign.leagues.set([other_league])
    match = pending_match(stage)
    page = host_client.get(url(match)).content.decode()
    assert f"does not serve {stage.league.abbrev}" in page and "Table 9" in page
    payload = data(match, foreign, hour=9)
    asked = host_client.post(url(match), payload)
    body = asked.content.decode()
    assert asked.status_code == 400
    assert "is not set up for" in body and 'data-confirm-level="red"' in body
    assert "the table does not serve this league" in body
    match.refresh_from_db()
    assert match.scheduled_start is None
    # The amber button never covers it; the red one does, and it is logged.
    amber = host_client.post(
        url(match), {**payload, "confirm_blocked": "1", "confirm_kinds": "wrong_league_table"}
    )
    assert amber.status_code == 400
    done = host_client.post(
        url(match), {**payload, "confirm_red": "1", "confirm_kinds": "wrong_league_table"}
    )
    assert done.status_code == 302, re.findall(r"<li>(.*?)</li>", done.content.decode())
    match.refresh_from_db()
    assert match.field_id == foreign.pk
    entry = LogEntry.objects.filter(object_pk=str(match.pk)).latest("pk")
    assert "wrong_league_table" in entry.changes_dict["confirmed_red"][1]
    assert own.pk != foreign.pk


def test_q3_a_match_outside_the_tournament_dates_asks_in_red(host_client, stage):
    tournament = stage.league.tournament
    field = open_field(tournament)
    match = pending_match(stage)
    late = tournament.end_date + datetime.timedelta(days=5)
    payload = {
        **data(match, field),
        "scheduled_start": f"{late.isoformat()}T10:00",
    }
    asked = host_client.post(url(match), payload)
    assert asked.status_code == 400 and 'data-confirm-level="red"' in asked.content.decode()
    assert "tournament dates" in asked.content.decode()
