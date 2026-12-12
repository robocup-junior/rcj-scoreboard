"""End-to-end tests for ``autoplace_stage`` / ``predict_autoplace``."""

import datetime
import itertools
import zoneinfo

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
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
    TournamentFactory,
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


@pytest.mark.parametrize(
    "breakage, shown",
    [
        (None, None),
        (_disable_autoplace, "Enable automatic scheduling on the tournament"),
        (_set_bad_timezone, "Tournament timezone &#x27;Not/A/Real_Zone&#x27; is not recognised."),
        (_drop_template, "Tournament has no schedule template."),
    ],
)
def test_the_auto_place_button_refuses_a_tournament_it_cannot_schedule(
    host_client, tournament, league, stage, field, breakage, shown
):
    teams = [TeamFactory(league=league) for _ in range(2)]
    for team in teams:
        # entered_at is auto_now_add: freeze a moment later to satisfy frozen >= entered.
        later = timezone.now() + datetime.timedelta(seconds=5)
        StageEntryFactory(stage=stage, team=team, frozen_at=later)
    match = pending_match(stage, home_team=teams[0], away_team=teams[1])
    if breakage:
        breakage(stage)
    url = reverse(
        "tournament:stage_autoplace_confirm",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )
    html = host_client.post(url).content.decode()
    match.refresh_from_db()
    if shown is None:
        assert match.scheduled_start is not None
    else:
        assert "Nothing was scheduled" in html and shown in html
        assert match.scheduled_start is None


def test_places_every_match_across_fields_and_rerun_is_a_no_op(tournament, league, stage):
    fields = [open_field(tournament), open_field(tournament)]
    for _ in range(2):
        eligible_referee(league)
    teams = [TeamFactory(league=league) for _ in range(3)]
    matches = [
        pending_match(stage, home_team=teams[h], away_team=teams[a])
        for h, a in [(0, 1), (0, 2), (1, 2)]
    ]

    report = scheduling.autoplace_stage(stage)

    assert report.placed_count == len(report.placed) == 3
    assert report.unplaced == []
    for m in matches:
        m.refresh_from_db()
        assert m.scheduled_start is not None
        assert m.field in fields
        assert MatchReferee.objects.filter(match=m).count() == 1
    before = _starts(matches)
    assert scheduling.autoplace_stage(stage, mode="fill").placed_count == 0
    assert _starts(matches) == before


def test_report_carries_placement_details(tournament, stage, field, ref):
    match = pending_match(stage)
    report = scheduling.autoplace_stage(stage)
    [placement] = report.placed
    assert placement.match == match
    assert placement.start == at(tournament, 9)
    assert placement.field == field
    assert placement.assignments == [(ref, MatchReferee.Role.MAIN)]


def test_dry_run_matches_real_run_and_writes_nothing(stage, field, ref):
    teams = [TeamFactory(league=stage.league) for _ in range(3)]
    for h, a in [(0, 1), (0, 2), (1, 2)]:
        pending_match(stage, home_team=teams[h], away_team=teams[a])
    audit_count = LogEntry.objects.count()

    dry = scheduling.predict_autoplace(stage)

    assert dry.placed_count == len(dry.placed) == 3
    assert dry.unplaced == []
    # The in-memory state must advance between placements, even without writes.
    starts = sorted(p.start for p in dry.placed)
    assert all(b - a >= MIN25 for a, b in itertools.pairwise(starts))
    assert not Match.objects.filter(stage=stage, scheduled_start__isnull=False).exists()
    assert not MatchReferee.objects.filter(match__stage=stage).exists()
    assert LogEntry.objects.count() == audit_count

    real = scheduling.autoplace_stage(stage)
    assert sorted(p.match.code for p in real.placed) == sorted(p.match.code for p in dry.placed)
    assert len(real.unplaced) == len(dry.unplaced)


def test_pairing_pending_match_is_placed_and_keeps_its_slot_when_teams_are_resolved(
    league, stage, field, ref
):
    resolved = pending_match(stage)
    placeholder = pending_match(
        stage, home_team=TeamFactory(league=league), away_team=None, away_placeholder="Winner QF1"
    )

    report = scheduling.autoplace_stage(stage)

    assert sorted(p.match.pk for p in report.placed) == sorted([resolved.pk, placeholder.pk])
    assert report.unplaced == []
    placeholder.refresh_from_db()
    assert placeholder.is_pairing_pending
    assert placeholder.status_label == "Pairing pending"
    # Referees can already be assigned to a row whose opponent is not known yet.
    assert MatchReferee.objects.filter(match=placeholder).count() == 1
    slot = (placeholder.scheduled_start, placeholder.field_id)

    placeholder.away_team = TeamFactory(league=league)
    placeholder.away_placeholder = ""
    placeholder.save()

    assert scheduling.autoplace_stage(stage, mode="fill").placed_count == 0
    placeholder.refresh_from_db()
    assert (placeholder.scheduled_start, placeholder.field_id) == slot
    assert not placeholder.is_pairing_pending


