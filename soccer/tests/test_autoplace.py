"""End-to-end tests for ``autoplace_stage`` / ``predict_autoplace``."""

import datetime
import itertools
import zoneinfo

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse
from django.utils import timezone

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
from soccer import scheduling
from soccer.assignments import assign_referee
from soccer.fixtures.single_elim import plan_single_elim
from soccer.models import Match, MatchReferee, ScheduleTemplate, SoccerStageConfig
from soccer.schedule_changes import ScheduleChangeError, resolve_match
from soccer.scheduling import UnplacedReason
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


@pytest.fixture(autouse=True)
def no_rest(tournament):
    """The placement tests below predate the rest rule; rest has its own tests."""
    template = tournament.schedule_template
    template.rest_threshold_minutes = 0
    template.save()


def with_rest(tournament, slots=1):
    template = tournament.schedule_template
    template.rest_threshold_minutes = slots * 25
    template.save()


@pytest.fixture
def field(tournament):
    return open_field(tournament)


@pytest.fixture
def ref(league):
    return eligible_referee(league)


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
        window = ref.availability.get()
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


@pytest.mark.parametrize("with_ineligible_ref", [False, True])
def test_insufficient_referees(tournament, stage, field, with_ineligible_ref):
    if with_ineligible_ref:
        eligible_referee(stage.league).league_eligibilities.all().delete()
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


@pytest.mark.parametrize("status", ["completed", "forfeited", "cancelled", "withdrawn_forfeit"])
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


def _rounds(stage, n):
    """StageRound rows 1..n for a Swiss stage (other stage types get ``None``)."""
    if stage.stage_type != "swiss":
        return [None] * n
    return [
        StageRound.objects.create(stage=stage, index=i, paired_at=timezone.now())
        for i in range(1, n + 1)
    ]


@pytest.mark.parametrize(
    "stage_type, expected",
    [
        # Paired from the earlier round / fed by the earlier match: after it ends (10:55), on the
        # 25-minute grid (#385).
        ("swiss", (11, 5)),
        ("single_elim", (11, 5)),
        # No dependency between round-robin matches: the earliest free slot, as before.
        ("round_robin", (9, 0)),
    ],
)
def test_dependent_match_starts_after_the_teams_earlier_match(
    tournament, league, field, ref, stage_type, expected
):
    slot_25(tournament)
    stage = StageFactory(league=league, stage_type=stage_type)
    team, other = TeamFactory(league=league), TeamFactory(league=league)
    rounds = _rounds(stage, 2)
    # The host put the earlier match at 10:30 by hand on another table; ``field`` is free.
    scheduled_match(
        stage,
        sequence=1,
        start=at(tournament, 10, 30),
        home_team=team,
        field=FieldFactory(tournament=tournament),
        stage_round=rounds[0],
    )
    later = pending_match(stage, sequence=2, home_team=team, away_team=other, stage_round=rounds[1])

    for run in (scheduling.predict_autoplace, scheduling.autoplace_stage):
        report = run(stage)
        assert report.placed[0].start == at(tournament, *expected)
    later.refresh_from_db()
    assert later.scheduled_start == at(tournament, *expected)


def test_dependency_floor_ignores_later_and_cancelled_matches(tournament, league, field, ref):
    stage = StageFactory(league=league, stage_type="swiss")
    team = TeamFactory(league=league)
    first, second, third = _rounds(stage, 3)
    other_field = FieldFactory(tournament=tournament)
    scheduled_match(
        stage,
        sequence=5,
        start=at(tournament, 11),
        home_team=team,
        field=other_field,
        stage_round=third,
    )
    scheduled_match(
        stage,
        sequence=1,
        start=at(tournament, 10, 30),
        home_team=team,
        field=other_field,
        stage_round=first,
        status=Match.Status.CANCELLED,
    )
    match = pending_match(stage, sequence=2, home_team=team, stage_round=second)

    assert scheduling.autoplace_stage(stage).placed_count == 1
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 9)


