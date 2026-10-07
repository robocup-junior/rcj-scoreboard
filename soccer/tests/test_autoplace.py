"""End-to-end tests for ``autoplace_stage`` / ``predict_autoplace``."""

import datetime
import itertools
import zoneinfo

import pytest
from auditlog.models import LogEntry
from django.utils import timezone

from core.models import Stage, Tournament
from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    UserFactory,
    VenueFactory,
)
from soccer import scheduling
from soccer.models import Match, MatchReferee, ScheduleTemplate
from soccer.scheduling import UnplacedReason
from soccer.tests.factories import MatchFactory, MatchRefereeFactory
from soccer.tests.scheduling_helpers import (
    MIN25,
    at,
    eligible_referee,
    open_venue,
    pending_match,
    scheduled_match,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def venue(tournament):
    return open_venue(tournament)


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
    Tournament.objects.filter(pk=stage.league.tournament_id).update(timezone="Not/A/Real_Zone")


def _drop_template(stage):
    ScheduleTemplate.objects.filter(tournament=stage.league.tournament).delete()


def _make_non_soccer(stage):
    Stage.objects.filter(pk=stage.pk).update(league_app="not_soccer")


@pytest.mark.parametrize("run", [scheduling.autoplace_stage, scheduling.predict_autoplace])
@pytest.mark.parametrize(
    "breakage, kwargs, message",
    [
        (None, {"n_referees_per_match": 0}, "n_referees_per_match must be >= 1"),
        (_make_non_soccer, {}, r"stage\.league_app must be"),
        (_disable_autoplace, {}, "autoplace_enabled is False"),
        (_set_bad_timezone, {}, "invalid timezone"),
        (_drop_template, {}, "no ScheduleTemplate"),
    ],
)
def test_invalid_inputs_raise(stage, run, breakage, kwargs, message):
    if breakage:
        breakage(stage)
    stage = Stage.objects.select_related("league__tournament").get(pk=stage.pk)
    with pytest.raises(ValueError, match=message):
        run(stage, **kwargs)


def test_unknown_mode_raises(stage):
    with pytest.raises(ValueError, match="mode must be"):
        scheduling.autoplace_stage(stage, mode="bogus")


def test_places_every_match_across_venues_and_rerun_is_a_no_op(tournament, league, stage):
    venues = [open_venue(tournament), open_venue(tournament)]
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
        assert m.venue in venues
        assert MatchReferee.objects.filter(match=m).count() == 1
    before = _starts(matches)
    assert scheduling.autoplace_stage(stage, mode="fill").placed_count == 0
    assert _starts(matches) == before


def test_report_carries_placement_details(tournament, stage, venue, ref):
    match = pending_match(stage)
    report = scheduling.autoplace_stage(stage)
    [placement] = report.placed
    assert placement.match == match
    assert placement.start == at(tournament, 9)
    assert placement.venue == venue
    assert placement.assignments == [(ref, MatchReferee.Role.MAIN)]


def test_dry_run_matches_real_run_and_writes_nothing(stage, venue, ref):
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


def test_unresolved_teams_are_reported_then_placed_once_resolved(league, stage, venue, ref):
    resolved = pending_match(stage)
    placeholder = pending_match(
        stage, home_team=TeamFactory(league=league), away_team=None, away_placeholder="Winner QF1"
    )

    report = scheduling.autoplace_stage(stage)

    assert [p.match for p in report.placed] == [resolved]
    [unplaced] = report.unplaced
    assert unplaced.match == placeholder
    assert unplaced.reason == UnplacedReason.TEAMS_NOT_RESOLVED
    assert unplaced.detail == {}

    resolved.refresh_from_db()
    first_slot = (resolved.scheduled_start, resolved.venue_id)
    placeholder.away_team = TeamFactory(league=league)
    placeholder.away_placeholder = ""
    placeholder.save()

    assert scheduling.autoplace_stage(stage, mode="fill").placed_count == 1
    placeholder.refresh_from_db()
    resolved.refresh_from_db()
    assert placeholder.scheduled_start is not None
    assert (resolved.scheduled_start, resolved.venue_id) == first_slot


def _no_venue(tournament, league):
    pass


def _short_window(tournament, league):
    open_venue(tournament, end=datetime.time(9, 10))


def _other_league_venue(tournament, league):
    open_venue(tournament).leagues.set([LeagueFactory(tournament=tournament)])


@pytest.mark.parametrize("venue_setup", [_no_venue, _short_window, _other_league_venue])
def test_no_valid_slot(tournament, league, stage, ref, venue_setup):
    venue_setup(tournament, league)
    pending_match(stage)
    report = scheduling.autoplace_stage(stage)
    assert report.placed_count == 0
    [unplaced] = report.unplaced
    assert unplaced.reason == UnplacedReason.NO_VALID_SLOT
    assert unplaced.detail == {}


def test_venue_listing_several_leagues_accepts_each(tournament, league, stage, venue, ref):
    venue.leagues.set([LeagueFactory(tournament=tournament), league])
    match = pending_match(stage)
    assert scheduling.autoplace_stage(stage).placed_count == 1
    match.refresh_from_db()
    assert match.venue == venue


@pytest.mark.parametrize("with_ineligible_ref", [False, True])
def test_insufficient_referees(tournament, stage, venue, with_ineligible_ref):
    if with_ineligible_ref:
        eligible_referee(stage.league).league_eligibilities.all().delete()
    match = pending_match(stage)

    report = scheduling.autoplace_stage(stage)

    [unplaced] = report.unplaced
    assert unplaced.reason == UnplacedReason.INSUFFICIENT_REFEREES
    assert unplaced.detail == {
        "available": 0,
        "required": 1,
        "attempted_start_iso": at(tournament, 9).isoformat(),
        "attempted_venue_id": venue.id,
        "attempted_venue_name": venue.name,
    }
    match.refresh_from_db()
    assert match.scheduled_start is None
    assert match.venue is None


def test_sweeps_past_team_busy_in_another_stage(tournament, league, stage, venue, ref):
    team = TeamFactory(league=league)
    scheduled_match(
        StageFactory(league=league), home_team=team, venue=VenueFactory(tournament=tournament)
    )
    match = pending_match(stage, home_team=team)

    assert scheduling.autoplace_stage(stage).placed_count == 1
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 9, 25)
    assert match.venue == venue


