"""Tests for soccer.scheduling (#26).

See docs/superpowers/specs/2026-04-22-auto-placement-design.md.
"""

import datetime
import zoneinfo

import pytest
from auditlog.models import LogEntry
from django.core.exceptions import ValidationError
from django.utils import timezone as dj_timezone

from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
)
from core.tests.factories import (
    VenueFactory as CoreVenueFactory,
)
from soccer import scheduling
from soccer.models import STAGE_TYPE_ROUND_ROBIN, MatchReferee
from soccer.tests.factories import (
    MatchFactory,
    RefereeAvailabilityFactory,
    RefereeFactory,
    RefereeLeagueEligibilityFactory,
    RefereeTeamConflictFactory,
    VenueAvailabilityFactory,
)


@pytest.mark.django_db
class TestEffectiveMatchDuration:
    def test_returns_match_duration_when_set(self):
        match = MatchFactory(duration=datetime.timedelta(minutes=17))
        assert scheduling.effective_match_duration(match) == datetime.timedelta(minutes=17)

    def test_falls_back_to_template_when_match_duration_null(self):
        match = MatchFactory(duration=None)
        template = match.stage.league.tournament.schedule_template
        template.default_match_duration = datetime.timedelta(minutes=30)
        template.save()
        match.refresh_from_db()
        assert scheduling.effective_match_duration(match) == datetime.timedelta(minutes=30)

    def test_returns_default_template_value_without_override(self):
        match = MatchFactory(duration=None)
        # Tournament auto-creates a ScheduleTemplate with 25-min default.
        assert scheduling.effective_match_duration(match) == datetime.timedelta(minutes=25)


@pytest.mark.django_db
class TestMatchRefereeHonoursCustomDuration:
    """Regression for spec §9 collateral fix: MatchReferee.clean must
    use the shared resolver, not a hardcoded constant."""

    def test_custom_30min_template_rejects_25min_availability(self):
        tournament = TournamentFactory()
        tournament.schedule_template.default_match_duration = datetime.timedelta(minutes=30)
        tournament.schedule_template.save()

        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league)
        tz = zoneinfo.ZoneInfo(tournament.timezone)
        start = datetime.datetime.combine(tournament.start_date, datetime.time(9, 0), tzinfo=tz)
        match = MatchFactory(
            stage=stage, scheduled_start=start, duration=None
        )  # duration=None → uses template

        referee = RefereeFactory(tournament=tournament)
        RefereeLeagueEligibilityFactory(referee=referee, league=league)
        # Window covers 25 min, not 30 min.
        RefereeAvailabilityFactory(
            referee=referee,
            starts_at=start,
            ends_at=start + datetime.timedelta(minutes=25),
        )

        mr = MatchReferee(match=match, referee=referee)
        with pytest.raises(ValidationError) as exc_info:
            mr.clean()
        # Error message includes the 30-min end, not 25-min.
        assert "availability window covering this match" in str(exc_info.value)


@pytest.mark.django_db
class TestAutoplacePreconditions:
    def test_raises_when_autoplace_disabled(self):
        stage = StageFactory(stage_type=STAGE_TYPE_ROUND_ROBIN)
        from soccer.models import SoccerStageConfig

        SoccerStageConfig.objects.create(stage=stage, rr_legs=1)
        t = stage.league.tournament
        t.schedule_template.autoplace_enabled = False
        t.schedule_template.save()

        with pytest.raises(ValueError, match="autoplace_enabled"):
            scheduling.autoplace_stage(stage)

    def test_raises_when_n_referees_below_one(self):
        stage = StageFactory(stage_type=STAGE_TYPE_ROUND_ROBIN)
        with pytest.raises(ValueError, match="n_referees_per_match"):
            scheduling.autoplace_stage(stage, n_referees_per_match=0)

    def test_raises_when_stage_is_not_soccer(self):
        stage = StageFactory(league_app="not-soccer")
        with pytest.raises(ValueError, match="league_app"):
            scheduling.autoplace_stage(stage)


@pytest.mark.django_db
class TestReportTypes:
    def test_unplaced_reason_enum_values(self):
        assert scheduling.UnplacedReason.TEAMS_NOT_RESOLVED.value == "teams_not_resolved"
        assert scheduling.UnplacedReason.NO_VALID_SLOT.value == "no_valid_slot"
        assert scheduling.UnplacedReason.INSUFFICIENT_REFEREES.value == "insufficient_referees"

    def test_autoplace_report_is_composable(self):
        report = scheduling.AutoplaceReport(placed_count=0, unplaced=[])
        assert report.placed_count == 0
        assert report.unplaced == []

    def test_autoplace_report_placed_defaults_to_empty_list(self):
        from soccer.scheduling import AutoplaceReport

        report = AutoplaceReport(placed_count=0, unplaced=[])
        assert report.placed == []

    def test_planned_placement_has_required_fields(self):
        """PlannedPlacement is a frozen dataclass holding the
        proposed (match, start, venue, assignments) tuple."""
        from dataclasses import FrozenInstanceError
        from unittest.mock import MagicMock

        from soccer.scheduling import PlannedPlacement

        pp = PlannedPlacement(
            match=MagicMock(),
            start=MagicMock(),
            venue=MagicMock(),
            assignments=[],
        )
        with pytest.raises(FrozenInstanceError):
            pp.match = MagicMock()


def _dt(h, m=0):
    """Aware datetime at the given hour/minute on 2026-05-01 in UTC."""
    return datetime.datetime(2026, 5, 1, h, m, tzinfo=datetime.UTC)


class TestEarliestValidStart:
    """Pure-function tests. No DB. Spec §5.3 step 3 pseudocode."""

    def test_empty_window_returns_window_start(self):
        got = scheduling._earliest_valid_start(
            window_start=_dt(9),
            window_end=_dt(12),
            duration=datetime.timedelta(minutes=25),
            venue_occupancy_in_window=[],
            team_occupancy_combined=[],
            break_between_matches=datetime.timedelta(minutes=5),
        )
        assert got == _dt(9)

    def test_window_too_short_returns_none(self):
        got = scheduling._earliest_valid_start(
            window_start=_dt(9),
            window_end=_dt(9, 20),
            duration=datetime.timedelta(minutes=25),
            venue_occupancy_in_window=[],
            team_occupancy_combined=[],
            break_between_matches=datetime.timedelta(minutes=5),
        )
        assert got is None

    def test_venue_blocker_pushes_start_past_block_plus_break(self):
        got = scheduling._earliest_valid_start(
            window_start=_dt(9),
            window_end=_dt(12),
            duration=datetime.timedelta(minutes=25),
            venue_occupancy_in_window=[(_dt(9), _dt(9, 25))],
            team_occupancy_combined=[],
            break_between_matches=datetime.timedelta(minutes=5),
        )
        assert got == _dt(9, 30)  # 9:25 end + 5-min break

    def test_team_blocker_uses_bare_interval_no_break(self):
        got = scheduling._earliest_valid_start(
            window_start=_dt(9),
            window_end=_dt(12),
            duration=datetime.timedelta(minutes=25),
            venue_occupancy_in_window=[],
            team_occupancy_combined=[(_dt(9), _dt(9, 25))],
            break_between_matches=datetime.timedelta(minutes=5),
        )
        assert got == _dt(9, 25)  # no break padding for teams

    def test_both_blockers_interact(self):
        got = scheduling._earliest_valid_start(
            window_start=_dt(9),
            window_end=_dt(12),
            duration=datetime.timedelta(minutes=25),
            venue_occupancy_in_window=[(_dt(9), _dt(9, 25))],  # forces >= 9:30
            team_occupancy_combined=[(_dt(9, 30), _dt(10))],  # forces >= 10:00
            break_between_matches=datetime.timedelta(minutes=5),
        )
        assert got == _dt(10)

    def test_returns_none_when_no_fit_before_window_end(self):
        # Venue busy most of the window; the tail is < duration.
        got = scheduling._earliest_valid_start(
            window_start=_dt(9),
            window_end=_dt(9, 50),
            duration=datetime.timedelta(minutes=25),
            venue_occupancy_in_window=[(_dt(9), _dt(9, 25))],
            team_occupancy_combined=[],
            break_between_matches=datetime.timedelta(minutes=5),
        )
        # 9:25 + 5 = 9:30; 9:30 + 25 = 9:55 > 9:50 → None.
        assert got is None

    def test_symmetric_venue_check_rejects_start_that_runs_into_later_block(self):
        # Venue blocker starts at 9:10; a 9:00 start of 25 min would
        # overlap [9:00, 9:25]-ish? Actually venue blocker at 9:10-9:35
        # means start must satisfy start+25+5 <= 9:10 → start <= 8:40,
        # OR start >= 9:40. Earliest is 9:40.
        got = scheduling._earliest_valid_start(
            window_start=_dt(9),
            window_end=_dt(11),
            duration=datetime.timedelta(minutes=25),
            venue_occupancy_in_window=[(_dt(9, 10), _dt(9, 35))],
            team_occupancy_combined=[],
            break_between_matches=datetime.timedelta(minutes=5),
        )
        assert got == _dt(9, 40)

    def test_rounds_start_up_to_whole_minute(self):
        # Push window_start to a sub-minute moment.
        weird_start = _dt(9).replace(second=13, microsecond=456000)
        got = scheduling._earliest_valid_start(
            window_start=weird_start,
            window_end=_dt(12),
            duration=datetime.timedelta(minutes=25),
            venue_occupancy_in_window=[],
            team_occupancy_combined=[],
            break_between_matches=datetime.timedelta(minutes=5),
        )
        assert got == _dt(9, 1)  # rounded up to :01:00

    def test_ordering_of_blockers_does_not_matter(self):
        # Same blockers, different list order → same result.
        venue_a = [(_dt(9), _dt(9, 25)), (_dt(10), _dt(10, 25))]
        venue_b = list(reversed(venue_a))
        kwargs = dict(
            window_start=_dt(9),
            window_end=_dt(12),
            duration=datetime.timedelta(minutes=25),
            team_occupancy_combined=[],
            break_between_matches=datetime.timedelta(minutes=5),
        )
        got_a = scheduling._earliest_valid_start(venue_occupancy_in_window=venue_a, **kwargs)
        got_b = scheduling._earliest_valid_start(venue_occupancy_in_window=venue_b, **kwargs)
        assert got_a == got_b


