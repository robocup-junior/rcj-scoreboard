"""Tests for soccer.scheduling (#26).

See docs/superpowers/specs/2026-04-22-auto-placement-design.md.
"""

import datetime
import zoneinfo

import pytest
from django.core.exceptions import ValidationError

from core.tests.factories import LeagueFactory, StageFactory, TournamentFactory
from soccer import scheduling
from soccer.models import MatchReferee
from soccer.tests.factories import (
    MatchFactory,
    RefereeAvailabilityFactory,
    RefereeFactory,
    RefereeLeagueEligibilityFactory,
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
