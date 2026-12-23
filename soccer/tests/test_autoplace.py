"""End-to-end tests for ``autoplace_stage`` / ``predict_autoplace``."""

import contextlib
import datetime

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from prometheus_client import REGISTRY

from core.models import StageRound, Tournament
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
    UserFactory,
)
from soccer.models import Match, MatchReferee, ScheduleTemplate
from soccer.referees.assignments import assign_referee
from soccer.schedule import autoplace as scheduling
from soccer.schedule.report import UnplacedReason
from soccer.tests.autoplace_helpers import field as field
from soccer.tests.autoplace_helpers import no_rest as no_rest
from soccer.tests.autoplace_helpers import ref as ref
from soccer.tests.factories import MatchRefereeFactory
from soccer.tests.scheduling_helpers import (
    MIN25,
    at,
    eligible_referee,
    open_field,
    pending_match,
    scheduled_match,
    slot_25,
)
from soccer.views.autoplace import _field_window_summary
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db


@contextlib.contextmanager
def _undone():
    """Run a variant of the scenario, then roll its writes back so the next variant starts clean."""
    with transaction.atomic():
        yield
        transaction.set_rollback(True)


def _starts(matches):
    return [Match.objects.get(pk=m.pk).scheduled_start for m in matches]


def _disable_autoplace(stage):
    template = stage.league.tournament.schedule_template
    template.autoplace_enabled = False
    template.save()


def _set_bad_timezone(stage):
    with unlogged_writes("test data: a timezone save() would refuse"):
        Tournament.objects.filter(pk=stage.league.tournament_id).update(timezone="Not/A/Real_Zone")


def _drop_template(stage):
    ScheduleTemplate.objects.filter(tournament=stage.league.tournament).delete()


@pytest.mark.sweep
def test_the_auto_place_button_refuses_a_tournament_it_cannot_schedule(
    host_client, tournament, league, stage, field
):
    """One world, three breakages each rolled back, then the working tournament: it builds the
    tournament and posts the confirm view four times."""
    teams = [TeamFactory(league=league) for _ in range(2)]
    for team in teams:
        # entered_at is auto_now_add: freeze a moment later to satisfy frozen >= entered.
        later = timezone.now() + datetime.timedelta(seconds=5)
        StageEntryFactory(stage=stage, team=team, frozen_at=later)
    match = pending_match(stage, home_team=teams[0], away_team=teams[1])
    url = reverse(
        "tournament:stage_autoplace_confirm",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )
    for breakage, shown in [
        (_disable_autoplace, "Enable automatic scheduling on the tournament"),
        (_set_bad_timezone, "Tournament timezone &#x27;Not/A/Real_Zone&#x27; is not recognised."),
        (_drop_template, "Tournament has no schedule template."),
    ]:
        with _undone():
            breakage(stage)
            html = host_client.post(url).content.decode()
            match.refresh_from_db()
            assert "Nothing was scheduled" in html and shown in html, shown
            assert match.scheduled_start is None, shown
    host_client.post(url)
    match.refresh_from_db()
    assert match.scheduled_start is not None