class TestCheckVenueSlot:
    """Pure-function tests. Spec §6b."""

    def test_ok_when_inside_window_and_no_occupancy(self):
        result = scheduling.check_venue_slot(
            match_duration=datetime.timedelta(minutes=25),
            match_league_id=1,
            venue_league_ids=[],  # universal
            start=_dt(9),
            availability_windows=[(_dt(9), _dt(12))],
            venue_occupancy=[],
            break_between_matches=datetime.timedelta(minutes=5),
        )
        assert result.ok is True
        assert result.reason is None

    def test_rejects_when_start_outside_any_window(self):
        result = scheduling.check_venue_slot(
            match_duration=datetime.timedelta(minutes=25),
            match_league_id=1,
            venue_league_ids=[],
            start=_dt(13),
            availability_windows=[(_dt(9), _dt(12))],
            venue_occupancy=[],
            break_between_matches=datetime.timedelta(minutes=5),
        )
        assert result.ok is False
        assert result.reason == "outside_window"

    def test_rejects_when_match_end_exceeds_window(self):
        result = scheduling.check_venue_slot(
            match_duration=datetime.timedelta(minutes=25),
            match_league_id=1,
            venue_league_ids=[],
            start=_dt(11, 40),
            availability_windows=[(_dt(9), _dt(12))],
            venue_occupancy=[],
            break_between_matches=datetime.timedelta(minutes=5),
        )
        assert result.ok is False
        assert result.reason == "outside_window"  # 11:40 + 25 = 12:05 > 12:00

    def test_rejects_on_venue_occupancy_overlap(self):
        result = scheduling.check_venue_slot(
            match_duration=datetime.timedelta(minutes=25),
            match_league_id=1,
            venue_league_ids=[],
            start=_dt(9, 10),
            availability_windows=[(_dt(9), _dt(12))],
            venue_occupancy=[(_dt(9), _dt(9, 25))],  # blocks 9:10
            break_between_matches=datetime.timedelta(minutes=5),
        )
        assert result.ok is False
        assert result.reason == "venue_occupied"

    def test_rejects_on_break_violation_after_prior_match(self):
        # Prior match ends at 9:25; break is 5 min; must start >= 9:30.
        result = scheduling.check_venue_slot(
            match_duration=datetime.timedelta(minutes=25),
            match_league_id=1,
            venue_league_ids=[],
            start=_dt(9, 27),
            availability_windows=[(_dt(9), _dt(12))],
            venue_occupancy=[(_dt(9), _dt(9, 25))],
            break_between_matches=datetime.timedelta(minutes=5),
        )
        assert result.ok is False
        assert result.reason == "venue_occupied"

    def test_accepts_exactly_on_break_boundary(self):
        result = scheduling.check_venue_slot(
            match_duration=datetime.timedelta(minutes=25),
            match_league_id=1,
            venue_league_ids=[],
            start=_dt(9, 30),
            availability_windows=[(_dt(9), _dt(12))],
            venue_occupancy=[(_dt(9), _dt(9, 25))],
            break_between_matches=datetime.timedelta(minutes=5),
        )
        assert result.ok is True

    def test_rejects_when_league_filter_excludes_match_league(self):
        result = scheduling.check_venue_slot(
            match_duration=datetime.timedelta(minutes=25),
            match_league_id=7,
            venue_league_ids=[1, 2, 3],  # league 7 not in list
            start=_dt(9),
            availability_windows=[(_dt(9), _dt(12))],
            venue_occupancy=[],
            break_between_matches=datetime.timedelta(minutes=5),
        )
        assert result.ok is False
        assert result.reason == "league_mismatch"

    def test_accepts_when_venue_leagues_empty_universal(self):
        result = scheduling.check_venue_slot(
            match_duration=datetime.timedelta(minutes=25),
            match_league_id=7,
            venue_league_ids=[],  # universal
            start=_dt(9),
            availability_windows=[(_dt(9), _dt(12))],
            venue_occupancy=[],
            break_between_matches=datetime.timedelta(minutes=5),
        )
        assert result.ok is True


class TestCheckTeamAvailability:
    def test_ok_when_both_teams_free(self):
        result = scheduling.check_team_availability(
            match_duration=datetime.timedelta(minutes=25),
            start=_dt(9),
            home_team_occupancy=[],
            away_team_occupancy=[],
        )
        assert result.ok is True

    def test_rejects_on_home_team_overlap(self):
        result = scheduling.check_team_availability(
            match_duration=datetime.timedelta(minutes=25),
            start=_dt(9),
            home_team_occupancy=[(_dt(9), _dt(9, 25))],
            away_team_occupancy=[],
        )
        assert result.ok is False
        assert result.reason == "home_team_overlap"

    def test_rejects_on_away_team_overlap(self):
        result = scheduling.check_team_availability(
            match_duration=datetime.timedelta(minutes=25),
            start=_dt(9),
            home_team_occupancy=[],
            away_team_occupancy=[(_dt(9, 10), _dt(9, 35))],
        )
        assert result.ok is False
        assert result.reason == "away_team_overlap"

    def test_accepts_back_to_back_no_break(self):
        # Team overlap uses BARE interval, no break padding.
        result = scheduling.check_team_availability(
            match_duration=datetime.timedelta(minutes=25),
            start=_dt(9, 25),
            home_team_occupancy=[(_dt(9), _dt(9, 25))],
            away_team_occupancy=[],
        )
        assert result.ok is True  # touches but does not overlap


@pytest.mark.django_db
class TestCheckRefereeEligibility:
    """DB-bound tests: the primitive walks referee relations."""

    def _fresh_tournament_league_stage(self):
        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league)
        return tournament, league, stage

    def _scheduled_match(self, stage, **kwargs):
        tournament = stage.league.tournament
        tz = zoneinfo.ZoneInfo(tournament.timezone)
        start = kwargs.pop(
            "scheduled_start",
            datetime.datetime.combine(tournament.start_date, datetime.time(9, 0), tzinfo=tz),
        )
        return MatchFactory(
            stage=stage,
            scheduled_start=start,
            duration=datetime.timedelta(minutes=25),
            **kwargs,
        )

    def _eligible_referee(self, tournament, league, match_start, match_end):
        referee = RefereeFactory(tournament=tournament)
        RefereeLeagueEligibilityFactory(referee=referee, league=league)
        RefereeAvailabilityFactory(
            referee=referee,
            starts_at=match_start - datetime.timedelta(hours=1),
            ends_at=match_end + datetime.timedelta(hours=1),
        )
        return referee

    def test_ok_for_fully_eligible_referee(self):
        tournament, league, stage = self._fresh_tournament_league_stage()
        match = self._scheduled_match(stage)
        end = match.scheduled_start + datetime.timedelta(minutes=25)
        ref = self._eligible_referee(tournament, league, match.scheduled_start, end)

        result = scheduling.check_referee_eligibility(
            referee=ref,
            match=match,
            start=match.scheduled_start,
            match_duration=datetime.timedelta(minutes=25),
            ref_occupancy=[],
        )
        assert result.ok is True

    def test_rejects_inactive_referee(self):
        tournament, league, stage = self._fresh_tournament_league_stage()
        match = self._scheduled_match(stage)
        end = match.scheduled_start + datetime.timedelta(minutes=25)
        ref = self._eligible_referee(tournament, league, match.scheduled_start, end)
        ref.active = False
        ref.save()

        result = scheduling.check_referee_eligibility(
            referee=ref,
            match=match,
            start=match.scheduled_start,
            match_duration=datetime.timedelta(minutes=25),
            ref_occupancy=[],
        )
        assert result.ok is False
        assert result.reason == "inactive"

    def test_rejects_missing_league_eligibility(self):
        tournament, _league, stage = self._fresh_tournament_league_stage()
        match = self._scheduled_match(stage)
        ref = RefereeFactory(tournament=tournament)  # no league eligibility
        # Give covering availability so we isolate the league failure.
        RefereeAvailabilityFactory(
            referee=ref,
            starts_at=match.scheduled_start - datetime.timedelta(hours=1),
            ends_at=match.scheduled_start + datetime.timedelta(hours=1),
        )
        result = scheduling.check_referee_eligibility(
            referee=ref,
            match=match,
            start=match.scheduled_start,
            match_duration=datetime.timedelta(minutes=25),
            ref_occupancy=[],
        )
        assert result.ok is False
        assert result.reason == "league_not_eligible"

    def test_rejects_missing_availability_window(self):
        tournament, league, stage = self._fresh_tournament_league_stage()
        match = self._scheduled_match(stage)
        ref = RefereeFactory(tournament=tournament)
        RefereeLeagueEligibilityFactory(referee=ref, league=league)
        # No RefereeAvailability.
        result = scheduling.check_referee_eligibility(
            referee=ref,
            match=match,
            start=match.scheduled_start,
            match_duration=datetime.timedelta(minutes=25),
            ref_occupancy=[],
        )
        assert result.ok is False
        assert result.reason == "no_availability"

    def test_rejects_team_conflict(self):
        tournament, league, stage = self._fresh_tournament_league_stage()
        match = self._scheduled_match(stage)
        end = match.scheduled_start + datetime.timedelta(minutes=25)
        ref = self._eligible_referee(tournament, league, match.scheduled_start, end)
        RefereeTeamConflictFactory(referee=ref, team=match.home_team)

        result = scheduling.check_referee_eligibility(
            referee=ref,
            match=match,
            start=match.scheduled_start,
            match_duration=datetime.timedelta(minutes=25),
            ref_occupancy=[],
        )
        assert result.ok is False
        assert result.reason == "team_conflict"

    def test_rejects_when_already_booked_overlapping(self):
        tournament, league, stage = self._fresh_tournament_league_stage()
        match = self._scheduled_match(stage)
        end = match.scheduled_start + datetime.timedelta(minutes=25)
        ref = self._eligible_referee(tournament, league, match.scheduled_start, end)
        result = scheduling.check_referee_eligibility(
            referee=ref,
            match=match,
            start=match.scheduled_start,
            match_duration=datetime.timedelta(minutes=25),
            ref_occupancy=[(match.scheduled_start, end)],
        )
        assert result.ok is False
        assert result.reason == "double_booked"