def test_swiss_round_starts_after_the_whole_previous_round(tournament, league, field, ref):
    slot_25(tournament)
    stage = StageFactory(league=league, stage_type="swiss")
    a, b, c, d = (TeamFactory(league=league) for _ in range(4))
    first, second = _rounds(stage, 2)
    elsewhere = FieldFactory(tournament=tournament)
    scheduled_match(
        stage,
        sequence=1,
        start=at(tournament, 10, 30),
        home_team=a,
        away_team=b,
        field=elsewhere,
        stage_round=first,
    )
    # The round's last match ends at 11:25 (grid: 11:30); round 2 is paired from its result too.
    scheduled_match(
        stage,
        sequence=2,
        start=at(tournament, 11),
        home_team=c,
        away_team=d,
        field=FieldFactory(tournament=tournament),
        stage_round=first,
    )
    match = pending_match(stage, sequence=3, home_team=a, away_team=b, stage_round=second)

    assert scheduling.autoplace_stage(stage).placed_count == 1
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 11, 30)


def test_stage_seeded_from_another_starts_after_the_source_stage(tournament, league, field, ref):
    slot_25(tournament)
    source = StageFactory(league=league, stage_type="round_robin", order=1)
    final = StageFactory(league=league, stage_type="single_elim", order=2)
    SoccerStageConfig.objects.create(stage=final, se_bracket_size=2, seed_source_stage=source)
    # The source stage's last match decides who plays the final: it ends at 11:25.
    scheduled_match(source, start=at(tournament, 11), field=FieldFactory(tournament=tournament))
    match = pending_match(final, sequence=1)

    assert scheduling.autoplace_stage(final).placed_count == 1
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 11, 30)


def _waits(report):
    return {u.match.pk: u for u in report.unplaced if u.reason == UnplacedReason.WAITS_FOR_SCHEDULE}


def test_swiss_round_waits_while_an_earlier_round_is_unscheduled(tournament, league, field, ref):
    stage = StageFactory(league=league, stage_type="swiss")
    a, b = TeamFactory(league=league), TeamFactory(league=league)
    first, second = _rounds(stage, 2)
    # Round 1 has a match too long for any window, so it cannot get a time this run.
    pending_match(
        stage,
        sequence=1,
        home_team=a,
        away_team=None,
        stage_round=first,
        duration=datetime.timedelta(hours=5),
    )
    later = pending_match(
        stage, sequence=2, home_team=b, away_team=TeamFactory(league=league), stage_round=second
    )

    for run in (scheduling.predict_autoplace, scheduling.autoplace_stage):
        report = run(stage)
        assert report.placed_count == 0
        assert _waits(report)[later.pk].detail["message"] == "waits for round 1 to be scheduled"
    later.refresh_from_db()
    assert later.scheduled_start is None


def test_knockout_match_waits_for_its_unscheduled_feeder(tournament, league, field, ref):
    stage = StageFactory(league=league, stage_type="single_elim")
    team, other = TeamFactory(league=league), TeamFactory(league=league)
    feeder = pending_match(
        stage, sequence=1, home_team=team, away_team=None, duration=datetime.timedelta(hours=5)
    )
    final = pending_match(stage, sequence=2, home_team=team, away_team=other)

    report = scheduling.autoplace_stage(stage)

    assert report.placed_count == 0
    assert (
        _waits(report)[final.pk].detail["message"]
        == f"waits for match {feeder.code} to be scheduled"
    )


def test_seeded_stage_waits_for_an_unscheduled_source_stage(tournament, league, field, ref):
    source = StageFactory(league=league, stage_type="round_robin", order=1)
    final = StageFactory(league=league, stage_type="single_elim", order=2)
    SoccerStageConfig.objects.create(stage=final, se_bracket_size=2, seed_source_stage=source)
    pending_match(source, sequence=1)
    match = pending_match(final, sequence=1)

    report = scheduling.autoplace_stage(final)

    assert report.placed_count == 0
    assert (
        _waits(report)[match.pk].detail["message"]
        == f"waits for stage {source.name!r} to be scheduled"
    )


def test_round_robin_is_not_ordered_even_when_seeded(tournament, league, field, ref):
    source = StageFactory(league=league, stage_type="round_robin", order=1)
    robin = StageFactory(league=league, stage_type="round_robin", order=2)
    SoccerStageConfig.objects.create(stage=robin, rr_legs=1, seed_source_stage=source)
    scheduled_match(source, start=at(tournament, 11), field=FieldFactory(tournament=tournament))
    match = pending_match(robin, sequence=1)

    assert scheduling.autoplace_stage(robin).placed_count == 1
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 9)