@pytest.mark.sweep
def test_placement_scenario_dry_run_rerun_report_audit_and_metric(tournament, league, stage):
    """One world: a dry run that writes nothing, the real run, a no-op fill rerun, the report
    details, the actor in the audit entry, the duration metric and a pairing-pending row keeping
    its slot once its teams are known."""
    fields = [open_field(tournament), open_field(tournament)]
    for _ in range(2):
        eligible_referee(league)
    teams = [TeamFactory(league=league) for _ in range(3)]
    matches = [
        pending_match(stage, home_team=teams[h], away_team=teams[a])
        for h, a in [(0, 1), (0, 2), (1, 2)]
    ]
    placeholder = pending_match(
        stage, home_team=teams[0], away_team=None, away_placeholder="Winner QF1"
    )
    audit_count = LogEntry.objects.count()
    metric = "rcj_autoplace_duration_seconds_count"
    metric_before = REGISTRY.get_sample_value(metric)

    dry = scheduling.predict_autoplace(stage)

    assert dry.placed_count == len(dry.placed) == 4
    assert dry.unplaced == []
    assert not Match.objects.filter(stage=stage, scheduled_start__isnull=False).exists()
    assert not MatchReferee.objects.filter(match__stage=stage).exists()
    assert LogEntry.objects.count() == audit_count
    assert REGISTRY.get_sample_value(metric) == metric_before, "a preview is not measured"

    actor = UserFactory()
    report = scheduling.autoplace_stage(stage, actor=actor)

    assert REGISTRY.get_sample_value(metric) == metric_before + 1
    assert sorted(p.match.code for p in report.placed) == sorted(p.match.code for p in dry.placed)
    assert report.placed_count == len(report.placed) == 4
    assert report.unplaced == []
    assert min(p.start for p in report.placed) == at(tournament, 9)
    assert all(p.field in fields and len(p.assignments) == 1 for p in report.placed)
    for m in [*matches, placeholder]:
        m.refresh_from_db()
        assert m.scheduled_start is not None and m.field in fields
        assert MatchReferee.objects.filter(match=m).count() == 1
    entry = LogEntry.objects.filter(
        content_type__app_label="soccer",
        content_type__model="match",
        object_id=matches[0].pk,
        action=LogEntry.Action.UPDATE,
    ).latest("timestamp")
    assert entry.actor_id == actor.id
    assert placeholder.is_pairing_pending and placeholder.status_label == "Pairing pending"
    for mr in MatchReferee.objects.filter(match__stage=stage):
        mr.full_clean()
    before = _starts(matches)
    slot = (placeholder.scheduled_start, placeholder.field_id)

    placeholder.away_team = teams[2]
    placeholder.away_placeholder = ""
    placeholder.save()

    assert scheduling.autoplace_stage(stage, mode="fill").placed_count == 0
    assert _starts(matches) == before
    placeholder.refresh_from_db()
    assert (placeholder.scheduled_start, placeholder.field_id) == slot
    assert not placeholder.is_pairing_pending


@pytest.mark.sweep
def test_report_details_and_back_to_back_slots_skip_a_team_busy_elsewhere(
    tournament, league, stage, field, ref
):
    """The slot includes any buffer, so nothing is left between two slots; a team busy in
    another stage at 09:00 is swept to 09:25."""
    slot_25(tournament)
    team = TeamFactory(league=league)
    scheduled_match(
        StageFactory(league=league), home_team=team, field=FieldFactory(tournament=tournament)
    )
    busy, free = pending_match(stage, home_team=team), pending_match(stage)

    report = scheduling.autoplace_stage(stage)

    assert report.placed_count == 2
    assert _starts([free, busy]) == [at(tournament, 9), at(tournament, 9, 25)]
    placed = {p.match: p for p in report.placed}
    assert placed[free].start == at(tournament, 9) and placed[free].field == field
    assert placed[free].assignments == [(ref, MatchReferee.Role.MAIN)]
    busy.refresh_from_db()
    assert busy.field == field


@pytest.mark.sweep
def test_reset_replaces_scheduled_matches_and_keeps_terminal_ones(tournament, stage, field, ref):
    match = scheduled_match(stage, field=field)
    MatchRefereeFactory(match=match, referee=ref)
    elsewhere = FieldFactory(tournament=tournament)  # no window: never chosen by the placer
    terminal = {}
    for status in ["completed", "cancelled", "withdrawn_forfeit"]:
        result = {}
        if status != "cancelled":
            result = {
                "reported_by": UserFactory(),
                "reported_at": timezone.now(),
                "home_goals": 0,
                "away_goals": 0,
            }
            if status != "completed":
                result.update(home_points=tournament.points_win, away_points=0)
        terminal[status] = scheduled_match(stage, field=elsewhere, status=status, **result)

    assert scheduling.autoplace_stage(stage, mode="reset").placed_count == 1

    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 9)
    assert match.field == field
    assert MatchReferee.objects.filter(match=match).count() == 1
    for status, kept in terminal.items():
        kept.refresh_from_db()
        assert (kept.scheduled_start, kept.field_id, kept.status) == (
            at(tournament, 9),
            elsewhere.id,
            status,
        ), status