@pytest.mark.django_db
class TestRefereeFastPathParity:
    """Every branch of :func:`check_referee_eligibility` must agree with
    the in-memory :func:`_ref_eligible_for_slot` fast path used by the
    greedy loop. If they drift, scheduling silently accepts (or
    rejects) assignments that ``MatchReferee.clean`` would reject
    later — exactly the class of bug the mirror comment on
    ``check_referee_eligibility`` warns about."""

    def _fresh(self):
        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league)
        return tournament, league, stage

    def _scheduled_match(self, stage):
        tournament = stage.league.tournament
        tz = zoneinfo.ZoneInfo(tournament.timezone)
        start = datetime.datetime.combine(tournament.start_date, datetime.time(9, 0), tzinfo=tz)
        return MatchFactory(
            stage=stage,
            scheduled_start=start,
            duration=datetime.timedelta(minutes=25),
        )

    def _scenario_ok(self):
        tournament, league, stage = self._fresh()
        match = self._scheduled_match(stage)
        end = match.scheduled_start + datetime.timedelta(minutes=25)
        ref = RefereeFactory(tournament=tournament)
        RefereeLeagueEligibilityFactory(referee=ref, league=league)
        RefereeAvailabilityFactory(
            referee=ref,
            starts_at=match.scheduled_start - datetime.timedelta(hours=1),
            ends_at=end + datetime.timedelta(hours=1),
        )
        return stage, match, ref, []

    def _scenario_inactive(self):
        stage, match, ref, occ = self._scenario_ok()
        ref.active = False
        ref.save()
        return stage, match, ref, occ

    def _scenario_no_league(self):
        tournament, _league, stage = self._fresh()
        match = self._scheduled_match(stage)
        end = match.scheduled_start + datetime.timedelta(minutes=25)
        ref = RefereeFactory(tournament=tournament)
        RefereeAvailabilityFactory(
            referee=ref,
            starts_at=match.scheduled_start - datetime.timedelta(hours=1),
            ends_at=end + datetime.timedelta(hours=1),
        )
        return stage, match, ref, []

    def _scenario_no_availability(self):
        tournament, league, stage = self._fresh()
        match = self._scheduled_match(stage)
        ref = RefereeFactory(tournament=tournament)
        RefereeLeagueEligibilityFactory(referee=ref, league=league)
        return stage, match, ref, []

    def _scenario_team_conflict(self):
        stage, match, ref, occ = self._scenario_ok()
        RefereeTeamConflictFactory(referee=ref, team=match.home_team)
        return stage, match, ref, occ

    def _scenario_double_booked(self):
        stage, match, ref, _occ = self._scenario_ok()
        end = match.scheduled_start + datetime.timedelta(minutes=25)
        return stage, match, ref, [(match.scheduled_start, end)]

    @pytest.mark.parametrize(
        "scenario",
        [
            "_scenario_ok",
            "_scenario_inactive",
            "_scenario_no_league",
            "_scenario_no_availability",
            "_scenario_team_conflict",
            "_scenario_double_booked",
        ],
    )
    def test_db_primitive_agrees_with_fast_path(self, scenario):
        stage, match, ref, extra_occ = getattr(self, scenario)()
        duration = datetime.timedelta(minutes=25)
        start = match.scheduled_start

        db_result = scheduling.check_referee_eligibility(
            referee=ref,
            match=match,
            start=start,
            match_duration=duration,
            ref_occupancy=extra_occ,
        )
        # Build the state from the real DB snapshot so preload paths
        # populate ref_eligible_league_ids / ref_availability /
        # ref_team_conflicts exactly as the scheduler would see them.
        state = scheduling._build_preload(stage)
        # The parity test drives _ref_eligible_for_slot directly, so we
        # need to inject the extra (double-book) occupancy the DB-side
        # call received via ref_occupancy=.
        if extra_occ:
            state.ref_occupancy.setdefault(ref.id, []).extend(extra_occ)
        fast_result = scheduling._ref_eligible_for_slot(
            ref=ref,
            match=match,
            start=start,
            match_duration=duration,
            state=state,
        )
        assert fast_result is db_result.ok, (
            f"parity broke on scenario {scenario}: "
            f"db={db_result.ok} (reason={db_result.reason}) fast={fast_result}"
        )


@pytest.mark.django_db
class TestPredictAutoplace:
    """Dry-run path. Same algorithm as autoplace_stage(mode='fill'),
    but no DB writes, no transactions, no actor context."""

    def _build_happy_stage(self):
        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        from soccer.models import SoccerStageConfig

        SoccerStageConfig.objects.create(stage=stage, rr_legs=1)

        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(tournament.start_date, datetime.time(9, 0), tzinfo=tz)
        venue = CoreVenueFactory(tournament=tournament, name="Field 1")
        VenueAvailabilityFactory(
            venue=venue,
            date=tournament.start_date,
            starts_at=datetime.time(9, 0),
            ends_at=datetime.time(12, 0),
        )
        ref = RefereeFactory(tournament=tournament)
        RefereeLeagueEligibilityFactory(referee=ref, league=league)
        RefereeAvailabilityFactory(
            referee=ref,
            starts_at=day_start - datetime.timedelta(hours=1),
            ends_at=day_start + datetime.timedelta(hours=5),
        )
        teams = [TeamFactory(league=league) for _ in range(3)]
        for i, (h, a) in enumerate([(0, 1), (0, 2), (1, 2)]):
            MatchFactory(
                stage=stage,
                sequence=i + 1,
                home_team=teams[h],
                away_team=teams[a],
                scheduled_start=None,
                venue=None,
                duration=datetime.timedelta(minutes=25),
            )
        return tournament, league, stage, venue, ref, day_start

    def test_dry_run_returns_proposed_placements(self):
        _, _, stage, _, _, _ = self._build_happy_stage()

        report = scheduling.predict_autoplace(stage)

        assert report.placed_count == 3
        assert len(report.placed) == 3
        assert report.unplaced == []

    def test_dry_run_writes_nothing_to_db(self):
        _, _, stage, _, _, _ = self._build_happy_stage()
        before_audit_count = LogEntry.objects.count()

        scheduling.predict_autoplace(stage)

        from soccer.models import Match

        for m in Match.objects.filter(stage=stage):
            assert m.scheduled_start is None
            assert m.venue is None
        assert MatchReferee.objects.filter(match__stage=stage).count() == 0
        assert LogEntry.objects.count() == before_audit_count

    def test_dry_run_parity_with_real_run(self):
        """Predict, then run for real. Counts and unplaced rows
        should match because the dry-run wrote nothing — the real run
        sees the same input state."""
        _, _, stage, _, _, _ = self._build_happy_stage()

        dry = scheduling.predict_autoplace(stage)
        real = scheduling.autoplace_stage(stage)

        assert dry.placed_count == real.placed_count
        assert len(dry.unplaced) == len(real.unplaced)
        dry_codes = sorted(p.match.code for p in dry.placed)
        real_codes = sorted(p.match.code for p in real.placed)
        assert dry_codes == real_codes

    def test_dry_run_honors_in_memory_occupancy(self):
        """Two pending matches sharing a team must be placed in
        non-overlapping slots in the dry-run too — i.e.,
        state.add_placement runs in dry-run mode."""
        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        from soccer.models import SoccerStageConfig

        SoccerStageConfig.objects.create(stage=stage, rr_legs=1)

        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(tournament.start_date, datetime.time(9, 0), tzinfo=tz)
        venue = CoreVenueFactory(tournament=tournament, name="Field 1")
        VenueAvailabilityFactory(
            venue=venue,
            date=tournament.start_date,
            starts_at=datetime.time(9, 0),
            ends_at=datetime.time(12, 0),
        )
        ref = RefereeFactory(tournament=tournament)
        RefereeLeagueEligibilityFactory(referee=ref, league=league)
        RefereeAvailabilityFactory(
            referee=ref,
            starts_at=day_start - datetime.timedelta(hours=1),
            ends_at=day_start + datetime.timedelta(hours=5),
        )

        teams = [TeamFactory(league=league) for _ in range(3)]
        for i, (h, a) in enumerate([(0, 1), (0, 2)]):
            MatchFactory(
                stage=stage,
                sequence=i + 1,
                home_team=teams[h],
                away_team=teams[a],
                scheduled_start=None,
                venue=None,
                duration=datetime.timedelta(minutes=25),
            )

        report = scheduling.predict_autoplace(stage)

        assert report.placed_count == 2
        starts = sorted(p.start for p in report.placed)
        assert (starts[1] - starts[0]) >= datetime.timedelta(minutes=25)


@pytest.mark.django_db
class TestPredictAutoplaceValidation:
    """Validation parity with autoplace_stage. predict_autoplace
    surfaces template / config / timezone errors at preview time so
    the confirm page can render them inline rather than only at POST.
    """

    def test_raises_when_n_referees_below_one(self):
        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league)
        with pytest.raises(ValueError, match="n_referees_per_match must be >= 1"):
            scheduling.predict_autoplace(stage, n_referees_per_match=0)

    def test_raises_when_stage_is_not_soccer(self):
        # Build a stage with a non-soccer league_app via direct DB write,
        # mirroring TestAutoplacePreconditions::test_raises_when_stage_is_not_soccer.
        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league)
        stage.league_app = "not_soccer"
        stage.save(update_fields=["league_app"])
        with pytest.raises(ValueError, match=r"stage\.league_app must be"):
            scheduling.predict_autoplace(stage)

    def test_raises_when_autoplace_disabled(self):
        tournament = TournamentFactory()
        tournament.schedule_template.autoplace_enabled = False
        tournament.schedule_template.save()
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league)
        with pytest.raises(ValueError, match="autoplace_enabled is False"):
            scheduling.predict_autoplace(stage)

    def test_raises_when_timezone_invalid(self):
        tournament = TournamentFactory(timezone="Not/A/Real/Zone")
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league)
        with pytest.raises(ValueError, match="invalid timezone"):
            scheduling.predict_autoplace(stage)


