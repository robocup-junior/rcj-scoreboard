"""Tests for core.autoplace_views (#55).

See docs/superpowers/specs/2026-04-25-autoplace-schedule-ui-design.md.
"""

import datetime
import zoneinfo

import pytest
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from core.tests.factories import (
    VenueFactory as CoreVenueFactory,
)
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    SoccerStageConfig,
)
from soccer.tests.factories import (
    MatchFactory,
    RefereeAvailabilityFactory,
    RefereeFactory,
    RefereeLeagueEligibilityFactory,
    VenueAvailabilityFactory,
)

pytestmark = pytest.mark.django_db


def _confirm_url(tournament, league, stage):
    return reverse(
        "tournament:stage_autoplace_confirm",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )


def _make_host(tournament):
    user = UserFactory()
    TournamentMembershipFactory(
        user=user, tournament=tournament, role=TournamentMembership.Role.HOST
    )
    return user


def _frozen_stage_with_matches(tournament, league):
    """Build a stage with frozen entries + one unplaced Match."""
    stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
    SoccerStageConfig.objects.create(stage=stage, rr_legs=1)
    teams = [TeamFactory(league=league) for _ in range(2)]
    # ``entered_at`` is auto_now_add so a wall-clock-now ``frozen_at``
    # races the insert; pick a future time so the gte-entered check
    # constraint passes deterministically.
    frozen_at = datetime.datetime.now(tz=datetime.UTC) + datetime.timedelta(seconds=5)
    for t in teams:
        StageEntryFactory(
            stage=stage,
            team=t,
            frozen_at=frozen_at,
        )
    MatchFactory(
        stage=stage,
        sequence=1,
        home_team=teams[0],
        away_team=teams[1],
        scheduled_start=None,
        venue=None,
        duration=datetime.timedelta(minutes=25),
    )
    return stage


class TestStageAutoplaceConfirmGet:
    def test_get_renders_confirm_page_for_host(self, client):
        tournament = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=tournament)
        stage = _frozen_stage_with_matches(tournament, league)

        venue = CoreVenueFactory(tournament=tournament, name="Field 1")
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

        client.force_login(_make_host(tournament))
        response = client.get(_confirm_url(tournament, league, stage))

        assert response.status_code == 200
        plan = response.context["plan"]
        assert plan.pending_match_count == 1
        assert plan.total_match_count == 1
        assert plan.eligible_referee_count == 1
        assert plan.venue_window_count == 1
        # No precondition is fail — but plan.can_run depends on the
        # dry-run wiring in Task 7. Without it, the view's `proposed_placed`
        # is empty; can_run still depends on preconditions only here.
        assert all(p.status != "fail" for p in plan.preconditions)

        # Predicted-schedule preview wired in Task 7: the single pending
        # match should appear in proposed_placed, with no unplaced rows.
        assert len(plan.proposed_placed) == 1
        assert plan.proposed_unplaced == []

        # `can_run` should be True: pending > 0 and no fail rows.
        assert plan.can_run is True

        # Precondition order is part of the contract — pin it.
        labels = [p.label for p in plan.preconditions]
        assert labels == [
            "Stage frozen",
            "Stage has matches",
            "Schedule template configured",
            "Auto-placement enabled",
            "Timezone valid",
            "Venue availability present",
            "Referee availability present",
        ]

        # Venue window math: a single 9:00-12:00 window → 3.0 hours.
        assert plan.venue_window_hours == pytest.approx(3.0)

        # Submit button rendered enabled (i.e., not 'disabled').
        # Use response.content to avoid coupling to the disabled-attribute
        # spelling — Django renders ``disabled`` as a bare attribute.
        body = response.content.decode()
        assert "Auto-place" in body
        assert "Cancel" in body
        # When can_run is True the disabled attribute should NOT appear
        # on the submit button. Search for the closest unique anchor.
        # The form action URL is unique to this page; use it as the cut
        # point and confirm `disabled` doesn't appear before the submit.
        # We don't pin exact whitespace; just check absence of the marker.
        from django.urls import reverse

        action = reverse(
            "tournament:stage_autoplace_confirm",
            kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
        )
        # Just sanity-check the form is present + Auto-place button is there.
        # Disabled-vs-not is best validated via plan.can_run (above).
        assert action in body