def test_pending_swiss_rows_keep_preassigned_referees_and_reserve_their_time(tournament, league):
    slot_25(tournament)
    for _ in range(2):
        open_field(tournament)
    ref = eligible_referee(league)
    stage = StageFactory(league=league, stage_type="swiss")
    round_ = StageRound.objects.create(stage=stage, index=2)
    matches = [
        pending_match(stage, sequence=i, stage_round=round_, home_team=None, away_team=None)
        for i in (1, 2)
    ]
    kept = assign_referee(matches[0], ref, role=MatchReferee.Role.ASSISTANT)
    audit = LogEntry.objects.filter(content_type=ContentType.objects.get_for_model(MatchReferee))
    before = audit.count()

    report = scheduling.autoplace_stage(stage)

    assert report.unplaced == []
    first, second = report.placed
    assert first.assignments == [(ref, MatchReferee.Role.ASSISTANT)]
    assert second.assignments == [(ref, MatchReferee.Role.MAIN)]
    assert first.start == at(tournament, 9)
    assert second.start == first.start + MIN25  # the other field cannot reuse this referee
    assert report.referee_loads == [(str(ref), 2)]
    kept.refresh_from_db()
    assert kept.role == MatchReferee.Role.ASSISTANT and kept.pinned
    assert MatchReferee.objects.filter(match=matches[0]).count() == 1
    assert audit.count() == before + 1  # only the new second-row assignment is created
    assert MatchReferee.objects.get(match=matches[1]).role == MatchReferee.Role.MAIN


@pytest.mark.sweep
def test_automatic_placement_respects_preassigned_referee_constraints(tournament, league):
    """One world, each constraint rolled back afterwards."""
    slot_25(tournament)
    field = open_field(tournament)
    ref = eligible_referee(league)
    eligible_referee(league)  # a free replacement must not hide an invalid retained assignment
    stage = StageFactory(league=league, stage_type="swiss")
    round_ = StageRound.objects.create(stage=stage, index=2)
    match = pending_match(stage, stage_round=round_, home_team=None, away_team=None)
    kept = assign_referee(match, ref)

    def assert_unplaced():
        for run in (scheduling.predict_autoplace, scheduling.autoplace_stage):
            report = run(stage)
            assert report.placed == []
            assert [u.reason for u in report.unplaced] == [UnplacedReason.NO_VALID_SLOT]

    def assert_waits_for_the_referee():
        for run in (scheduling.predict_autoplace, scheduling.autoplace_stage):
            report = run(stage)
            assert report.unplaced == []
            assert report.placed[0].start == at(tournament, 9, 25)
            assert report.placed[0].assignments == [(ref, MatchReferee.Role.MAIN)]

    for constraint in ("availability", "occupied", "unusable"):
        with _undone():
            if constraint == "availability":
                window = ref.person.availability.get()
                window.starts_at = at(tournament, 9, 25)
                window.save()
            elif constraint == "occupied":
                open_field(tournament)  # another field is free; only the retained referee waits
                other = scheduled_match(StageFactory(league=league), field=field)
                assign_referee(other, ref)
            if constraint == "unusable":
                ref.active = False  # an inactive referee, then one with no league eligibility
                ref.save()
                assert_unplaced()
                ref.active = True
                ref.save()
                ref.league_eligibilities.all().delete()
                assert_unplaced()
            else:
                assert_waits_for_the_referee()
            kept.refresh_from_db()
            assert kept.pinned and kept.role == MatchReferee.Role.MAIN
            assert match.match_referees.count() == 1
        ref.refresh_from_db()


@pytest.mark.sweep
def test_automatic_placement_only_audits_new_referees_and_preserves_the_existing_lead(
    tournament, league, stage, field
):
    kept_ref = eligible_referee(league, experience_level=1)
    new_ref = eligible_referee(league, experience_level=5)
    match = pending_match(stage, home_team=None, away_team=None)
    kept = assign_referee(match, kept_ref)
    audit = LogEntry.objects.filter(content_type=ContentType.objects.get_for_model(MatchReferee))
    before = audit.count()

    [placement] = scheduling.autoplace_stage(stage, n_referees_per_match=2).placed

    assert placement.assignments == [
        (kept_ref, MatchReferee.Role.MAIN),
        (new_ref, MatchReferee.Role.ASSISTANT),
    ]
    kept.refresh_from_db()
    assert kept.pinned and kept.role == MatchReferee.Role.MAIN
    added = match.match_referees.exclude(pk=kept.pk).get()
    assert added.referee == new_ref and added.role == MatchReferee.Role.ASSISTANT
    assert not added.pinned
    assert audit.count() == before + 1