@pytest.mark.django_db
class TestAutoplaceHappyPath:
    def test_places_three_matches_on_two_venues_with_two_refs(self):
        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        from soccer.models import SoccerStageConfig

        SoccerStageConfig.objects.create(stage=stage, rr_legs=1)

        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(tournament.start_date, datetime.time(9, 0), tzinfo=tz)

        # Two venues, each with a 9:00-12:00 window.
        v1 = CoreVenueFactory(tournament=tournament, name="Field 1")
        v2 = CoreVenueFactory(tournament=tournament, name="Field 2")
        VenueAvailabilityFactory(
            venue=v1,
            date=tournament.start_date,
            starts_at=datetime.time(9, 0),
            ends_at=datetime.time(12, 0),
        )
        VenueAvailabilityFactory(
            venue=v2,
            date=tournament.start_date,
            starts_at=datetime.time(9, 0),
            ends_at=datetime.time(12, 0),
        )

        # Two refs, both eligible and covering the window.
        refs = []
        for _ in range(2):
            ref = RefereeFactory(tournament=tournament)
            RefereeLeagueEligibilityFactory(referee=ref, league=league)
            RefereeAvailabilityFactory(
                referee=ref,
                starts_at=day_start - datetime.timedelta(hours=1),
                ends_at=day_start + datetime.timedelta(hours=5),
            )
            refs.append(ref)

        # Three teams, three matches, all SCHEDULED + unplaced.
        teams = [TeamFactory(league=league) for _ in range(3)]
        matches = []
        for i, (home, away) in enumerate([(0, 1), (0, 2), (1, 2)]):
            m = MatchFactory(
                stage=stage,
                sequence=i + 1,
                home_team=teams[home],
                away_team=teams[away],
                scheduled_start=None,
                venue=None,
                duration=datetime.timedelta(minutes=25),
            )
            matches.append(m)

        report = scheduling.autoplace_stage(stage)

        assert report.placed_count == 3
        assert report.unplaced == []
        for m in matches:
            m.refresh_from_db()
            assert m.scheduled_start is not None
            assert m.venue is not None
            assert MatchReferee.objects.filter(match=m).count() == 1

    def test_real_run_populates_placed_with_proposed_decisions(self):
        """Regression: AutoplaceReport.placed should mirror placed_count
        after a real run so callers can show per-match details."""
        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        from soccer.models import SoccerStageConfig

        SoccerStageConfig.objects.create(stage=stage, rr_legs=1)

        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(tournament.start_date, datetime.time(9, 0), tzinfo=tz)

        venue = CoreVenueFactory(tournament=tournament, name="Field 1")
        VenueAvailabilityFactory(
            venue=venue,
            date=tournament.start_date,
            starts_at=datetime.time(9, 0),
            ends_at=datetime.time(12, 0),
        )

        ref = RefereeFactory(tournament=tournament)
        RefereeLeagueEligibilityFactory(referee=ref, league=league)
        RefereeAvailabilityFactory(
            referee=ref,
            starts_at=day_start - datetime.timedelta(hours=1),
            ends_at=day_start + datetime.timedelta(hours=5),
        )

        teams = [TeamFactory(league=league) for _ in range(2)]
        match = MatchFactory(
            stage=stage,
            sequence=1,
            home_team=teams[0],
            away_team=teams[1],
            scheduled_start=None,
            venue=None,
            duration=datetime.timedelta(minutes=25),
        )

        report = scheduling.autoplace_stage(stage)

        assert report.placed_count == 1
        assert len(report.placed) == 1
        placement = report.placed[0]
        assert placement.match == match
        assert placement.start == day_start
        assert placement.venue == venue
        assert len(placement.assignments) == 1
        assert placement.assignments[0][0] == ref
        assert placement.assignments[0][1] == MatchReferee.Role.MAIN

    def test_real_run_partition_excludes_unplaced_from_placed(self):
        """Pin the invariant: a match that ends up in `unplaced` must
        NOT also appear in `placed`, and vice versa."""
        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        from soccer.models import SoccerStageConfig

        SoccerStageConfig.objects.create(stage=stage, rr_legs=1)

        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(tournament.start_date, datetime.time(9, 0), tzinfo=tz)

        venue = CoreVenueFactory(tournament=tournament, name="Field 1")
        VenueAvailabilityFactory(
            venue=venue,
            date=tournament.start_date,
            starts_at=datetime.time(9, 0),
            ends_at=datetime.time(12, 0),
        )
        ref = RefereeFactory(tournament=tournament)
        RefereeLeagueEligibilityFactory(referee=ref, league=league)
        RefereeAvailabilityFactory(
            referee=ref,
            starts_at=day_start - datetime.timedelta(hours=1),
            ends_at=day_start + datetime.timedelta(hours=5),
        )

        teams = [TeamFactory(league=league) for _ in range(2)]
        resolved = MatchFactory(
            stage=stage,
            sequence=1,
            home_team=teams[0],
            away_team=teams[1],
            scheduled_start=None,
            venue=None,
            duration=datetime.timedelta(minutes=25),
        )
        placeholder = MatchFactory(
            stage=stage,
            sequence=2,
            home_team=None,
            away_team=None,
            scheduled_start=None,
            venue=None,
            duration=datetime.timedelta(minutes=25),
        )

        report = scheduling.autoplace_stage(stage)

        assert report.placed_count == 1
        assert len(report.placed) == 1
        assert len(report.unplaced) == 1

        assert report.placed[0].match == resolved
        assert report.unplaced[0].match == placeholder
        assert report.unplaced[0].reason == scheduling.UnplacedReason.TEAMS_NOT_RESOLVED


@pytest.mark.django_db
class TestAutoplaceUnplacedReasons:
    def _setup_minimal(self):
        """Returns (tournament, league, stage, venue, ref, day_start) with one
        9:00-12:00 window on the venue and a fully-eligible ref."""
        import zoneinfo

        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        from soccer.models import SoccerStageConfig

        SoccerStageConfig.objects.create(stage=stage, rr_legs=1)

        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(tournament.start_date, datetime.time(9, 0), tzinfo=tz)

        venue = CoreVenueFactory(tournament=tournament)
        VenueAvailabilityFactory(
            venue=venue,
            date=tournament.start_date,
            starts_at=datetime.time(9, 0),
            ends_at=datetime.time(12, 0),
        )

        ref = RefereeFactory(tournament=tournament)
        RefereeLeagueEligibilityFactory(referee=ref, league=league)
        RefereeAvailabilityFactory(
            referee=ref,
            starts_at=day_start - datetime.timedelta(hours=1),
            ends_at=day_start + datetime.timedelta(hours=5),
        )
        return tournament, league, stage, venue, ref, day_start

    def test_teams_not_resolved(self):
        _, league, stage, _venue, _ref, _day_start = self._setup_minimal()
        team = TeamFactory(league=league)
        match = MatchFactory(
            stage=stage,
            sequence=1,
            home_team=team,
            away_team=None,  # placeholder
            home_placeholder="",
            away_placeholder="Winner of QF1",
            scheduled_start=None,
            venue=None,
        )
        report = scheduling.autoplace_stage(stage)
        assert report.placed_count == 0
        assert len(report.unplaced) == 1
        u = report.unplaced[0]
        assert u.match == match
        assert u.reason == scheduling.UnplacedReason.TEAMS_NOT_RESOLVED
        assert u.detail == {}

    def test_no_valid_slot_when_window_too_short(self):
        tournament, league, stage, _venue, _ref, _ds = self._setup_minimal()
        # Override: swap the 3-hour window for a 10-minute one.
        from soccer.models import VenueAvailability

        VenueAvailability.objects.filter(venue__tournament=tournament).delete()
        VenueAvailabilityFactory(
            venue=_venue,
            date=tournament.start_date,
            starts_at=datetime.time(9, 0),
            ends_at=datetime.time(9, 10),
        )
        team_a = TeamFactory(league=league)
        team_b = TeamFactory(league=league)
        MatchFactory(
            stage=stage,
            sequence=1,
            home_team=team_a,
            away_team=team_b,
            scheduled_start=None,
            venue=None,
            duration=datetime.timedelta(minutes=25),
        )
        report = scheduling.autoplace_stage(stage)
        assert report.placed_count == 0
        assert report.unplaced[0].reason == scheduling.UnplacedReason.NO_VALID_SLOT
        assert report.unplaced[0].detail == {}

    def test_insufficient_referees(self):
        _tournament, league, stage, venue, ref, _day_start = self._setup_minimal()
        # Remove the ref's league eligibility so no refs are eligible.
        ref.league_eligibilities.all().delete()
        team_a = TeamFactory(league=league)
        team_b = TeamFactory(league=league)
        match = MatchFactory(
            stage=stage,
            sequence=1,
            home_team=team_a,
            away_team=team_b,
            scheduled_start=None,
            venue=None,
            duration=datetime.timedelta(minutes=25),
        )
        report = scheduling.autoplace_stage(stage)
        assert report.placed_count == 0
        u = report.unplaced[0]
        assert u.reason == scheduling.UnplacedReason.INSUFFICIENT_REFEREES
        assert u.detail["available"] == 0
        assert u.detail["required"] == 1
        assert u.detail["attempted_venue_id"] == venue.id
        assert u.detail["attempted_venue_name"] == venue.name
        assert "attempted_start_iso" in u.detail
        # InsufficientRefereesDetail TypedDict schema: exactly these five keys.
        assert set(u.detail.keys()) == {
            "available",
            "required",
            "attempted_start_iso",
            "attempted_venue_id",
            "attempted_venue_name",
        }
        # Match was NOT persisted at the attempted slot.
        match.refresh_from_db()
        assert match.scheduled_start is None
        assert match.venue is None


@pytest.mark.django_db
class TestAutoplaceSlotSweep:
    def test_sweeps_past_team_blocker_to_find_later_slot(self):
        """Regression for codex finding #1: earliest slot on venue
        conflicts with one team's other match, but a later slot in the
        same window is free. Match must be placed at the later slot."""
        import zoneinfo

        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage_a = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        stage_b = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN, order=2)
        from soccer.models import SoccerStageConfig

        SoccerStageConfig.objects.create(stage=stage_a, rr_legs=1)
        SoccerStageConfig.objects.create(stage=stage_b, rr_legs=1)

        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(tournament.start_date, datetime.time(9, 0), tzinfo=tz)

        venue = CoreVenueFactory(tournament=tournament)
        VenueAvailabilityFactory(
            venue=venue,
            date=tournament.start_date,
            starts_at=datetime.time(9, 0),
            ends_at=datetime.time(12, 0),
        )
        ref = RefereeFactory(tournament=tournament)
        RefereeLeagueEligibilityFactory(referee=ref, league=league)
        RefereeAvailabilityFactory(
            referee=ref,
            starts_at=day_start - datetime.timedelta(hours=1),
            ends_at=day_start + datetime.timedelta(hours=5),
        )
        team_a = TeamFactory(league=league)
        team_b = TeamFactory(league=league)
        team_c = TeamFactory(league=league)

        # Pre-existing scheduled match in stage_a that ties up team_a at 9:00-9:25.
        other_venue = CoreVenueFactory(tournament=tournament)
        MatchFactory(
            stage=stage_a,
            sequence=1,
            home_team=team_a,
            away_team=team_b,
            scheduled_start=day_start,
            duration=datetime.timedelta(minutes=25),
            venue=other_venue,
        )

        # The match we want to place in stage_b uses team_a at 9:00;
        # must sweep past team_a's 9:00-9:25 to 9:25.
        new_match = MatchFactory(
            stage=stage_b,
            sequence=1,
            home_team=team_a,
            away_team=team_c,
            scheduled_start=None,
            venue=None,
            duration=datetime.timedelta(minutes=25),
        )

        report = scheduling.autoplace_stage(stage_b)
        assert report.placed_count == 1
        new_match.refresh_from_db()
        assert new_match.scheduled_start == day_start + datetime.timedelta(minutes=25)
        assert new_match.venue == venue


