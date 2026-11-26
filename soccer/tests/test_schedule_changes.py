"""Regression tests for manual scheduling, batch changes and shared timing rules."""

import datetime
import re
import zoneinfo

import pytest
from auditlog.models import LogEntry
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from core.forms.tournament import LeagueForm
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageFactory,
    TournamentFactory,
)
from soccer import warnings as registry
from soccer.assignments import assign_referee
from soccer.fixtures.single_elim import plan_single_elim
from soccer.models import LeagueScheduleOverrides, Match, MatchReferee, SoccerStageConfig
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
        kwargs={"slug": match.stage.league.tournament.slug, "number": match.number},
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


def _seven_oclock_now(tournament):
    """Put the tournament in the time zone where it is 07:xx now, today being its day, so the
    real clock gives the "from now" warnings. Returns the minutes from now until 09:00."""
    now = timezone.now()
    offset = (7 - now.astimezone(datetime.UTC).hour + 12) % 24 - 12
    name = "Etc/GMT" if offset == 0 else f"Etc/GMT{'-' if offset > 0 else '+'}{abs(offset)}"
    local = now.astimezone(zoneinfo.ZoneInfo(name))
    tournament.timezone = name
    tournament.start_date = tournament.end_date = local.date()
    tournament.save()
    return (9 * 60) - (local.hour * 60 + local.minute)


@pytest.fixture
def seven_oclock(tournament):
    """:func:`_seven_oclock_now` before anything is built on the tournament's day."""
    return _seven_oclock_now(tournament)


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


def test_stale_http_submission_is_409(stage, host_client):
    match = pending_match(stage)
    field = FieldFactory(tournament=stage.league.tournament)
    Match.objects.filter(pk=match.pk).update(version=1)
    response = host_client.post(url(match), data(match, field))
    assert response.status_code == 409
    assert b"changed since" in response.content


def test_a_schedule_viewer_cannot_schedule(stage, schedule_viewer_for):
    viewer = schedule_viewer_for(stage.league.tournament)
    match = pending_match(stage)
    field = FieldFactory(tournament=stage.league.tournament)
    assert viewer.get(url(match)).status_code == 403
    assert viewer.post(url(match), data(match, field)).status_code == 403
    assert viewer.get(stage_url(stage)).status_code == 403


def test_match_code_is_scoped_to_tournament(host_client, tournament):
    foreign = pending_match(StageFactory())
    path = reverse(
        "soccer:match_schedule", kwargs={"slug": tournament.slug, "number": foreign.number}
    )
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
    assert b"Automatic scheduling is disabled" in response.content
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


@pytest.mark.parametrize("with_assignments", [False, True])
def test_resolve_short_notice_shows_its_proposal_and_confirms_only_displayed_kinds(
    host_client, stage, with_assignments
):
    tournament = stage.league.tournament
    to_nine = _seven_oclock_now(tournament)
    slot_25(tournament)
    field = open_field(tournament)  # opens at 09:00, the proposal
    match = (
        scheduled_match(stage, field=field, start=at(tournament, 10))
        if with_assignments
        else pending_match(stage)
    )
    if with_assignments:
        assistant = MatchRefereeFactory(
            match=match,
            referee=eligible_referee(stage.league),
            role=MatchReferee.Role.ASSISTANT,
            pinned=True,
        )
        main = MatchRefereeFactory(
            match=match,
            referee=eligible_referee(stage.league),
            role=MatchReferee.Role.MAIN,
            pinned=False,
        )
    template = tournament.schedule_template
    template.referees_per_match = 2 if with_assignments else 0
    threshold = template.rest_threshold_minutes = to_nine + 10  # 09:00 is short notice
    template.save()
    payload = {"action": "resolve", "version": match.version}
    before = (match.scheduled_start, match.field_id, match.version)

    response = host_client.post(url(match), payload)

    assert response.status_code == 400
    assert response.context["schedule_needs_confirm"]
    assert response.context["schedule_confirm_kinds"] == [registry.SHORT_NOTICE]
    proposal = response.context["resolved_placement"]
    assert proposal.start == at(tournament, 9) and proposal.field == field
    html = response.content.decode()
    assert "Proposed schedule" in html and "09:00" in html
    assert f"less than {threshold} minutes from now" in html
    resolve_form = next(
        form
        for form in re.findall(r"<form\b.*?</form>", html, flags=re.S)
        if 'value="resolve"' in form
    )
    assert 'name="confirm_kinds" value="short_notice"' in resolve_form
    assert 'name="confirm_blocked"' in resolve_form
    match.refresh_from_db()
    assert (match.scheduled_start, match.field_id, match.version) == before

    for kinds in ([], [registry.TEAM_REST]):
        refused = host_client.post(
            url(match), {**payload, "confirm_blocked": "1", "confirm_kinds": kinds}
        )
        assert refused.status_code == 400 and refused.context["schedule_needs_confirm"]
        match.refresh_from_db()
        assert (match.scheduled_start, match.field_id, match.version) == before

    accepted = host_client.post(
        url(match),
        {
            **payload,
            "confirm_blocked": "1",
            "confirm_kinds": response.context["schedule_confirm_kinds"],
        },
    )
    assert accepted.status_code == 302
    match.refresh_from_db()
    assert match.scheduled_start == proposal.start and match.field == proposal.field
    assert match.version == 1
    if with_assignments:
        assistant.refresh_from_db()
        main.refresh_from_db()
        assert assistant.role == MatchReferee.Role.ASSISTANT and assistant.pinned
        assert main.role == MatchReferee.Role.MAIN and not main.pinned
        assert set(match.match_referees.values_list("pk", flat=True)) == {assistant.pk, main.pk}
    entry = LogEntry.objects.filter(content_type__model="match", object_pk=str(match.pk)).latest(
        "pk"
    )
    assert "confirmed_short_notice" in entry.changes