def test_played_source_match_without_a_time_does_not_block_the_seeded_stage(
    tournament, league, field, ref
):
    source = StageFactory(league=league, stage_type="round_robin", order=1)
    final = StageFactory(league=league, stage_type="single_elim", order=2)
    SoccerStageConfig.objects.create(stage=final, se_bracket_size=2, seed_source_stage=source)
    pending_match(
        source,
        sequence=1,
        status=Match.Status.COMPLETED,
        home_goals=1,
        away_goals=0,
        reported_by=UserFactory(),
        reported_at=timezone.now(),
    )
    match = pending_match(final, sequence=1)

    assert scheduling.autoplace_stage(final).placed_count == 1
    match.refresh_from_db()
    assert match.scheduled_start is not None


def test_pending_final_is_placed_after_its_semi_finals(tournament, league, field, ref):
    slot_25(tournament)
    stage = StageFactory(league=league, stage_type="single_elim")
    sf1 = pending_match(stage, sequence=1, code=f"{league.abbrev}#1:SF1")
    sf2 = pending_match(stage, sequence=2, code=f"{league.abbrev}#1:SF2")
    final = pending_match(
        stage,
        sequence=3,
        home_team=None,
        away_team=None,
        home_placeholder=f"Winner of {sf1.code}",
        away_placeholder=f"Winner of {sf2.code}",
    )

    for run in (scheduling.predict_autoplace, scheduling.autoplace_stage):
        report = run(stage)
        assert report.placed_count == 3 and report.unplaced == []
    for match in (sf1, sf2, final):
        match.refresh_from_db()
    assert final.scheduled_start >= max(m.scheduled_start for m in (sf1, sf2)) + MIN25
    assert final.is_pairing_pending


@pytest.mark.parametrize("run", [scheduling.predict_autoplace, scheduling.autoplace_stage])
def test_automatic_feeders_finish_before_the_already_timed_final(tournament, league, run):
    slot_25(tournament)
    field = open_field(tournament)
    stage = StageFactory(league=league, stage_type="single_elim")
    SoccerStageConfig.objects.create(stage=stage, se_bracket_size=4, third_place_match=False)
    first, second, final = plan_single_elim(stage)
    final.scheduled_start, final.field = at(tournament, 9, 25), field
    final.save(update_fields=["scheduled_start", "field"])
    saved = (final.scheduled_start, final.field_id, final.version)
    before = LogEntry.objects.count()

    report = run(stage, n_referees_per_match=0)

    assert [p.match for p in report.placed] == [first]
    assert report.placed[0].start == at(tournament, 9)
    assert [(u.match, u.reason) for u in report.unplaced] == [
        (second, UnplacedReason.NO_VALID_SLOT)
    ]
    final.refresh_from_db()
    assert (final.scheduled_start, final.field_id, final.version) == saved
    second.refresh_from_db()
    assert second.scheduled_start is None and second.field_id is None
    if run is scheduling.predict_autoplace:
        first.refresh_from_db()
        assert first.scheduled_start is None and LogEntry.objects.count() == before


def _eight_team_bracket_with_timed_final(tournament, league, start):
    slot_25(tournament)
    template = tournament.schedule_template
    template.referees_per_match = 0
    template.save()
    field = open_field(tournament)
    stage = StageFactory(league=league, stage_type="single_elim")
    SoccerStageConfig.objects.create(stage=stage, se_bracket_size=8, third_place_match=False)
    matches = plan_single_elim(stage)
    final = matches[-1]
    final.scheduled_start, final.field = start, field
    final.save(update_fields=["scheduled_start", "field"])
    return stage, matches, field


@pytest.mark.parametrize("run", [scheduling.predict_autoplace, scheduling.autoplace_stage])
def test_quarterfinals_reserve_untimed_semifinals_before_saved_final(tournament, league, run):
    stage, matches, _field = _eight_team_bracket_with_timed_final(
        tournament, league, at(tournament, 9, 25)
    )
    final = matches[-1]
    saved = (final.scheduled_start, final.field_id, final.version)
    before = LogEntry.objects.count()

    report = run(stage)

    assert report.placed == []
    assert [u.reason for u in report.unplaced[:4]] == [UnplacedReason.NO_VALID_SLOT] * 4
    assert [u.reason for u in report.unplaced[4:]] == [UnplacedReason.WAITS_FOR_SCHEDULE] * 2
    assert all(Match.objects.get(pk=m.pk).scheduled_start is None for m in matches[:-1])
    final.refresh_from_db()
    assert (final.scheduled_start, final.field_id, final.version) == saved
    assert LogEntry.objects.count() == before