@pytest.mark.django_db
class TestAutoplaceVenueLeagueFilter:
    def _minimal_setup(self, venue_leagues_list):
        import zoneinfo

        tournament = TournamentFactory()
        league_a = LeagueFactory(tournament=tournament, name="A", abbrev="A")
        league_b = LeagueFactory(tournament=tournament, name="B", abbrev="B")
        stage = StageFactory(league=league_a, stage_type=STAGE_TYPE_ROUND_ROBIN)
        from soccer.models import SoccerStageConfig

        SoccerStageConfig.objects.create(stage=stage, rr_legs=1)

        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(tournament.start_date, datetime.time(9, 0), tzinfo=tz)
        venue = CoreVenueFactory(tournament=tournament)
        if venue_leagues_list is not None:
            venue.leagues.set(venue_leagues_list)
        VenueAvailabilityFactory(
            venue=venue,
            date=tournament.start_date,
            starts_at=datetime.time(9, 0),
            ends_at=datetime.time(12, 0),
        )
        ref = RefereeFactory(tournament=tournament)
        RefereeLeagueEligibilityFactory(referee=ref, league=league_a)
        RefereeAvailabilityFactory(
            referee=ref,
            starts_at=day_start - datetime.timedelta(hours=1),
            ends_at=day_start + datetime.timedelta(hours=5),
        )
        team_a = TeamFactory(league=league_a)
        team_b = TeamFactory(league=league_a)
        match = MatchFactory(
            stage=stage,
            sequence=1,
            home_team=team_a,
            away_team=team_b,
            scheduled_start=None,
            venue=None,
            duration=datetime.timedelta(minutes=25),
        )
        return stage, venue, league_a, league_b, match

    def test_empty_venue_leagues_is_universal(self):
        stage, venue, _a, _b, match = self._minimal_setup(venue_leagues_list=[])
        report = scheduling.autoplace_stage(stage)
        assert report.placed_count == 1
        match.refresh_from_db()
        assert match.venue == venue

    def test_non_empty_venue_leagues_excludes_wrong_league(self):
        stage, venue, _a, league_b, _match = self._minimal_setup(venue_leagues_list=None)
        # venue_leagues_list=None means we do our own setup below.
        # Add constraint: venue accepts only league B, but match is in A.
        venue.leagues.set([league_b])
        report = scheduling.autoplace_stage(stage)
        assert report.placed_count == 0
        assert report.unplaced[0].reason == scheduling.UnplacedReason.NO_VALID_SLOT


@pytest.mark.django_db
class TestAutoplaceBreakAndByes:
    def test_break_between_matches_respected(self):
        import zoneinfo

        tournament = TournamentFactory()
        tournament.schedule_template.break_between_matches = datetime.timedelta(minutes=15)
        tournament.schedule_template.save()
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        from soccer.models import SoccerStageConfig

        SoccerStageConfig.objects.create(stage=stage, rr_legs=1)

        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(tournament.start_date, datetime.time(9, 0), tzinfo=tz)

        venue = CoreVenueFactory(tournament=tournament)
        VenueAvailabilityFactory(
            venue=venue,
            date=tournament.start_date,
            starts_at=datetime.time(9, 0),
            ends_at=datetime.time(12, 0),
        )
        ref = RefereeFactory(tournament=tournament)
        RefereeLeagueEligibilityFactory(referee=ref, league=league)
        RefereeAvailabilityFactory(
            referee=ref,
            starts_at=day_start - datetime.timedelta(hours=1),
            ends_at=day_start + datetime.timedelta(hours=5),
        )

        # Four disjoint teams so the only constraint between m1 and m2
        # is the venue break, not team overlap.
        teams = [TeamFactory(league=league) for _ in range(4)]
        m1 = MatchFactory(
            stage=stage,
            sequence=1,
            home_team=teams[0],
            away_team=teams[1],
            scheduled_start=None,
            venue=None,
            duration=datetime.timedelta(minutes=25),
        )
        m2 = MatchFactory(
            stage=stage,
            sequence=2,
            home_team=teams[2],
            away_team=teams[3],
            scheduled_start=None,
            venue=None,
            duration=datetime.timedelta(minutes=25),
        )

        report = scheduling.autoplace_stage(stage)
        assert report.placed_count == 2

        m1.refresh_from_db()
        m2.refresh_from_db()
        # m1 at 9:00-9:25 on venue; m2 should start no earlier than
        # 9:25 + 15 min break = 9:40.
        assert m1.scheduled_start == day_start
        assert m2.scheduled_start >= day_start + datetime.timedelta(minutes=40)

    def test_byes_are_silently_skipped(self):
        import zoneinfo

        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        from soccer.models import SoccerStageConfig

        SoccerStageConfig.objects.create(stage=stage, rr_legs=1)

        venue = CoreVenueFactory(tournament=tournament)
        VenueAvailabilityFactory(
            venue=venue,
            date=tournament.start_date,
            starts_at=datetime.time(9, 0),
            ends_at=datetime.time(12, 0),
        )
        ref = RefereeFactory(tournament=tournament)
        RefereeLeagueEligibilityFactory(referee=ref, league=league)
        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(tournament.start_date, datetime.time(9, 0), tzinfo=tz)
        RefereeAvailabilityFactory(
            referee=ref,
            starts_at=day_start - datetime.timedelta(hours=1),
            ends_at=day_start + datetime.timedelta(hours=5),
        )

        team = TeamFactory(league=league)
        # A bye: home_team set, away_team None, is_bye=True, auto-completed.
        bye = MatchFactory(
            stage=stage,
            sequence=1,
            home_team=team,
            away_team=None,
            is_bye=True,
        )
        bye.refresh_from_db()
        assert bye.status == "completed"  # auto-filled

        report = scheduling.autoplace_stage(stage)
        # Bye is not in the pending list (status=completed); no entry at all.
        assert report.placed_count == 0
        assert report.unplaced == []


@pytest.mark.django_db
class TestAutoplaceResetMode:
    def _make_terminal_match(self, stage, status, *, when, venue, refs=()):
        """Create a match pre-populated into a terminal state with venue
        + scheduled_start. Used to verify reset preserves terminal rows."""
        tournament = stage.league.tournament
        league = stage.league
        team_home = TeamFactory(league=league)
        team_away = TeamFactory(league=league)

        match = MatchFactory(
            stage=stage,
            home_team=team_home,
            away_team=team_away,
            scheduled_start=when,
            venue=venue,
            duration=datetime.timedelta(minutes=25),
        )
        # Drive into the terminal state.
        if status == "completed":
            match.status = "completed"
            match.home_goals = 3
            match.away_goals = 1
            match.reported_by_id = None
            # reported_by is required for completed; factory-adjacent.
            from core.tests.factories import UserFactory

            match.reported_by = UserFactory()
            match.reported_at = dj_timezone.now()
            match.save()
        elif status == "forfeited":
            match.status = "forfeited"
            match.home_goals = 0
            match.away_goals = 0
            match.home_points = tournament.points_win
            match.away_points = 0
            from core.tests.factories import UserFactory

            match.reported_by = UserFactory()
            match.reported_at = dj_timezone.now()
            match.save()
        elif status == "cancelled":
            match.status = "cancelled"
            match.save()
        elif status == "withdrawn_forfeit":
            match.status = "withdrawn_forfeit"
            match.home_goals = 0
            match.away_goals = 0
            match.home_points = tournament.points_win
            match.away_points = 0
            from core.tests.factories import UserFactory

            match.reported_by = UserFactory()
            match.reported_at = dj_timezone.now()
            match.save()
        return match

    def test_reset_clears_scheduled_match_state_and_refs(self):
        import zoneinfo

        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        from soccer.models import SoccerStageConfig

        SoccerStageConfig.objects.create(stage=stage, rr_legs=1)

        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(tournament.start_date, datetime.time(9, 0), tzinfo=tz)

        venue = CoreVenueFactory(tournament=tournament)
        VenueAvailabilityFactory(
            venue=venue,
            date=tournament.start_date,
            starts_at=datetime.time(9, 0),
            ends_at=datetime.time(12, 0),
        )
        ref = RefereeFactory(tournament=tournament)
        RefereeLeagueEligibilityFactory(referee=ref, league=league)
        RefereeAvailabilityFactory(
            referee=ref,
            starts_at=day_start - datetime.timedelta(hours=1),
            ends_at=day_start + datetime.timedelta(hours=5),
        )
        t_a = TeamFactory(league=league)
        t_b = TeamFactory(league=league)
        # Pre-scheduled match with ref assigned.
        from soccer.tests.factories import MatchRefereeFactory

        match = MatchFactory(
            stage=stage,
            sequence=1,
            home_team=t_a,
            away_team=t_b,
            scheduled_start=day_start,
            venue=venue,
            duration=datetime.timedelta(minutes=25),
        )
        MatchRefereeFactory(match=match, referee=ref)

        # Now reset: should clear scheduled_start/venue AND remove
        # MatchReferee rows, then re-place.
        report = scheduling.autoplace_stage(stage, mode="reset")
        assert report.placed_count == 1
        match.refresh_from_db()
        # Re-placed — same slot is valid, so same slot.
        assert match.scheduled_start is not None
        assert match.venue is not None
        assert MatchReferee.objects.filter(match=match).count() == 1

    @pytest.mark.parametrize(
        "terminal_status",
        [
            "completed",
            "forfeited",
            "cancelled",
            "withdrawn_forfeit",
        ],
    )
    def test_reset_preserves_terminal_matches(self, terminal_status):
        import zoneinfo

        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        from soccer.models import SoccerStageConfig

        SoccerStageConfig.objects.create(stage=stage, rr_legs=1)

        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(tournament.start_date, datetime.time(9, 0), tzinfo=tz)
        venue = CoreVenueFactory(tournament=tournament)
        VenueAvailabilityFactory(
            venue=venue,
            date=tournament.start_date,
            starts_at=datetime.time(9, 0),
            ends_at=datetime.time(12, 0),
        )

        terminal = self._make_terminal_match(
            stage,
            terminal_status,
            when=day_start,
            venue=venue,
        )
        original_start = terminal.scheduled_start
        original_venue_id = terminal.venue_id

        scheduling.autoplace_stage(stage, mode="reset")
        terminal.refresh_from_db()
        assert terminal.scheduled_start == original_start
        assert terminal.venue_id == original_venue_id
        assert terminal.status == terminal_status