@pytest.fixture
def planned_final_for_resolution(league):
    tournament = league.tournament
    slot_25(tournament)
    template = tournament.schedule_template
    template.referees_per_match = 0
    template.rest_threshold_minutes = 25
    template.save()
    stage = StageFactory(league=league, stage_type="single_elim")
    open_field(tournament, end=datetime.time(14))
    feeders = [
        scheduled_match(
            stage,
            sequence=index,
            code=f"{league.abbrev}#1:SF{index}",
            field=open_field(tournament, end=datetime.time(14)),
            start=at(tournament, 10, 30),
        )
        for index in (1, 2)
    ]
    final = pending_match(
        stage,
        sequence=3,
        home_team=None,
        away_team=None,
        home_placeholder=f"Winner of {feeders[0].code}",
        away_placeholder=f"Winner of {feeders[1].code}",
    )
    return final, feeders


def test_resolve_pending_final_keeps_rest_after_its_feeders(
    host_client, planned_final_for_resolution
):
    final, feeders = planned_final_for_resolution
    before = [(match.scheduled_start, match.field_id, match.version) for match in feeders]

    response = host_client.post(url(final), {"action": "resolve", "version": final.version})

    assert response.status_code == 302
    final.refresh_from_db()
    latest_end = max(match.scheduled_start + effective_match_duration(match) for match in feeders)
    assert final.scheduled_start >= latest_end + 25 * MIN
    assert final.version == 1 and final.is_pairing_pending
    for match, saved in zip(feeders, before, strict=True):
        match.refresh_from_db()
        assert (match.scheduled_start, match.field_id, match.version) == saved


def test_resolve_pending_final_refuses_an_unscheduled_feeder(
    host_client, planned_final_for_resolution
):
    final, feeders = planned_final_for_resolution
    feeder = feeders[0]
    feeder.scheduled_start = None
    feeder.field = None
    feeder.save(update_fields=["scheduled_start", "field"])

    response = host_client.post(url(final), {"action": "resolve", "version": final.version})

    assert response.status_code == 400
    assert (
        f"waits for match {feeder.code} to be scheduled".lower()
        in response.content.decode().lower()
    )
    final.refresh_from_db()
    assert final.scheduled_start is None and final.field_id is None and final.version == 0
    feeder.refresh_from_db()
    assert feeder.scheduled_start is None and feeder.field_id is None


def test_manual_pending_final_before_its_feeders_requires_confirmation(
    host_client, planned_final_for_resolution
):
    final, feeders = planned_final_for_resolution
    field = next(
        field
        for field in final.stage.league.tournament.fields.all()
        if field.pk not in {feeder.field_id for feeder in feeders}
    )
    payload = data(final, field, hour=9)

    response = host_client.post(url(final), payload)

    assert response.status_code == 400
    assert response.context["schedule_needs_confirm"]
    assert response.context["schedule_confirm_kinds"] == [registry.BEFORE_FEEDERS]
    assert 'name="confirm_kinds" value="before_feeders"' in response.content.decode()
    final.refresh_from_db()
    assert final.scheduled_start is None and final.field_id is None and final.version == 0
    refused = host_client.post(url(final), {**payload, "confirm_blocked": "1"})
    assert refused.status_code == 400
    final.refresh_from_db()
    assert final.scheduled_start is None and final.version == 0

    accepted = host_client.post(
        url(final),
        {
            **payload,
            "confirm_blocked": "1",
            "confirm_kinds": response.context["schedule_confirm_kinds"],
        },
    )
    assert accepted.status_code == 302
    final.refresh_from_db()
    assert final.scheduled_start == at(final.stage.league.tournament, 9)
    assert final.field == field and final.version == 1 and final.is_pairing_pending
    entry = LogEntry.objects.filter(content_type__model="match", object_pk=str(final.pk)).latest(
        "pk"
    )
    assert "confirmed_before_feeders" in entry.changes


