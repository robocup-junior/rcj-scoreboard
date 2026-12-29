"""A calendar link has a language, and keeps it until someone chooses another."""

import re
from datetime import UTC, datetime, time

import pytest
from django.core.cache import cache
from django.test import Client
from django.urls import reverse

from core.models import Stage
from core.tests.factories import LeagueFactory, StageFactory, TeamFactory, UserFactory
from core.tests.ical_team_referee_helpers import feed
from soccer.tests.factories import MatchFactory, MatchRefereeFactory, RefereeFactory

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _fresh_cache():
    cache.clear()


@pytest.fixture
def match(tournament):
    league = LeagueFactory(tournament=tournament, abbrev="SIR")
    return MatchFactory(
        stage=StageFactory(league=league, status=Stage.Status.OPEN),
        home_team=TeamFactory(league=league, name="Mine"),
        away_team=None,
        away_placeholder="Winner of SIR#2:SF1",
        scheduled_start=datetime.combine(tournament.start_date, time(10), UTC),
    )


def entries(link):
    response, events = feed(link)
    name = re.search(r"X-WR-CALNAME:(.*)", response.content.decode())[1].strip()
    return name, [str(e["SUMMARY"]) for e in events]


def test_a_referee_chooses_the_language_of_their_calendar(tournament, match):
    user = UserFactory(language="de")
    MatchRefereeFactory(
        match=match, referee=RefereeFactory(tournament=tournament, person__user=user)
    )
    client = Client()
    client.force_login(user)
    where = {"slug": tournament.slug}
    action = reverse("tournament:my_matches_calendar", kwargs=where)
    client.post(action, {"action": "create"})
    link = tournament.calendar_export_links.get()
    # A new link starts in the language of the account.
    assert link.language == "de"
    page = client.get(reverse("tournament:my_matches", kwargs=where)).content.decode()
    assert 'value="de" lang="de" aria-pressed="true"' in page

    client.post(action, {"action": "language", "language": "en"})
    name, summaries = entries(link)
    assert name.endswith("- My schedule")
    assert summaries == ["Referee (Main): Mine v Winner SF1 (SIR)"]

    client.post(action, {"action": "language", "language": "xx"})
    link.refresh_from_db()
    assert link.language == "en"