@pytest.mark.django_db
class TestAutoplaceAuditAndTransaction:
    def _runnable_stage_with_one_placeable_match(self):
        import zoneinfo

        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        from soccer.models import SoccerStageConfig

        SoccerStageConfig.objects.create(stage=stage, rr_legs=1)

        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(tournament.start_date, datetime.time(9, 0), tzinfo=tz)

        venue = CoreVenueFactory(tournament=tournament)
        VenueAvailabilityFactory(
            venue=venue,
            date=tournament.start_date,
            starts_at=datetime.time(9, 0),
            ends_at=datetime.time(12, 0),
        )
        ref = RefereeFactory(tournament=tournament)
        RefereeLeagueEligibilityFactory(referee=ref, league=league)
        RefereeAvailabilityFactory(
            referee=ref,
            starts_at=day_start - datetime.timedelta(hours=1),
            ends_at=day_start + datetime.timedelta(hours=5),
        )
        t_a = TeamFactory(league=league)
        t_b = TeamFactory(league=league)
        match = MatchFactory(
            stage=stage,
            sequence=1,
            home_team=t_a,
            away_team=t_b,
            scheduled_start=None,
            venue=None,
            duration=datetime.timedelta(minutes=25),
        )
        return stage, match

    def test_actor_attribution_on_match_audit_entries(self):
        from core.tests.factories import UserFactory

        actor = UserFactory()
        stage, match = self._runnable_stage_with_one_placeable_match()
        scheduling.autoplace_stage(stage, actor=actor)

        entries = LogEntry.objects.filter(
            content_type__app_label="soccer",
            content_type__model="match",
            object_id=match.pk,
            action=LogEntry.Action.UPDATE,
        ).order_by("-timestamp")
        assert entries.exists()
        assert entries.first().actor_id == actor.id

    def test_no_actor_leaves_auditlog_entries_without_actor(self):
        stage, match = self._runnable_stage_with_one_placeable_match()
        scheduling.autoplace_stage(stage, actor=None)
        entries = LogEntry.objects.filter(
            content_type__app_label="soccer",
            content_type__model="match",
            object_id=match.pk,
            action=LogEntry.Action.UPDATE,
        )
        assert entries.exists()
        assert entries.first().actor_id is None


@pytest.mark.django_db(transaction=True)
class TestAutoplaceTransactionRollback:
    def test_exception_rolls_back_all_writes(self, monkeypatch):
        """If _place_match raises partway through, no partial writes
        should persist. Covers the transaction.atomic wrapping."""
        import zoneinfo

        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        from soccer.models import SoccerStageConfig

        SoccerStageConfig.objects.create(stage=stage, rr_legs=1)
        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(tournament.start_date, datetime.time(9, 0), tzinfo=tz)
        venue = CoreVenueFactory(tournament=tournament)
        VenueAvailabilityFactory(
            venue=venue,
            date=tournament.start_date,
            starts_at=datetime.time(9, 0),
            ends_at=datetime.time(12, 0),
        )
        ref = RefereeFactory(tournament=tournament)
        RefereeLeagueEligibilityFactory(referee=ref, league=league)
        RefereeAvailabilityFactory(
            referee=ref,
            starts_at=day_start - datetime.timedelta(hours=1),
            ends_at=day_start + datetime.timedelta(hours=5),
        )
        teams = [TeamFactory(league=league) for _ in range(3)]
        m1 = MatchFactory(
            stage=stage,
            sequence=1,
            home_team=teams[0],
            away_team=teams[1],
            scheduled_start=None,
            venue=None,
            duration=datetime.timedelta(minutes=25),
        )
        m2 = MatchFactory(
            stage=stage,
            sequence=2,
            home_team=teams[1],
            away_team=teams[2],
            scheduled_start=None,
            venue=None,
            duration=datetime.timedelta(minutes=25),
        )

        # Monkey-patch _place_match to raise on the 2nd call.
        call_counter = {"n": 0}
        real_place = scheduling._place_match

        def flaky_place(*args, **kwargs):
            call_counter["n"] += 1
            if call_counter["n"] == 2:
                raise RuntimeError("simulated failure on second match")
            real_place(*args, **kwargs)

        monkeypatch.setattr(scheduling, "_place_match", flaky_place)

        with pytest.raises(RuntimeError, match="simulated failure"):
            scheduling.autoplace_stage(stage)

        # Neither match should be persisted: the transaction rolled back.
        m1.refresh_from_db()
        m2.refresh_from_db()
        assert m1.scheduled_start is None
        assert m2.scheduled_start is None


@pytest.mark.django_db
class TestRefereeSelection:
    def _setup_two_refs_and_match(self):
        import zoneinfo

        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        from soccer.models import SoccerStageConfig

        SoccerStageConfig.objects.create(stage=stage, rr_legs=1)

        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(tournament.start_date, datetime.time(9, 0), tzinfo=tz)

        venue = CoreVenueFactory(tournament=tournament)
        VenueAvailabilityFactory(
            venue=venue,
            date=tournament.start_date,
            starts_at=datetime.time(9, 0),
            ends_at=datetime.time(12, 0),
        )
        refs = []
        for i in range(2):
            ref = RefereeFactory(tournament=tournament, last_name=f"Z{i}")
            RefereeLeagueEligibilityFactory(referee=ref, league=league)
            RefereeAvailabilityFactory(
                referee=ref,
                starts_at=day_start - datetime.timedelta(hours=1),
                ends_at=day_start + datetime.timedelta(hours=5),
            )
            refs.append(ref)
        t_a = TeamFactory(league=league)
        t_b = TeamFactory(league=league)
        match = MatchFactory(
            stage=stage,
            sequence=1,
            home_team=t_a,
            away_team=t_b,
            scheduled_start=None,
            venue=None,
            duration=datetime.timedelta(minutes=25),
        )
        return stage, match, refs

    def test_n_equals_2_assigns_main_then_assistant(self):
        stage, match, _refs = self._setup_two_refs_and_match()
        report = scheduling.autoplace_stage(stage, n_referees_per_match=2)
        assert report.placed_count == 1
        assignments = MatchReferee.objects.filter(match=match).order_by("assigned_at")
        roles = list(assignments.values_list("role", flat=True))
        assert roles == ["main", "assistant"]

    def test_load_balancing_prefers_lower_match_count(self):
        """Two eligible refs: one already has a prior match, the other
        doesn't. The scheduler must pick the un-booked one."""
        import zoneinfo

        stage, match, refs = self._setup_two_refs_and_match()
        tournament = stage.league.tournament
        league = stage.league
        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(tournament.start_date, datetime.time(9, 0), tzinfo=tz)

        # Give refs[0] an existing match at a non-overlapping time (so
        # it's still eligible) but with a prior ref assignment on it.
        other_venue = CoreVenueFactory(tournament=tournament)
        VenueAvailabilityFactory(
            venue=other_venue,
            date=tournament.start_date,
            starts_at=datetime.time(13, 0),
            ends_at=datetime.time(14, 0),
        )
        other_stage = StageFactory(league=league, order=2, stage_type=STAGE_TYPE_ROUND_ROBIN)
        from soccer.models import SoccerStageConfig

        SoccerStageConfig.objects.create(stage=other_stage, rr_legs=1)
        prior_match = MatchFactory(
            stage=other_stage,
            sequence=1,
            home_team=match.home_team,
            away_team=TeamFactory(league=league),
            scheduled_start=day_start.replace(hour=13),
            venue=other_venue,
            duration=datetime.timedelta(minutes=25),
        )
        from soccer.tests.factories import MatchRefereeFactory

        MatchRefereeFactory(match=prior_match, referee=refs[0])

        report = scheduling.autoplace_stage(stage, n_referees_per_match=1)
        assert report.placed_count == 1
        picked = MatchReferee.objects.get(match=match).referee
        assert picked == refs[1]  # the un-booked one


@pytest.mark.django_db
class TestMatchRefereeBulkCreateIntegrity:
    """Spec §6.1: our eligibility filter covers every branch that
    MatchReferee.clean would check. Pins the pre-check ↔ clean()
    agreement — if the scheduler writes a row that clean() would
    reject, this test fails."""

    def test_every_created_match_referee_passes_full_clean(self):
        import zoneinfo

        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        from soccer.models import SoccerStageConfig

        SoccerStageConfig.objects.create(stage=stage, rr_legs=1)

        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(tournament.start_date, datetime.time(9, 0), tzinfo=tz)

        venues = [CoreVenueFactory(tournament=tournament) for _ in range(2)]
        for v in venues:
            VenueAvailabilityFactory(
                venue=v,
                date=tournament.start_date,
                starts_at=datetime.time(9, 0),
                ends_at=datetime.time(12, 0),
            )
        refs = []
        for _ in range(3):
            ref = RefereeFactory(tournament=tournament)
            RefereeLeagueEligibilityFactory(referee=ref, league=league)
            RefereeAvailabilityFactory(
                referee=ref,
                starts_at=day_start - datetime.timedelta(hours=1),
                ends_at=day_start + datetime.timedelta(hours=5),
            )
            refs.append(ref)

        teams = [TeamFactory(league=league) for _ in range(4)]
        for i, (h, a) in enumerate([(0, 1), (0, 2), (1, 2), (2, 3)]):
            MatchFactory(
                stage=stage,
                sequence=i + 1,
                home_team=teams[h],
                away_team=teams[a],
                scheduled_start=None,
                venue=None,
                duration=datetime.timedelta(minutes=25),
            )

        report = scheduling.autoplace_stage(stage, n_referees_per_match=2)
        assert report.placed_count > 0

        all_created = MatchReferee.objects.filter(match__stage=stage)
        assert all_created.exists()
        for mr in all_created:
            mr.full_clean()  # raises if any branch rejects