def test_venue_break_between_matches(tournament, stage, venue, ref):
    tournament.schedule_template.break_between_matches = datetime.timedelta(minutes=15)
    tournament.schedule_template.save()
    matches = [pending_match(stage), pending_match(stage)]

    assert scheduling.autoplace_stage(stage).placed_count == 2
    assert _starts(matches) == [at(tournament, 9), at(tournament, 9, 40)]


def test_byes_are_skipped(league, stage, venue, ref):
    MatchFactory(stage=stage, home_team=TeamFactory(league=league), away_team=None, is_bye=True)
    report = scheduling.autoplace_stage(stage)
    assert report.placed_count == 0
    assert report.unplaced == []


def test_reset_clears_and_replaces_scheduled_matches(tournament, stage, venue, ref):
    match = scheduled_match(stage, venue=venue)
    MatchRefereeFactory(match=match, referee=ref)

    assert scheduling.autoplace_stage(stage, mode="reset").placed_count == 1
    match.refresh_from_db()
    assert match.scheduled_start == at(tournament, 9)
    assert match.venue == venue
    assert MatchReferee.objects.filter(match=match).count() == 1


@pytest.mark.parametrize("status", ["completed", "forfeited", "cancelled", "withdrawn_forfeit"])
def test_reset_preserves_terminal_matches(tournament, stage, venue, status):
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
    match = scheduled_match(stage, venue=venue, status=status, **result)

    scheduling.autoplace_stage(stage, mode="reset")

    match.refresh_from_db()
    assert (match.scheduled_start, match.venue_id, match.status) == (
        at(tournament, 9),
        venue.id,
        status,
    )


@pytest.mark.parametrize("with_actor", [True, False])
def test_audit_entries_carry_the_actor(stage, venue, ref, with_actor):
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
def test_failure_mid_run_rolls_back_every_write(stage, venue, ref, monkeypatch):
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


def test_two_referees_are_main_then_assistant(league, stage, venue):
    eligible_referee(league)
    eligible_referee(league)
    match = pending_match(stage)
    scheduling.autoplace_stage(stage, n_referees_per_match=2)
    roles = MatchReferee.objects.filter(match=match).order_by("assigned_at", "pk")
    assert list(roles.values_list("role", flat=True)) == ["main", "assistant"]