@pytest.mark.parametrize(
    "final_minute,earlier_slot_occupied,semifinal_minutes,can_fit",
    [(25, False, 25, False), (50, False, 25, True), (50, True, 25, False), (50, False, 50, False)],
)
def test_resolve_quarterfinal_leaves_time_for_untimed_semifinal(
    tournament, league, final_minute, earlier_slot_occupied, semifinal_minutes, can_fit
):
    _stage, matches, field = _eight_team_bracket_with_timed_final(
        tournament, league, at(tournament, 9, final_minute)
    )
    quarterfinal, final = matches[0], matches[-1]
    semifinal = next(
        m
        for m in matches
        if f"Winner of {quarterfinal.code}" in (m.home_placeholder, m.away_placeholder)
    )
    semifinal.duration = datetime.timedelta(minutes=semifinal_minutes)
    semifinal.save(update_fields=["duration"])
    if earlier_slot_occupied:
        scheduled_match(StageFactory(league=league), field=field)
    saved = (final.scheduled_start, final.field_id, final.version)

    if can_fit:
        resolve_match(quarterfinal, version=quarterfinal.version)
        quarterfinal.refresh_from_db()
        assert quarterfinal.scheduled_start == at(tournament, 9)
    else:
        with pytest.raises(ScheduleChangeError, match="no valid slot"):
            resolve_match(quarterfinal, version=quarterfinal.version)
        quarterfinal.refresh_from_db()
        assert quarterfinal.scheduled_start is None and quarterfinal.field_id is None
    final.refresh_from_db()
    assert (final.scheduled_start, final.field_id, final.version) == saved


@pytest.mark.parametrize(
    "relation", ["swiss", "source", "resolved_knockout", "round_robin", "round_robin_receiver"]
)
def test_saved_dependents_bound_only_result_ordered_relationships(tournament, league, relation):
    slot_25(tournament)
    field = open_field(tournament)
    if relation == "swiss":
        stage = StageFactory(league=league, stage_type="swiss")
        first, second = _rounds(stage, 2)
        match = pending_match(stage, sequence=1, stage_round=first, home_team=None, away_team=None)
        dependent = scheduled_match(
            stage,
            sequence=2,
            stage_round=second,
            home_team=None,
            away_team=None,
            start=at(tournament, 9, 25),
            field=field,
        )
    elif relation in ("source", "round_robin_receiver"):
        stage = StageFactory(league=league, stage_type="round_robin", order=1)
        target = StageFactory(
            league=league,
            stage_type="single_elim" if relation == "source" else "round_robin",
            order=2,
        )
        kind = {"se_bracket_size": 2} if relation == "source" else {"rr_legs": 1}
        SoccerStageConfig.objects.create(stage=target, seed_source_stage=stage, **kind)
        match = pending_match(stage)
        dependent = scheduled_match(target, start=at(tournament, 9, 25), field=field)
    else:
        stage = StageFactory(
            league=league,
            stage_type="single_elim" if relation == "resolved_knockout" else "round_robin",
        )
        match = pending_match(stage, sequence=1)
        dependent = scheduled_match(
            stage,
            sequence=2,
            home_team=match.home_team,
            start=at(tournament, 9, 25),
            field=field,
        )
    scheduled_match(StageFactory(league=league), field=field)  # blocks the only earlier slot
    saved = (dependent.scheduled_start, dependent.field_id, dependent.version)

    for run in (scheduling.predict_autoplace, scheduling.autoplace_stage):
        report = run(stage, n_referees_per_match=0)
        if relation.startswith("round_robin"):
            assert report.unplaced == []
            assert report.placed[0].start == at(tournament, 9, 50)
        else:
            assert report.placed == []
            assert [(u.match, u.reason) for u in report.unplaced] == [
                (match, UnplacedReason.NO_VALID_SLOT)
            ]
    dependent.refresh_from_db()
    assert (dependent.scheduled_start, dependent.field_id, dependent.version) == saved


