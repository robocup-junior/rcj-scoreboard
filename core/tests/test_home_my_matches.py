"""Home page 'Your upcoming matches' section (cross-tournament)."""

import datetime
import zoneinfo

import pytest
from django.urls import reverse

from core.tests.factories import LeagueFactory, StageFactory, UserFactory, VenueFactory
from soccer.tests.factories import MatchFactory, MatchRefereeFactory, RefereeFactory

pytestmark = pytest.mark.django_db

TZ = zoneinfo.ZoneInfo("UTC")


def _home():
    return reverse("core:home")


def _match_in(tournament, scheduled_start):
    """Build a scheduled Match inside the given tournament."""
    league = LeagueFactory(tournament=tournament)
    stage = StageFactory(league=league)
    return MatchFactory(stage=stage, scheduled_start=scheduled_start)


def test_section_hidden_for_user_without_referee_records(client):
    client.force_login(UserFactory())
    resp = client.get(_home())
    assert b"Your upcoming matches" not in resp.content


def test_section_shows_upcoming_across_tournaments(client):
    user = UserFactory()
    ref_a = RefereeFactory(user=user)
    ref_b = RefereeFactory(user=user)  # different tournament
    MatchRefereeFactory(
        referee=ref_a,
        match=_match_in(ref_a.tournament, datetime.datetime(2027, 2, 1, 9, tzinfo=TZ)),
    )
    MatchRefereeFactory(
        referee=ref_b,
        match=_match_in(ref_b.tournament, datetime.datetime(2027, 1, 1, 9, tzinfo=TZ)),
    )
    client.force_login(user)
    resp = client.get(_home())
    assert resp.status_code == 200
    assert b"Your upcoming matches" in resp.content

    # Verify both tournaments appear in the rendered content
    content = resp.content.decode("utf-8")
    assert ref_a.tournament.name in content
    assert ref_b.tournament.name in content

    # Verify earlier match (Jan 1) appears before later match (Feb 1)
    # using rendered datetime strings as ordering markers
    earlier_marker = "2027-01-01 09:00"
    later_marker = "2027-02-01 09:00"
    assert content.index(earlier_marker) < content.index(later_marker)


def test_section_hidden_when_referee_but_no_upcoming(client):
    user = UserFactory()
    RefereeFactory(user=user)  # linked, but no assignments
    client.force_login(user)
    resp = client.get(_home())
    assert b"Your upcoming matches" not in resp.content


def test_section_shows_venue_short_name(client):
    """The Venue column renders the match venue's short_name."""
    user = UserFactory()
    ref = RefereeFactory(user=user)
    venue = VenueFactory(tournament=ref.tournament)

    # Build the match with a venue inline (the shared ``_match_in`` helper
    # leaves ``venue`` null), keeping venue and stage in the same tournament.
    league = LeagueFactory(tournament=ref.tournament)
    stage = StageFactory(league=league)
    match = MatchFactory(
        stage=stage,
        scheduled_start=datetime.datetime(2027, 5, 1, 9, tzinfo=TZ),
        venue=venue,
    )
    MatchRefereeFactory(referee=ref, match=match)

    client.force_login(user)
    resp = client.get(_home())

    assert resp.status_code == 200
    assert b"Your upcoming matches" in resp.content
    content = resp.content.decode("utf-8")
    # The derived short_name (e.g. "F03") is specific enough that its only
    # source in the rendered page is the Venue column for this match.
    assert venue.short_name in content