@pytest.mark.sweep
def test_the_less_loaded_free_referee_is_chosen_and_a_double_booked_one_is_skipped(
    tournament, league, stage, field
):
    busy, free = (
        eligible_referee(league, person__last_name="A"),
        eligible_referee(league, person__last_name="B"),
    )
    other_stage = StageFactory(league=league)
    MatchRefereeFactory(match=scheduled_match(other_stage, field=field), referee=busy)
    # Equal load, so only the 09:00 double-booking can push "A" aside.
    later = scheduled_match(other_stage, start=at(tournament, 13), field=field)
    MatchRefereeFactory(match=later, referee=free)
    second_field = open_field(tournament)
    match, second = pending_match(stage), pending_match(stage)

    assert scheduling.autoplace_stage(stage).placed_count == 2

    match.refresh_from_db()
    assert (match.scheduled_start, match.field) == (at(tournament, 9), second_field)
    assert MatchReferee.objects.get(match=match).referee == free
    # "B" now carries two matches and "A" one, and both are free later: the lighter one is chosen.
    assert MatchReferee.objects.get(match=second).referee == busy


@pytest.mark.sweep
def test_field_eligibility_by_league_and_window(tournament, league, stage, ref):
    """No slot on a field whose window is too short or that belongs to another league; a field
    listing several leagues accepts each. The window summary counts own and shared fields."""
    open_field(tournament, end=datetime.time(9, 10))  # shorter than a match
    other = open_field(tournament)
    other_league = LeagueFactory(tournament=tournament)
    other.leagues.set([other_league])
    match = pending_match(stage)

    report = scheduling.autoplace_stage(stage)

    assert report.placed_count == 0
    [unplaced] = report.unplaced
    assert unplaced.reason == UnplacedReason.NO_VALID_SLOT
    assert unplaced.detail == {}

    other.leagues.set([other_league, league])
    assert scheduling.autoplace_stage(stage).placed_count == 1
    match.refresh_from_db()
    assert match.field == other
    count, hours = _field_window_summary(stage)
    assert count == 2 and hours == pytest.approx(3 + 10 / 60, abs=0.1), (count, hours)


@pytest.mark.sweep
def test_rerun_after_adding_a_referee_leaves_understaffed_matches_alone(
    tournament, league, stage, field
):
    eligible_referee(league, starts_at=at(tournament, 9), ends_at=at(tournament, 9, 25))
    first, second = pending_match(stage), pending_match(stage)

    report = scheduling.autoplace_stage(stage)
    assert [p.match for p in report.understaffed] == [second]  # placed, without a referee
    [understaffed] = report.understaffed
    assert (len(understaffed.assignments), understaffed.required) == (0, 1)
    first.refresh_from_db()
    second.refresh_from_db()
    slots = [(m.scheduled_start, m.field_id) for m in (first, second)]
    assert all(slot[0] is not None for slot in slots)
    assert not second.match_referees.exists()

    eligible_referee(league, starts_at=at(tournament, 9))
    assert scheduling.autoplace_stage(stage, mode="fill").placed_count == 0  # nothing untimed
    first.refresh_from_db()
    second.refresh_from_db()
    assert [(m.scheduled_start, m.field_id) for m in (first, second)] == slots
    # A reset re-places everything, now fully staffed.
    assert scheduling.autoplace_stage(stage, mode="reset").understaffed == []
    assert second.match_referees.count() == 1


@pytest.mark.sweep
@pytest.mark.django_db(transaction=True)
def test_failure_mid_run_rolls_back_every_write(stage, field, ref, monkeypatch):
    matches = [pending_match(stage), pending_match(stage)]
    real_place = scheduling._place_match
    calls = []

    def flaky_place(placement):
        calls.append(placement)
        if len(calls) == 2:
            raise RuntimeError("simulated failure")
        real_place(placement)

    monkeypatch.setattr(scheduling, "_place_match", flaky_place)
    with pytest.raises(RuntimeError, match="simulated failure"):
        scheduling.autoplace_stage(stage)
    assert _starts(matches) == [None, None]
    assert not MatchReferee.objects.exists()


@pytest.mark.sweep
def test_retained_referee_window_keeps_the_tournament_local_grid(tournament, league):
    tournament.timezone = "America/New_York"
    tournament.start_date = tournament.end_date = datetime.date(2027, 7, 15)
    tournament.save()
    slot_25(tournament)
    open_field(tournament, start=datetime.time(9), end=datetime.time(10))
    ref = eligible_referee(league, starts_at=at(tournament, 9, 10), ends_at=at(tournament, 10))
    stage = StageFactory(league=league, stage_type="swiss")
    round_ = StageRound.objects.create(stage=stage, index=2)
    match = pending_match(stage, stage_round=round_, home_team=None, away_team=None)
    assign_referee(match, ref)

    for run in (scheduling.predict_autoplace, scheduling.autoplace_stage):
        report = run(stage)
        assert report.unplaced == []
        assert report.placed[0].start == at(tournament, 9, 25)
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 9, 25)