class TestStageAutoplaceConfirmPreconditions:
    """One test per precondition fail row, mirroring spec §6.1."""

    def test_unfrozen_stage_fails(self, client):
        tournament = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        SoccerStageConfig.objects.create(stage=stage, rr_legs=1)

        client.force_login(_make_host(tournament))
        response = client.get(_confirm_url(tournament, league, stage))

        plan = response.context["plan"]
        assert plan.can_run is False
        assert any(p.label == "Stage frozen" and p.status == "fail" for p in plan.preconditions)

    def test_stage_without_matches_fails(self, client):
        tournament = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
        SoccerStageConfig.objects.create(stage=stage, rr_legs=1)
        # Frozen entries but no matches.
        team = TeamFactory(league=league)
        StageEntryFactory(
            stage=stage,
            team=team,
            frozen_at=datetime.datetime.now(tz=datetime.UTC) + datetime.timedelta(seconds=5),
        )

        client.force_login(_make_host(tournament))
        response = client.get(_confirm_url(tournament, league, stage))

        plan = response.context["plan"]
        assert plan.can_run is False
        assert any(
            p.label == "Stage has matches" and p.status == "fail" for p in plan.preconditions
        )

    def test_autoplace_disabled_fails(self, client):
        tournament = TournamentFactory(is_public=True)
        tournament.schedule_template.autoplace_enabled = False
        tournament.schedule_template.save()
        league = LeagueFactory(tournament=tournament)
        stage = _frozen_stage_with_matches(tournament, league)

        client.force_login(_make_host(tournament))
        response = client.get(_confirm_url(tournament, league, stage))

        plan = response.context["plan"]
        assert plan.can_run is False
        assert any(
            p.label == "Auto-placement enabled" and p.status == "fail" for p in plan.preconditions
        )

    def test_no_venue_availability_fails(self, client):
        tournament = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=tournament)
        stage = _frozen_stage_with_matches(tournament, league)
        # Add ref availability but skip venue availability.
        ref = RefereeFactory(tournament=tournament)
        RefereeLeagueEligibilityFactory(referee=ref, league=league)
        tz = zoneinfo.ZoneInfo(tournament.timezone)
        day_start = datetime.datetime.combine(tournament.start_date, datetime.time(9, 0), tzinfo=tz)
        RefereeAvailabilityFactory(
            referee=ref,
            starts_at=day_start - datetime.timedelta(hours=1),
            ends_at=day_start + datetime.timedelta(hours=5),
        )

        client.force_login(_make_host(tournament))
        response = client.get(_confirm_url(tournament, league, stage))

        plan = response.context["plan"]
        assert plan.can_run is False
        assert any(
            p.label == "Venue availability present" and p.status == "fail"
            for p in plan.preconditions
        )

    def test_no_referee_availability_fails(self, client):
        tournament = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=tournament)
        stage = _frozen_stage_with_matches(tournament, league)
        venue = CoreVenueFactory(tournament=tournament, name="Field 1")
        VenueAvailabilityFactory(
            venue=venue,
            date=tournament.start_date,
            starts_at=datetime.time(9, 0),
            ends_at=datetime.time(12, 0),
        )
        # No refs; precondition should fail.

        client.force_login(_make_host(tournament))
        response = client.get(_confirm_url(tournament, league, stage))

        plan = response.context["plan"]
        assert plan.can_run is False
        assert any(
            p.label == "Referee availability present" and p.status == "fail"
            for p in plan.preconditions
        )

    def test_invalid_timezone_fails(self, client):
        tournament = TournamentFactory(is_public=True, timezone="Not/A/Real/Zone")
        league = LeagueFactory(tournament=tournament)
        stage = _frozen_stage_with_matches(tournament, league)

        client.force_login(_make_host(tournament))
        response = client.get(_confirm_url(tournament, league, stage))

        plan = response.context["plan"]
        assert plan.can_run is False
        assert any(p.label == "Timezone valid" and p.status == "fail" for p in plan.preconditions)


class TestStageAutoplaceConfirmPreview:
    """Dry-run preview: when all preconditions pass, the confirm page
    surfaces proposed_placed + proposed_unplaced rows."""

    def _setup_happy(self):
        tournament = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=tournament)
        stage = _frozen_stage_with_matches(tournament, league)

        venue = CoreVenueFactory(tournament=tournament, name="Field 1")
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
        return tournament, league, stage, venue, ref

    def test_preview_populated_for_happy_path(self, client):
        tournament, league, stage, _venue, ref = self._setup_happy()

        client.force_login(_make_host(tournament))
        response = client.get(_confirm_url(tournament, league, stage))

        plan = response.context["plan"]
        assert plan.can_run is True
        assert len(plan.proposed_placed) == 1
        row = plan.proposed_placed[0]
        assert row.venue_name == "Field 1"
        assert ref.last_name in row.referee_names
        assert plan.proposed_unplaced == []

    def test_preview_partial_unplaceable(self, client):
        """Match with placeholder teams ends up in proposed_unplaced."""
        tournament, league, stage, _, _ = self._setup_happy()

        # Add a second Match with home_team / away_team unresolved.
        MatchFactory(
            stage=stage,
            sequence=2,
            home_team=None,
            away_team=None,
            scheduled_start=None,
            venue=None,
            duration=datetime.timedelta(minutes=25),
        )

        client.force_login(_make_host(tournament))
        response = client.get(_confirm_url(tournament, league, stage))

        plan = response.context["plan"]
        assert plan.can_run is True
        assert len(plan.proposed_placed) == 1
        assert len(plan.proposed_unplaced) == 1
        unplaced = plan.proposed_unplaced[0]
        assert unplaced.reason_label == "Teams not yet resolved"

    def test_preview_skipped_when_preconditions_fail(self, client):
        """Dry-run not invoked when preconditions block the run —
        guards against burning DB round-trips on misconfigured stages."""
        tournament = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=tournament)
        stage = _frozen_stage_with_matches(tournament, league)
        # No venue availability → precondition fails.

        client.force_login(_make_host(tournament))
        response = client.get(_confirm_url(tournament, league, stage))

        plan = response.context["plan"]
        assert plan.can_run is False
        assert plan.proposed_placed == []
        assert plan.proposed_unplaced == []