@pytest.mark.parametrize("status", [Match.Status.CANCELLED, Match.Status.WITHDRAWN_FORFEIT])
def test_inactive_saved_dependents_do_not_bound_feeders(tournament, league, status):
    slot_25(tournament)
    field = open_field(tournament)
    stage = StageFactory(league=league, stage_type="single_elim")
    match = pending_match(stage, sequence=1)
    result = (
        {
            "home_goals": 0,
            "away_goals": 0,
            "home_points": 3,
            "away_points": 0,
            "reported_by": UserFactory(),
            "reported_at": timezone.now(),
        }
        if status == Match.Status.WITHDRAWN_FORFEIT
        else {}
    )
    scheduled_match(
        stage,
        sequence=2,
        status=status,
        field=field,
        home_placeholder=f"Winner of {match.code}",
        **result,
    )

    [placement] = scheduling.autoplace_stage(stage, n_referees_per_match=0).placed

    assert placement.match == match and placement.start == at(tournament, 9)


def test_referee_retry_keeps_the_feeder_before_its_saved_final(tournament, league):
    slot_25(tournament)
    field = open_field(tournament)
    stage = StageFactory(league=league, stage_type="single_elim")
    feeder = pending_match(stage, sequence=1, home_team=None, away_team=None)
    scheduled_match(
        stage,
        sequence=2,
        field=field,
        start=at(tournament, 9, 25),
        home_placeholder=f"Winner of {feeder.code}",
    )
    eligible_referee(league, starts_at=at(tournament, 9, 50))

    [placement] = scheduling.autoplace_stage(stage).placed

    assert placement.match == feeder and placement.start == at(tournament, 9)
    assert placement.understaffed and placement.assignments == []


def test_pending_final_waits_while_a_feeder_has_no_time(tournament, league, field, ref):
    stage = StageFactory(league=league, stage_type="single_elim")
    feeder = pending_match(
        stage,
        sequence=1,
        code=f"{league.abbrev}#1:SF1",
        duration=datetime.timedelta(hours=5),
    )
    final = pending_match(
        stage,
        sequence=2,
        home_team=None,
        away_team=None,
        home_placeholder=f"Winner of {feeder.code}",
        away_placeholder="",
    )

    report = scheduling.autoplace_stage(stage)

    assert (
        _waits(report)[final.pk].detail["message"]
        == f"waits for match {feeder.code} to be scheduled"
    )


def test_no_team_plays_two_slots_in_a_row_while_another_slot_exists(tournament, league, field, ref):
    slot_25(tournament)
    with_rest(tournament)
    stage = StageFactory(league=league)
    a, b = TeamFactory(league=league), TeamFactory(league=league)
    first = pending_match(stage, sequence=1, home_team=a, away_team=b)
    second = pending_match(stage, sequence=2, home_team=a, away_team=TeamFactory(league=league))

    report = scheduling.autoplace_stage(stage)

    assert report.placed_count == 2
    first.refresh_from_db()
    second.refresh_from_db()
    # 09:00-09:25, then one free slot (09:25-09:50), then 09:50.
    assert (first.scheduled_start, second.scheduled_start) == (
        at(tournament, 9),
        at(tournament, 9, 50),
    )


def test_a_match_that_only_fits_by_breaking_rest_is_reported_as_team_rest(tournament, league, ref):
    slot_25(tournament)
    with_rest(tournament)
    open_field(tournament, start=datetime.time(9), end=datetime.time(9, 50))
    stage = StageFactory(league=league)
    a = TeamFactory(league=league)
    pending_match(stage, sequence=1, home_team=a, away_team=TeamFactory(league=league))
    second = pending_match(stage, sequence=2, home_team=a, away_team=TeamFactory(league=league))

    for run in (scheduling.predict_autoplace, scheduling.autoplace_stage):
        report = run(stage)
        [unplaced] = report.unplaced
        assert unplaced.match == second and unplaced.reason == UnplacedReason.TEAM_REST
        assert unplaced.detail["start_iso"].startswith(f"{tournament.start_date}T09:25")
    second.refresh_from_db()
    assert second.scheduled_start is None


def test_rest_zero_turns_the_rule_off(tournament, league, field, ref):
    slot_25(tournament)
    with_rest(tournament, 0)
    stage = StageFactory(league=league)
    a = TeamFactory(league=league)
    pending_match(stage, sequence=1, home_team=a, away_team=TeamFactory(league=league))
    second = pending_match(stage, sequence=2, home_team=a, away_team=TeamFactory(league=league))
    scheduling.autoplace_stage(stage)
    second.refresh_from_db()
    assert second.scheduled_start == at(tournament, 9, 25)