@pytest.mark.parametrize("run", [scheduling.predict_autoplace, scheduling.autoplace_stage])
def test_pending_swiss_rows_keep_preassigned_referees_and_reserve_their_time(
    tournament, league, run
):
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

    report = run(stage)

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
    if run is scheduling.predict_autoplace:
        assert audit.count() == before
        assert not MatchReferee.objects.filter(match=matches[1]).exists()
        assert _starts(matches) == [None, None]
    else:
        assert audit.count() == before + 1  # only the new second-row assignment is created
        assert MatchReferee.objects.get(match=matches[1]).role == MatchReferee.Role.MAIN


@pytest.mark.parametrize("constraint", ["availability", "occupied", "inactive", "ineligible"])
def test_automatic_placement_respects_preassigned_referee_constraints(
    tournament, league, constraint
):
    slot_25(tournament)
    field = open_field(tournament)
    ref = eligible_referee(league)
    eligible_referee(league)  # a free replacement must not hide an invalid retained assignment
    stage = StageFactory(league=league, stage_type="swiss")
    round_ = StageRound.objects.create(stage=stage, index=2)
    match = pending_match(stage, stage_round=round_, home_team=None, away_team=None)
    kept = assign_referee(match, ref)
    if constraint == "availability":
        window = ref.person.availability.get()
        window.starts_at = at(tournament, 9, 25)
        window.save()
    elif constraint == "occupied":
        open_field(tournament)  # another field is free; only the retained referee must wait
        other = scheduled_match(StageFactory(league=league), field=field)
        assign_referee(other, ref)
    elif constraint == "inactive":
        ref.active = False
        ref.save()
    else:
        ref.league_eligibilities.all().delete()

    for run in (scheduling.predict_autoplace, scheduling.autoplace_stage):
        report = run(stage)
        if constraint in ("inactive", "ineligible"):
            assert report.placed == []
            assert [u.reason for u in report.unplaced] == [UnplacedReason.NO_VALID_SLOT]
        else:
            assert report.unplaced == []
            assert report.placed[0].start == at(tournament, 9, 25)
            assert report.placed[0].assignments == [(ref, MatchReferee.Role.MAIN)]
    kept.refresh_from_db()
    assert kept.pinned and kept.role == MatchReferee.Role.MAIN
    assert match.match_referees.count() == 1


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


def _short_window(tournament, league):
    open_field(tournament, end=datetime.time(9, 10))


def _other_league_field(tournament, league):
    open_field(tournament).leagues.set([LeagueFactory(tournament=tournament)])


@pytest.mark.parametrize("field_setup", [_short_window, _other_league_field])
def test_no_valid_slot(tournament, league, stage, ref, field_setup):
    field_setup(tournament, league)
    pending_match(stage)
    report = scheduling.autoplace_stage(stage)
    assert report.placed_count == 0
    [unplaced] = report.unplaced
    assert unplaced.reason == UnplacedReason.NO_VALID_SLOT
    assert unplaced.detail == {}


def test_field_listing_several_leagues_accepts_each(tournament, league, stage, field, ref):
    field.leagues.set([LeagueFactory(tournament=tournament), league])
    match = pending_match(stage)
    assert scheduling.autoplace_stage(stage).placed_count == 1
    match.refresh_from_db()
    assert match.field == field


def test_window_summary_counts_own_and_shared_fields(tournament, league, stage):
    open_field(tournament)  # shared: 3 h
    open_field(tournament, end=datetime.time(10)).leagues.set([league])
    open_field(tournament).leagues.set([LeagueFactory(tournament=tournament)])
    assert _field_window_summary(stage) == (2, 4.0)


def test_insufficient_referees(tournament, stage, field):
    match = pending_match(stage)

    report = scheduling.autoplace_stage(stage)

    # The show must go on: placed without referees, and reported as understaffed.
    assert report.unplaced == []
    [placement] = report.understaffed
    assert placement.understaffed and (len(placement.assignments), placement.required) == (0, 1)
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 9)
    assert match.field == field
    assert not match.match_referees.exists()


def test_sweeps_past_team_busy_in_another_stage(tournament, league, stage, field, ref):
    slot_25(tournament)
    team = TeamFactory(league=league)
    scheduled_match(
        StageFactory(league=league), home_team=team, field=FieldFactory(tournament=tournament)
    )
    match = pending_match(stage, home_team=team)

    assert scheduling.autoplace_stage(stage).placed_count == 1
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 9, 25)
    assert match.field == field


def test_matches_run_back_to_back_on_a_field(tournament, stage, field, ref):
    slot_25(tournament)
    """The slot includes any buffer, so nothing is left between two slots."""
    matches = [pending_match(stage), pending_match(stage)]

    assert scheduling.autoplace_stage(stage).placed_count == 2
    assert _starts(matches) == [at(tournament, 9), at(tournament, 9, 25)]