@pytest.mark.django_db
class TestAutoplaceReRunSemantics:
    def _runnable_setup(self, n_matches=2):
        import zoneinfo

        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        from soccer.models import SoccerStageConfig

        SoccerStageConfig.objects.create(stage=stage, rr_legs=1)
        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(tournament.start_date, datetime.time(9, 0), tzinfo=tz)

        venue = CoreVenueFactory(tournament=tournament)
        VenueAvailabilityFactory(
            venue=venue,
            date=tournament.start_date,
            starts_at=datetime.time(9, 0),
            ends_at=datetime.time(12, 0),
        )
        ref = RefereeFactory(tournament=tournament)
        RefereeLeagueEligibilityFactory(referee=ref, league=league)
        RefereeAvailabilityFactory(
            referee=ref,
            starts_at=day_start - datetime.timedelta(hours=1),
            ends_at=day_start + datetime.timedelta(hours=5),
        )
        teams = [TeamFactory(league=league) for _ in range(n_matches + 1)]
        matches = []
        for i in range(n_matches):
            m = MatchFactory(
                stage=stage,
                sequence=i + 1,
                home_team=teams[i],
                away_team=teams[i + 1],
                scheduled_start=None,
                venue=None,
                duration=datetime.timedelta(minutes=25),
            )
            matches.append(m)
        return stage, matches, ref, day_start

    def test_fill_mode_is_idempotent(self):
        from soccer.models import Match as SoccerMatch

        stage, matches, _ref, _ds = self._runnable_setup()
        scheduling.autoplace_stage(stage, mode="fill")
        snapshot = [
            (m.pk, m.scheduled_start, m.venue_id)
            for m in [SoccerMatch.objects.get(pk=x.pk) for x in matches]
        ]

        second = scheduling.autoplace_stage(stage, mode="fill")
        assert second.placed_count == 0  # nothing left unscheduled
        after = [
            (m.pk, m.scheduled_start, m.venue_id)
            for m in [SoccerMatch.objects.get(pk=x.pk) for x in matches]
        ]
        assert snapshot == after

    def test_post_fix_rerun_places_previously_unplaced_without_disturbing_others(self):
        """First run: only one ref, only one window, three matches —
        one gets placed with a ref, two are unplaced
        (INSUFFICIENT_REFEREES after sequence 1 takes the ref slot).
        Add a second ref; re-run in fill mode; previously-placed match
        is untouched; unplaced ones get placed."""
        import zoneinfo

        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        from soccer.models import SoccerStageConfig

        SoccerStageConfig.objects.create(stage=stage, rr_legs=1)
        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(tournament.start_date, datetime.time(9, 0), tzinfo=tz)

        venue = CoreVenueFactory(tournament=tournament)
        VenueAvailabilityFactory(
            venue=venue,
            date=tournament.start_date,
            starts_at=datetime.time(9, 0),
            ends_at=datetime.time(12, 0),
        )
        # Only ONE ref whose window just barely covers the first match.
        ref1 = RefereeFactory(tournament=tournament, last_name="A")
        RefereeLeagueEligibilityFactory(referee=ref1, league=league)
        RefereeAvailabilityFactory(
            referee=ref1,
            starts_at=day_start,
            ends_at=day_start + datetime.timedelta(minutes=25),
        )
        teams = [TeamFactory(league=league) for _ in range(3)]
        m1 = MatchFactory(
            stage=stage,
            sequence=1,
            home_team=teams[0],
            away_team=teams[1],
            scheduled_start=None,
            venue=None,
            duration=datetime.timedelta(minutes=25),
        )
        m2 = MatchFactory(
            stage=stage,
            sequence=2,
            home_team=teams[0],
            away_team=teams[2],
            scheduled_start=None,
            venue=None,
            duration=datetime.timedelta(minutes=25),
        )

        scheduling.autoplace_stage(stage)
        m1.refresh_from_db()
        m2.refresh_from_db()
        assert m1.scheduled_start is not None
        assert m2.scheduled_start is None  # unplaced

        placed_start = m1.scheduled_start
        placed_venue = m1.venue_id

        # Add another ref with a wide window.
        ref2 = RefereeFactory(tournament=tournament, last_name="B")
        RefereeLeagueEligibilityFactory(referee=ref2, league=league)
        RefereeAvailabilityFactory(
            referee=ref2,
            starts_at=day_start,
            ends_at=day_start + datetime.timedelta(hours=5),
        )

        scheduling.autoplace_stage(stage, mode="fill")
        m1.refresh_from_db()
        m2.refresh_from_db()
        # m1 untouched.
        assert m1.scheduled_start == placed_start
        assert m1.venue_id == placed_venue
        # m2 placed.
        assert m2.scheduled_start is not None

    def test_placeholder_resolution_progress(self):
        """SE round-1 has both teams resolved; round-2 has placeholders.
        First autoplace run: round 1 placed, round 2 TEAMS_NOT_RESOLVED.
        Resolve placeholders; fill-mode re-run places round 2."""
        import zoneinfo

        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league, stage_type="single_elim")
        from soccer.models import SoccerStageConfig

        SoccerStageConfig.objects.create(stage=stage, se_bracket_size=4)
        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(tournament.start_date, datetime.time(9, 0), tzinfo=tz)
        venue = CoreVenueFactory(tournament=tournament)
        VenueAvailabilityFactory(
            venue=venue,
            date=tournament.start_date,
            starts_at=datetime.time(9, 0),
            ends_at=datetime.time(12, 0),
        )
        ref = RefereeFactory(tournament=tournament)
        RefereeLeagueEligibilityFactory(referee=ref, league=league)
        RefereeAvailabilityFactory(
            referee=ref,
            starts_at=day_start - datetime.timedelta(hours=1),
            ends_at=day_start + datetime.timedelta(hours=5),
        )
        teams = [TeamFactory(league=league) for _ in range(4)]
        # Round 1: both teams set.
        MatchFactory(
            stage=stage,
            sequence=1,
            home_team=teams[0],
            away_team=teams[1],
            scheduled_start=None,
            venue=None,
            duration=datetime.timedelta(minutes=25),
        )
        MatchFactory(
            stage=stage,
            sequence=2,
            home_team=teams[2],
            away_team=teams[3],
            scheduled_start=None,
            venue=None,
            duration=datetime.timedelta(minutes=25),
        )
        # Round 2 (final): placeholders.
        final = MatchFactory(
            stage=stage,
            sequence=3,
            home_team=None,
            away_team=None,
            home_placeholder="Winner of Match 1",
            away_placeholder="Winner of Match 2",
            scheduled_start=None,
            venue=None,
            duration=datetime.timedelta(minutes=25),
        )

        report1 = scheduling.autoplace_stage(stage)
        assert report1.placed_count == 2
        unplaced_reasons = [u.reason for u in report1.unplaced]
        assert unplaced_reasons == [scheduling.UnplacedReason.TEAMS_NOT_RESOLVED]

        # Resolve placeholders.
        final.home_team = teams[0]
        final.away_team = teams[2]
        final.home_placeholder = ""
        final.away_placeholder = ""
        final.save()

        report2 = scheduling.autoplace_stage(stage, mode="fill")
        assert report2.placed_count == 1
        final.refresh_from_db()
        assert final.scheduled_start is not None


@pytest.mark.django_db
class TestAutoplaceCrossStageRefOccupancy:
    def test_ref_busy_on_other_stage_at_time_T_is_excluded_at_time_T(self):
        """A ref already assigned to stage A's match at 9:00-9:25 must
        not be offered for stage B's 9:00 match. The scheduler picks a
        different free ref instead. Pins that _build_preload's
        ref_occupancy correctly spans all stages in the tournament."""
        import zoneinfo

        from soccer.tests.factories import MatchRefereeFactory

        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage_a = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        stage_b = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN, order=2)
        from soccer.models import SoccerStageConfig

        SoccerStageConfig.objects.create(stage=stage_a, rr_legs=1)
        SoccerStageConfig.objects.create(stage=stage_b, rr_legs=1)

        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(tournament.start_date, datetime.time(9, 0), tzinfo=tz)

        # Two venues so stage_b can place at 9:00 even while stage_a
        # holds v1 at 9:00-9:25.
        v1 = CoreVenueFactory(tournament=tournament, name="Field 1")
        v2 = CoreVenueFactory(tournament=tournament, name="Field 2")
        for v in (v1, v2):
            VenueAvailabilityFactory(
                venue=v,
                date=tournament.start_date,
                starts_at=datetime.time(9, 0),
                ends_at=datetime.time(12, 0),
            )

        # Two refs. refs[0] will be busy at 9:00 (assigned to stage_a).
        # refs[1] is free.
        ref_busy = RefereeFactory(tournament=tournament, last_name="Busy")
        ref_free = RefereeFactory(tournament=tournament, last_name="Free")
        for ref in (ref_busy, ref_free):
            RefereeLeagueEligibilityFactory(referee=ref, league=league)
            RefereeAvailabilityFactory(
                referee=ref,
                starts_at=day_start - datetime.timedelta(hours=1),
                ends_at=day_start + datetime.timedelta(hours=5),
            )

        teams = [TeamFactory(league=league) for _ in range(4)]

        # Pre-existing stage_a match at 9:00 on v1, with ref_busy assigned.
        m_a = MatchFactory(
            stage=stage_a,
            sequence=1,
            home_team=teams[0],
            away_team=teams[1],
            scheduled_start=day_start,
            venue=v1,
            duration=datetime.timedelta(minutes=25),
        )
        MatchRefereeFactory(match=m_a, referee=ref_busy)

        # stage_b match unplaced.
        m_b = MatchFactory(
            stage=stage_b,
            sequence=1,
            home_team=teams[2],
            away_team=teams[3],
            scheduled_start=None,
            venue=None,
            duration=datetime.timedelta(minutes=25),
        )

        report = scheduling.autoplace_stage(stage_b, n_referees_per_match=1)

        # m_b should be placed at 9:00 on v2 (earliest candidate).
        assert report.placed_count == 1
        m_b.refresh_from_db()
        assert m_b.scheduled_start == day_start
        assert m_b.venue == v2

        # And the picked ref must be ref_free, NOT ref_busy — because
        # ref_busy was already assigned to m_a at the same interval.
        picked = MatchReferee.objects.get(match=m_b).referee
        assert picked == ref_free