@pytest.mark.parametrize("with_team_overlap", [False, True])
def test_manual_warning_retry_keeps_current_confirmation_level(
    host_client, seven_oclock, planned_final_for_resolution, with_team_overlap
):
    final, feeders = planned_final_for_resolution
    tournament = final.stage.league.tournament
    template = tournament.schedule_template
    template.rest_threshold_minutes = seven_oclock - 5  # 09:00 is not short notice yet
    template.save()
    field = next(
        field
        for field in tournament.fields.all()
        if field.pk not in {feeder.field_id for feeder in feeders}
    )
    if with_team_overlap:
        final.home_team = feeders[0].home_team
        final.save(update_fields=["home_team"])
        scheduled_match(
            StageFactory(league=final.stage.league),
            field=open_field(tournament),
            start=at(tournament, 9),
            home_team=final.home_team,
        )
    payload = data(final, field, hour=9)

    def confirm(response):
        button = (
            "confirm_red"
            if response.context["schedule_level"] == registry.RED
            else "confirm_blocked"
        )
        return host_client.post(
            url(final),
            {**payload, button: "1", "confirm_kinds": response.context["schedule_confirm_kinds"]},
        )

    first = host_client.post(url(final), payload)
    assert first.status_code == 400
    assert registry.BEFORE_FEEDERS in first.context["schedule_confirm_kinds"]
    assert registry.SHORT_NOTICE not in first.context["schedule_confirm_kinds"]
    # Meanwhile the organizers raise the threshold: 09:00 is now short notice.
    template.rest_threshold_minutes = seven_oclock + 5
    template.save()
    second = confirm(first)
    assert second.status_code == 400
    assert {registry.BEFORE_FEEDERS, registry.SHORT_NOTICE} <= set(
        second.context["schedule_confirm_kinds"]
    )
    if with_team_overlap:
        assert registry.TEAM_OVERLAP in second.context["schedule_confirm_kinds"]
    third = confirm(second)
    extra_confirmation = third.status_code == 400
    if extra_confirmation:
        assert third.context["schedule_level"] == registry.RED
        assert confirm(third).status_code == 302  # The existing flow is recoverable.
    else:
        assert third.status_code == 302
    final.refresh_from_db()
    assert final.scheduled_start == at(tournament, 9)
    assert second.context["schedule_level"] == (
        registry.RED if with_team_overlap else registry.AMBER
    ), f"The current red warning needed an extra confirmation: {extra_confirmation}"
    assert not extra_confirmation


def test_batch_feeder_warning_uses_all_proposed_times(planned_final_for_resolution):
    final, feeders = planned_final_for_resolution
    tournament = final.stage.league.tournament
    field = next(
        field
        for field in tournament.fields.all()
        if field.pk not in {feeder.field_id for feeder in feeders}
    )
    # Against the old 10:30 feeders, 10:00 would look invalid. The batch moves them too.
    changes = [change(feeder, feeder.field, at(tournament, 9)) for feeder in feeders]
    changes.append(change(final, field, at(tournament, 10)))

    change_schedule(changes)

    final.refresh_from_db()
    assert final.scheduled_start == at(tournament, 10)
    for feeder in feeders:
        feeder.refresh_from_db()
        assert feeder.scheduled_start == at(tournament, 9)


def test_batch_feeder_warning_detects_proposed_later_feeders(planned_final_for_resolution):
    final, feeders = planned_final_for_resolution
    tournament = final.stage.league.tournament
    field = next(
        field
        for field in tournament.fields.all()
        if field.pk not in {feeder.field_id for feeder in feeders}
    )
    # Against the old 10:30 feeders, 11:00 would look valid. The batch moves them later.
    changes = [change(feeder, feeder.field, at(tournament, 12)) for feeder in feeders]
    changes.append(change(final, field, at(tournament, 11)))

    with pytest.raises(ScheduleChangeError) as caught:
        change_schedule(changes)

    assert caught.value.needs_confirm
    assert caught.value.confirm_kinds == {registry.BEFORE_FEEDERS}
    final.refresh_from_db()
    assert final.scheduled_start is None and final.version == 0
    for feeder in feeders:
        feeder.refresh_from_db()
        assert feeder.scheduled_start == at(tournament, 10, 30) and feeder.version == 0


