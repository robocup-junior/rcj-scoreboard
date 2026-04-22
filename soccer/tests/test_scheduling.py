"""Tests for soccer.scheduling (#26).

See docs/superpowers/specs/2026-04-22-auto-placement-design.md.
"""

import datetime
import zoneinfo

import pytest
from django.core.exceptions import ValidationError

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
        assert "attempted_start_iso" in u.detail
        # Match was NOT persisted at the attempted slot.
        match.refresh_from_db()
        assert match.scheduled_start is None
        assert match.venue is None