@pytest.mark.django_db
class TestAutoplacePreconditionErrors:
    def test_missing_schedule_template_raises_value_error(self):
        from core.models import Stage

        stage = StageFactory(stage_type=STAGE_TYPE_ROUND_ROBIN)
        # Remove the auto-created template.
        from soccer.models import ScheduleTemplate

        ScheduleTemplate.objects.filter(tournament=stage.league.tournament).delete()
        # Reload stage so the cached OneToOne reverse accessor is cleared.
        stage = Stage.objects.select_related("league__tournament").get(pk=stage.pk)
        with pytest.raises(ValueError, match="no ScheduleTemplate"):
            scheduling.autoplace_stage(stage)

    def test_invalid_timezone_raises_value_error(self):
        stage = StageFactory(stage_type=STAGE_TYPE_ROUND_ROBIN)
        t = stage.league.tournament
        t.timezone = "Not/A/Real_Zone"
        t.save(update_fields=["timezone"])
        with pytest.raises(ValueError, match="invalid timezone"):
            scheduling.autoplace_stage(stage)


class TestVenueCheckParity:
    """Pin that _earliest_valid_start's venue arithmetic agrees with
    check_venue_slot's. Regression for codex review finding that the
    two sites could drift silently."""

    @pytest.mark.parametrize(
        "start,occupancy,break_minutes,expected_ok",
        [
            # No occupancy: always OK.
            (_dt(9), [], 5, True),
            # Before any blocker with room: OK.
            (_dt(9), [(_dt(10), _dt(10, 25))], 5, True),
            # Inside blocker: not OK.
            (_dt(10, 10), [(_dt(10), _dt(10, 25))], 5, False),
            # Exact break boundary after blocker: OK.
            (_dt(10, 30), [(_dt(10), _dt(10, 25))], 5, True),
            # One minute too soon: not OK.
            (_dt(10, 29), [(_dt(10), _dt(10, 25))], 5, False),
            # End collides with later blocker: not OK.
            (_dt(9, 40), [(_dt(10), _dt(10, 25))], 5, False),
            # End just misses later blocker with break: OK.
            (_dt(9, 30), [(_dt(10), _dt(10, 25))], 5, True),
        ],
    )
    def test_earliest_valid_start_and_check_venue_slot_agree(
        self, start, occupancy, break_minutes, expected_ok
    ):
        duration = datetime.timedelta(minutes=25)
        brk = datetime.timedelta(minutes=break_minutes)
        window = (_dt(9), _dt(12))

        # check_venue_slot verdict at this exact start:
        result = scheduling.check_venue_slot(
            match_duration=duration,
            match_league_id=1,
            venue_league_ids=[],
            start=start,
            availability_windows=[window],
            venue_occupancy=occupancy,
            break_between_matches=brk,
        )
        assert result.ok is expected_ok

        # If check_venue_slot says OK at this start, then _earliest_valid_start
        # (sweeping from the same start with only this start's blockers) must
        # return exactly this start. If not OK, sweep returns something else
        # (either later or None).
        sweep = scheduling._earliest_valid_start(
            window_start=start,
            window_end=window[1],
            duration=duration,
            venue_occupancy_in_window=occupancy,
            team_occupancy_combined=[],
            break_between_matches=brk,
        )
        if expected_ok:
            assert sweep == start, f"check_venue_slot OK but sweep gave {sweep} not {start}"
        else:
            assert sweep != start, f"check_venue_slot NOT OK but sweep gave {sweep} == {start}"


@pytest.mark.django_db
class TestAutoplaceEdgeCases:
    def _empty_stage(self):
        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        from soccer.models import SoccerStageConfig

        SoccerStageConfig.objects.create(stage=stage, rr_legs=1)
        return stage

    def test_zero_pending_matches_returns_empty_report(self):
        stage = self._empty_stage()
        report = scheduling.autoplace_stage(stage)
        assert report.placed_count == 0
        assert report.unplaced == []

    def test_zero_venues_marks_every_match_no_valid_slot(self):
        stage = self._empty_stage()
        league = stage.league
        team_a = TeamFactory(league=league)
        team_b = TeamFactory(league=league)
        # Only a referee is created — no venue at all.
        ref = RefereeFactory(tournament=stage.league.tournament)
        RefereeLeagueEligibilityFactory(referee=ref, league=league)
        tz = zoneinfo.ZoneInfo(stage.league.tournament.timezone)
        day_start = datetime.datetime.combine(
            stage.league.tournament.start_date, datetime.time(9, 0), tzinfo=tz
        )
        RefereeAvailabilityFactory(
            referee=ref,
            starts_at=day_start,
            ends_at=day_start + datetime.timedelta(hours=5),
        )
        MatchFactory(
            stage=stage,
            sequence=1,
            home_team=team_a,
            away_team=team_b,
            scheduled_start=None,
            venue=None,
            duration=datetime.timedelta(minutes=25),
        )
        report = scheduling.autoplace_stage(stage)
        assert report.placed_count == 0
        assert len(report.unplaced) == 1
        assert report.unplaced[0].reason == scheduling.UnplacedReason.NO_VALID_SLOT

    def test_zero_referees_marks_every_match_insufficient_referees(self):
        stage = self._empty_stage()
        league = stage.league
        tournament = stage.league.tournament
        venue = CoreVenueFactory(tournament=tournament)
        VenueAvailabilityFactory(
            venue=venue,
            date=tournament.start_date,
            starts_at=datetime.time(9, 0),
            ends_at=datetime.time(12, 0),
        )
        team_a = TeamFactory(league=league)
        team_b = TeamFactory(league=league)
        MatchFactory(
            stage=stage,
            sequence=1,
            home_team=team_a,
            away_team=team_b,
            scheduled_start=None,
            venue=None,
            duration=datetime.timedelta(minutes=25),
        )
        report = scheduling.autoplace_stage(stage)
        assert report.placed_count == 0
        assert report.unplaced[0].reason == scheduling.UnplacedReason.INSUFFICIENT_REFEREES
        assert report.unplaced[0].detail["available"] == 0

    def test_venue_with_multiple_leagues_accepts_match_league(self):
        tournament = TournamentFactory()
        league_a = LeagueFactory(tournament=tournament, name="A", abbrev="A")
        league_b = LeagueFactory(tournament=tournament, name="B", abbrev="B")
        league_c = LeagueFactory(tournament=tournament, name="C", abbrev="C")
        stage = StageFactory(league=league_b, stage_type=STAGE_TYPE_ROUND_ROBIN)
        from soccer.models import SoccerStageConfig

        SoccerStageConfig.objects.create(stage=stage, rr_legs=1)

        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(tournament.start_date, datetime.time(9, 0), tzinfo=tz)
        venue = CoreVenueFactory(tournament=tournament)
        # Venue hosts A, B, C (three leagues). Match is in league B.
        venue.leagues.set([league_a, league_b, league_c])
        VenueAvailabilityFactory(
            venue=venue,
            date=tournament.start_date,
            starts_at=datetime.time(9, 0),
            ends_at=datetime.time(12, 0),
        )
        ref = RefereeFactory(tournament=tournament)
        RefereeLeagueEligibilityFactory(referee=ref, league=league_b)
        RefereeAvailabilityFactory(
            referee=ref,
            starts_at=day_start - datetime.timedelta(hours=1),
            ends_at=day_start + datetime.timedelta(hours=5),
        )
        team_1 = TeamFactory(league=league_b)
        team_2 = TeamFactory(league=league_b)
        match = MatchFactory(
            stage=stage,
            sequence=1,
            home_team=team_1,
            away_team=team_2,
            scheduled_start=None,
            venue=None,
            duration=datetime.timedelta(minutes=25),
        )
        report = scheduling.autoplace_stage(stage)
        assert report.placed_count == 1
        match.refresh_from_db()
        assert match.venue == venue


@pytest.mark.django_db
class TestAutoplaceNonUTCTimezone:
    def test_europe_bratislava_tournament_rounds_trip_correctly(self):
        """Tournament in Europe/Bratislava (UTC+1 winter, UTC+2 summer).
        Ensure VenueAvailability 9:00 local is honoured as the match
        start, not shifted by the zone offset in storage."""
        tournament = TournamentFactory(timezone="Europe/Bratislava")
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        from soccer.models import SoccerStageConfig

        SoccerStageConfig.objects.create(stage=stage, rr_legs=1)

        tz = zoneinfo.ZoneInfo("Europe/Bratislava")
        # Pin date to avoid DST edge cases — May 1 is safely inside
        # Bratislava's CEST (UTC+2) period and far from transitions.
        tournament.start_date = datetime.date(2026, 5, 1)
        tournament.end_date = datetime.date(2026, 5, 3)
        tournament.save()

        venue = CoreVenueFactory(tournament=tournament)
        VenueAvailabilityFactory(
            venue=venue,
            date=tournament.start_date,
            starts_at=datetime.time(9, 0),
            ends_at=datetime.time(12, 0),
        )
        ref = RefereeFactory(tournament=tournament)
        RefereeLeagueEligibilityFactory(referee=ref, league=league)
        expected_start = datetime.datetime(2026, 5, 1, 9, 0, tzinfo=tz)
        RefereeAvailabilityFactory(
            referee=ref,
            starts_at=expected_start - datetime.timedelta(hours=1),
            ends_at=expected_start + datetime.timedelta(hours=5),
        )
        team_a = TeamFactory(league=league)
        team_b = TeamFactory(league=league)
        match = MatchFactory(
            stage=stage,
            sequence=1,
            home_team=team_a,
            away_team=team_b,
            scheduled_start=None,
            venue=None,
            duration=datetime.timedelta(minutes=25),
        )
        report = scheduling.autoplace_stage(stage)
        assert report.placed_count == 1
        match.refresh_from_db()
        # The match start must be exactly 9:00 Bratislava local.
        assert match.scheduled_start.astimezone(tz) == expected_start