def test_a_lunch_window_keeps_a_free_slot_for_the_team_and_the_referee(tournament, league):
    from core.models import TeamEvent
    from core.tests.factories import make_event_block

    slot_25(tournament)
    with_rest(tournament, 0)
    open_field(tournament, start=datetime.time(9), end=datetime.time(13))
    make_event_block(
        tournament=tournament,
        name="Lunch",
        date=tournament.start_date,
        starts_at=datetime.time(10),
        ends_at=datetime.time(11),
        kind=TeamEvent.Kind.LUNCH,
    )
    stage = StageFactory(league=league)
    team = TeamFactory(league=league)
    matches = [
        pending_match(stage, sequence=i, home_team=team, away_team=TeamFactory(league=league))
        for i in range(1, 6)
    ]
    ref = eligible_referee(league)

    report = scheduling.autoplace_stage(stage)

    assert report.placed_count == 5 and report.lunch_missed == []
    spans = sorted(
        (m.scheduled_start, m.scheduled_start + MIN25)
        for m in Match.objects.filter(pk__in=[m.pk for m in matches])
    )
    window = (at(tournament, 10), at(tournament, 11))
    from soccer.breaks import has_lunch

    assert has_lunch(spans, window, MIN25)
    assert ref  # the referee works the same matches and keeps the same gap


def test_the_report_names_people_who_miss_lunch(tournament, league):
    from core.models import TeamEvent
    from core.tests.factories import make_event_block

    slot_25(tournament)
    with_rest(tournament, 0)
    open_field(tournament, start=datetime.time(10), end=datetime.time(11))
    make_event_block(
        tournament=tournament,
        name="Lunch",
        date=tournament.start_date,
        starts_at=datetime.time(10),
        ends_at=datetime.time(11),
        kind=TeamEvent.Kind.LUNCH,
    )
    stage = StageFactory(league=league)
    team = TeamFactory(league=league, name="Busy Bees")
    for i in (1, 2):
        pending_match(stage, sequence=i, home_team=team, away_team=TeamFactory(league=league))

    report = scheduling.autoplace_stage(stage, n_referees_per_match=0)

    assert report.placed_count == 2
    assert any("Busy Bees" in line for line in report.lunch_missed)


def test_a_referee_who_would_lose_their_lunch_gap_is_passed_over_for_one_who_keeps_it(
    tournament, league
):
    """Lunch keeping outranks the even-workload tie-break when picking referees (#388)."""
    from core.models import TeamEvent
    from core.tests.factories import make_event_block

    slot_25(tournament)
    with_rest(tournament, 0)
    lunch_field = open_field(tournament, start=datetime.time(9, 50), end=datetime.time(11, 5))
    morning_field = open_field(tournament, start=datetime.time(9), end=datetime.time(10, 15))
    make_event_block(
        tournament=tournament,
        name="Lunch",
        date=tournament.start_date,
        starts_at=datetime.time(10),
        ends_at=datetime.time(11, 5),
        kind=TeamEvent.Kind.LUNCH,
    )
    stage = StageFactory(league=league)
    busy_morning = eligible_referee(league, person__first_name="Early", person__last_name="Bird")
    would_lose = eligible_referee(league, person__first_name="Lunchless", person__last_name="Larry")
    # ``busy_morning`` has three matches, ``would_lose`` two (09:50 and 10:40): by workload alone
    # ``would_lose`` is next, but the match at 10:15 would leave them no free slot in the window.
    for start in (at(tournament, 9), at(tournament, 9, 25), at(tournament, 9, 50)):
        match = scheduled_match(stage, start=start, field=morning_field)
        MatchRefereeFactory(match=match, referee=busy_morning)
    for start in (at(tournament, 9, 50), at(tournament, 10, 40)):
        match = scheduled_match(stage, start=start, field=lunch_field)
        MatchRefereeFactory(match=match, referee=would_lose)
    target = pending_match(stage, sequence=9)

    report = scheduling.autoplace_stage(stage, n_referees_per_match=1)

    target.refresh_from_db()
    assert report.unplaced == [], report.unplaced
    assert target.scheduled_start == at(tournament, 10, 15)
    assert list(MatchReferee.objects.filter(match=target).values_list("referee", flat=True)) == [
        busy_morning.pk
    ]