def test_prefers_the_less_loaded_referee(tournament, league, stage, venue):
    busy, idle = eligible_referee(league, last_name="A"), eligible_referee(league, last_name="B")
    prior = scheduled_match(
        StageFactory(league=league), start=at(tournament, 13), venue=open_venue(tournament)
    )
    MatchRefereeFactory(match=prior, referee=busy)
    match = pending_match(stage)

    scheduling.autoplace_stage(stage)
    assert MatchReferee.objects.get(match=match).referee == idle


def test_referee_busy_in_another_stage_is_skipped(tournament, league, stage, venue):
    busy, free = eligible_referee(league, last_name="A"), eligible_referee(league, last_name="B")
    other_stage = StageFactory(league=league)
    MatchRefereeFactory(match=scheduled_match(other_stage, venue=venue), referee=busy)
    # Equal load, so only the 09:00 double-booking can push "A" aside.
    later = scheduled_match(other_stage, start=at(tournament, 13), venue=venue)
    MatchRefereeFactory(match=later, referee=free)
    second_venue = open_venue(tournament)
    match = pending_match(stage)

    assert scheduling.autoplace_stage(stage).placed_count == 1
    match.refresh_from_db()
    assert (match.scheduled_start, match.venue) == (at(tournament, 9), second_venue)
    assert MatchReferee.objects.get(match=match).referee == free


def test_every_created_assignment_passes_full_clean(tournament, league, stage):
    for _ in range(2):
        open_venue(tournament)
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


def test_rerun_after_adding_a_referee_places_only_the_leftovers(tournament, league, stage, venue):
    eligible_referee(league, starts_at=at(tournament, 9), ends_at=at(tournament, 9, 25))
    first, second = pending_match(stage), pending_match(stage)

    scheduling.autoplace_stage(stage)
    first.refresh_from_db()
    first_slot = (first.scheduled_start, first.venue_id)
    assert first_slot[0] is not None
    assert _starts([second]) == [None]

    eligible_referee(league, starts_at=at(tournament, 9))
    scheduling.autoplace_stage(stage, mode="fill")
    first.refresh_from_db()
    assert (first.scheduled_start, first.venue_id) == first_slot
    assert _starts([second]) != [None]


def test_local_venue_time_survives_non_utc_timezone():
    tournament = TournamentFactory(
        timezone="Europe/Bratislava",
        start_date=datetime.date(2026, 5, 1),
        end_date=datetime.date(2026, 5, 3),
    )
    league = LeagueFactory(tournament=tournament)
    stage = StageFactory(league=league)
    open_venue(tournament)
    eligible_referee(league)
    match = pending_match(stage)

    assert scheduling.autoplace_stage(stage).placed_count == 1
    match.refresh_from_db()
    tz = zoneinfo.ZoneInfo("Europe/Bratislava")
    assert match.scheduled_start.astimezone(tz) == datetime.datetime(2026, 5, 1, 9, tzinfo=tz)


def test_placed_referees_are_audited_and_tagged_with_the_run(stage, venue, ref):
    actor = UserFactory()
    match = pending_match(stage)
    scheduling.autoplace_stage(stage, actor=actor)
    row = MatchReferee.objects.get(match=match)
    entry = LogEntry.objects.get_for_object(row).get()
    assert entry.action == LogEntry.Action.CREATE
    assert entry.changes_dict["referee"] == ["None", str(ref.pk)]
    assert (entry.actor_id, entry.additional_data) == (
        actor.pk,
        {"event": "autoplace", "mode": "fill"},
    )


def test_reset_logs_the_cleared_slot_of_every_scheduled_match(stage, venue, ref):
    actor = UserFactory()
    match = scheduled_match(stage, venue=venue)
    scheduling.autoplace_stage(stage, mode="reset", actor=actor)
    cleared = [
        e
        for e in LogEntry.objects.get_for_object(match).filter(action=LogEntry.Action.UPDATE)
        if e.changes_dict.get("scheduled_start", [None, None])[1] == "None"
    ]
    [entry] = cleared
    assert entry.changes_dict["venue"] == [str(venue.pk), "None"]
    assert entry.changes_dict["scheduled_start"][0] != "None"
    assert (entry.actor_id, entry.additional_data) == (
        actor.pk,
        {"event": "autoplace", "mode": "reset"},
    )