@pytest.mark.parametrize("acceptance", ["kinds", "problems"])
def test_moving_feeder_after_fixed_final_warns_and_logs_the_override(
    planned_final_for_resolution, acceptance
):
    final, feeders = planned_final_for_resolution
    tournament = final.stage.league.tournament
    final.scheduled_start = at(tournament, 11, 30)
    final.field = next(
        field
        for field in tournament.fields.all()
        if field.pk not in {feeder.field_id for feeder in feeders}
    )
    final.save(update_fields=["scheduled_start", "field"])
    saved_final = (final.scheduled_start, final.field_id, final.version)
    feeder = feeders[0]
    proposed = change(feeder, feeder.field, at(tournament, 12))

    with pytest.raises(ScheduleChangeError) as caught:
        change_schedule([proposed], accepted_problems={(final.pk, registry.BEFORE_FEEDERS)})
    assert caught.value.confirm_kinds == {registry.BEFORE_FEEDERS}
    feeder.refresh_from_db()
    assert feeder.scheduled_start == at(tournament, 10, 30) and feeder.version == 0

    accepted = (
        {"confirmed_kinds": {registry.BEFORE_FEEDERS}}
        if acceptance == "kinds"
        else {"accepted_problems": {(feeder.pk, registry.BEFORE_FEEDERS)}}
    )
    change_schedule([proposed], **accepted)

    feeder.refresh_from_db()
    assert feeder.scheduled_start == at(tournament, 12) and feeder.version == 1
    final.refresh_from_db()
    assert (final.scheduled_start, final.field_id, final.version) == saved_final
    entry = LogEntry.objects.filter(content_type__model="match", object_pk=str(feeder.pk)).latest(
        "pk"
    )
    assert "confirmed_before_feeders" in entry.changes
    # Re-saving only the assignments does not ask again about an unchanged accepted order.
    change_schedule([change(feeder, feeder.field, feeder.scheduled_start)])


def test_feeder_duration_override_uses_the_proposed_end(planned_final_for_resolution):
    final, feeders = planned_final_for_resolution
    tournament = final.stage.league.tournament
    final.scheduled_start = at(tournament, 11, 30)
    final.field = next(
        field
        for field in tournament.fields.all()
        if field.pk not in {feeder.field_id for feeder in feeders}
    )
    final.save(update_fields=["scheduled_start", "field"])
    feeder = feeders[0]
    proposed = ScheduleChange(
        feeder, feeder.version, feeder.scheduled_start, feeder.field, duration=75 * MIN
    )

    with pytest.raises(ScheduleChangeError) as caught:
        change_schedule([proposed])

    assert caught.value.needs_confirm
    assert caught.value.confirm_kinds == {registry.BEFORE_FEEDERS}
    feeder.refresh_from_db()
    assert feeder.duration == 25 * MIN and feeder.version == 0


@pytest.mark.parametrize("earlier_slot_occupied", [False, True])
def test_resolve_feeder_respects_the_already_timed_final(
    host_client, tournament, league, earlier_slot_occupied
):
    slot_25(tournament)
    template = tournament.schedule_template
    template.referees_per_match = 0
    template.rest_threshold_minutes = 0
    template.save()
    field = open_field(tournament)
    stage = StageFactory(league=league, stage_type="single_elim")
    SoccerStageConfig.objects.create(stage=stage, se_bracket_size=4, third_place_match=False)
    feeder, _other, final = plan_single_elim(stage)
    final.scheduled_start, final.field = at(tournament, 9, 25), field
    final.save(update_fields=["scheduled_start", "field"])
    if earlier_slot_occupied:
        scheduled_match(StageFactory(league=league), field=field)
    saved = (final.scheduled_start, final.field_id, final.version)
    feeder_before = (feeder.scheduled_start, feeder.field_id, feeder.version)

    response = host_client.post(url(feeder), {"action": "resolve", "version": feeder.version})

    feeder.refresh_from_db()
    if earlier_slot_occupied:
        assert response.status_code == 400
        assert "no valid slot" in response.content.decode().lower()
        assert (feeder.scheduled_start, feeder.field_id, feeder.version) == feeder_before
    else:
        assert response.status_code == 302
        assert feeder.scheduled_start == at(tournament, 9)
    final.refresh_from_db()
    assert (final.scheduled_start, final.field_id, final.version) == saved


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


def test_match_schedule_page_says_time_not_kickoff(host_client, stage):
    pending = pending_match(stage)
    page = host_client.get(url(pending)).content.decode()
    seen = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", page))
    assert " Time &amp; field " in seen  # the time card's heading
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
    assert "the field does not serve this league" in body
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


def test_the_old_stage_schedule_page_sends_everyone_to_the_fixtures_calendar(host_client, stage):
    from soccer.views.schedule import stage_schedule_url

    page = stage_url(stage)
    for response in (host_client.get(page), host_client.post(page, {"minutes": "5"})):
        assert response.status_code == 302 and response["Location"] == stage_schedule_url(stage)
    assert stage_schedule_url(stage).endswith("/entries/#fx-calendar")