def test_a_lunch_block_shorter_than_a_slot_is_judged_by_its_own_length(tournament, league):
    from core.models import TeamEvent
    from core.tests.factories import make_event_block

    slot_25(tournament)
    with_rest(tournament, 0)
    open_field(tournament, start=datetime.time(9), end=datetime.time(10))
    make_event_block(
        tournament=tournament,
        name="Lunch",
        date=tournament.start_date,
        starts_at=datetime.time(12),
        ends_at=datetime.time(12, 15),
        kind=TeamEvent.Kind.LUNCH,
    )
    stage = StageFactory(league=league)
    pending_match(
        stage,
        sequence=1,
        home_team=TeamFactory(league=league),
        away_team=TeamFactory(league=league),
    )

    report = scheduling.autoplace_stage(stage, n_referees_per_match=0)

    assert report.placed_count == 1
    # Free at 12:00-12:15, which is all a 15-minute block can ask for.
    assert report.lunch_missed == []


def _short_lunch(tournament, league, field_start=datetime.time(11, 35)):
    from core.models import TeamEvent
    from core.tests.factories import make_event_block

    slot_25(tournament)
    with_rest(tournament, 0)
    open_field(tournament, start=field_start, end=datetime.time(13))
    make_event_block(
        tournament=tournament,
        name="Lunch",
        date=tournament.start_date,
        starts_at=datetime.time(12),
        ends_at=datetime.time(12, 15),
        kind=TeamEvent.Kind.LUNCH,
    )
    return StageFactory(league=league)


def test_a_team_keeps_the_gap_of_a_lunch_block_shorter_than_a_slot(tournament, league):
    stage = _short_lunch(tournament, league)
    team = TeamFactory(league=league)
    first, second = (
        pending_match(stage, sequence=i, home_team=team, away_team=TeamFactory(league=league))
        for i in (1, 2)
    )

    report = scheduling.autoplace_stage(stage, n_referees_per_match=0)

    assert report.placed_count == 2 and report.lunch_missed == []
    first.refresh_from_db()
    second.refresh_from_db()
    assert first.scheduled_start == at(tournament, 11, 35)
    # 12:00 would cover all of the 15-minute lunch block: the next grid point keeps it free.
    assert second.scheduled_start == at(tournament, 12, 25)


def test_a_referee_who_would_lose_a_short_lunch_gap_is_picked_last(tournament, league):
    from core.models import TeamEvent
    from core.tests.factories import make_event_block

    slot_25(tournament)
    with_rest(tournament, 0)
    # The only slot is 12:10-12:35, which cuts into the 20-minute lunch block (12:00-12:20).
    open_field(tournament, start=datetime.time(12, 10), end=datetime.time(12, 35))
    make_event_block(
        tournament=tournament,
        name="Lunch",
        date=tournament.start_date,
        starts_at=datetime.time(12),
        ends_at=datetime.time(12, 20),
        kind=TeamEvent.Kind.LUNCH,
    )
    stage = StageFactory(league=league)
    other = StageFactory(league=league)
    already_without_lunch = eligible_referee(league)
    has_lunch_gap = eligible_referee(league)
    # One referee already has no free 20 minutes in the block (works until 12:10) and more
    # matches; the other has the whole block free and no matches at all.
    for hour, minute in ((8, 0), (11, 45)):
        MatchRefereeFactory(
            match=scheduled_match(other, start=at(tournament, hour, minute), field=None),
            referee=already_without_lunch,
        )
    match = pending_match(
        stage,
        sequence=1,
        home_team=TeamFactory(league=league),
        away_team=TeamFactory(league=league),
    )

    report = scheduling.autoplace_stage(stage, n_referees_per_match=1)

    assert report.placed_count == 1
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 12, 10)
    assigned = list(MatchReferee.objects.filter(match=match).values_list("referee", flat=True))
    assert assigned == [already_without_lunch.pk] and has_lunch_gap.pk not in assigned


@pytest.mark.parametrize("tz_name", ["Europe/Bratislava", "America/New_York"])
def test_retained_referee_window_keeps_the_tournament_local_grid(tournament, league, tz_name):
    tournament.timezone = tz_name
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