def test_reset_clears_and_replaces_scheduled_matches(tournament, stage, field, ref):
    match = scheduled_match(stage, field=field)
    MatchRefereeFactory(match=match, referee=ref)

    assert scheduling.autoplace_stage(stage, mode="reset").placed_count == 1
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 9)
    assert match.field == field
    assert MatchReferee.objects.filter(match=match).count() == 1


@pytest.mark.parametrize("status", ["completed", "cancelled", "withdrawn_forfeit"])
def test_reset_preserves_terminal_matches(tournament, stage, field, status):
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
    match = scheduled_match(stage, field=field, status=status, **result)

    scheduling.autoplace_stage(stage, mode="reset")

    match.refresh_from_db()
    assert (match.scheduled_start, match.field_id, match.status) == (
        at(tournament, 9),
        field.id,
        status,
    )


@pytest.mark.parametrize("with_actor", [True])
def test_audit_entries_carry_the_actor(stage, field, ref, with_actor):
    actor = UserFactory() if with_actor else None
    match = pending_match(stage)
    scheduling.autoplace_stage(stage, actor=actor)
    entry = LogEntry.objects.filter(
        content_type__app_label="soccer",
        content_type__model="match",
        object_id=match.pk,
        action=LogEntry.Action.UPDATE,
    ).latest("timestamp")
    assert entry.actor_id == (actor.id if actor else None)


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


def test_two_referees_are_main_then_assistant(league, stage, field):
    eligible_referee(league)
    eligible_referee(league)
    match = pending_match(stage)
    scheduling.autoplace_stage(stage, n_referees_per_match=2)
    roles = MatchReferee.objects.filter(match=match).order_by("assigned_at", "pk")
    assert list(roles.values_list("role", flat=True)) == ["main", "assistant"]


def test_prefers_the_less_loaded_referee(tournament, league, stage, field):
    busy, idle = (
        eligible_referee(league, person__last_name="A"),
        eligible_referee(league, person__last_name="B"),
    )
    prior = scheduled_match(
        StageFactory(league=league), start=at(tournament, 13), field=open_field(tournament)
    )
    MatchRefereeFactory(match=prior, referee=busy)
    match = pending_match(stage)

    scheduling.autoplace_stage(stage)
    assert MatchReferee.objects.get(match=match).referee == idle


def test_referee_busy_in_another_stage_is_skipped(tournament, league, stage, field):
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
    match = pending_match(stage)

    assert scheduling.autoplace_stage(stage).placed_count == 1
    match.refresh_from_db()
    assert (match.scheduled_start, match.field) == (at(tournament, 9), second_field)
    assert MatchReferee.objects.get(match=match).referee == free


def test_every_created_assignment_passes_full_clean(tournament, league, stage):
    for _ in range(2):
        open_field(tournament)
    for _ in range(3):
        eligible_referee(league)
    teams = [TeamFactory(league=league) for _ in range(4)]
    for h, a in [(0, 1), (0, 2), (1, 2), (2, 3)]:
        pending_match(stage, home_team=teams[h], away_team=teams[a])

    assert scheduling.autoplace_stage(stage, n_referees_per_match=2).placed_count > 0
    created = MatchReferee.objects.filter(match__stage=stage)
    assert created.exists()
    for mr in created:
        mr.full_clean()


def test_rerun_after_adding_a_referee_leaves_understaffed_matches_alone(
    tournament, league, stage, field
):
    eligible_referee(league, starts_at=at(tournament, 9), ends_at=at(tournament, 9, 25))
    first, second = pending_match(stage), pending_match(stage)

    report = scheduling.autoplace_stage(stage)
    assert [p.match for p in report.understaffed] == [second]  # placed, without a referee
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


def test_local_field_time_survives_non_utc_timezone():
    tournament = TournamentFactory(
        timezone="Europe/Bratislava",
        start_date=datetime.date(2026, 5, 1),
        end_date=datetime.date(2026, 5, 3),
    )
    league = LeagueFactory(tournament=tournament)
    stage = StageFactory(league=league)
    open_field(tournament)
    eligible_referee(league)
    match = pending_match(stage)

    assert scheduling.autoplace_stage(stage).placed_count == 1
    match.refresh_from_db()
    tz = zoneinfo.ZoneInfo("Europe/Bratislava")
    assert match.scheduled_start.astimezone(tz) == datetime.datetime(2026, 5, 1, 9, tzinfo=tz)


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


def test_duration_histogram_measures_placement_but_skips_previews(stage, field, ref):
    pending_match(stage)
    metric = "rcj_autoplace_duration_seconds_count"
    before = REGISTRY.get_sample_value(metric)
    scheduling.predict_autoplace(stage)
    scheduling.autoplace_stage(stage)
    assert REGISTRY.get_sample_value(metric) == before + 1
