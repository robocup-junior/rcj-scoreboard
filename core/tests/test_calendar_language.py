"""A calendar link has a language, and what the feed writes itself is in it."""

import re
from datetime import UTC, datetime, time

import pytest
from django.core import mail
from django.core.cache import cache
from django.test import Client
from django.urls import reverse

from core.enquiries.models import Enquiry
from core.enquiries.service import queue_reply
from core.ical import links
from core.models import Stage
from core.tests.factories import LeagueFactory, StageFactory, TeamFactory, UserFactory
from core.tests.ical_team_referee_helpers import contact_client, feed
from rescue.tests.factories import RescueRunFactory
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
    name, summaries = entries(link)
    assert name.endswith("- Mein Zeitplan")
    assert summaries == ["Schiedsrichter*in (Leitung): Mine gegen Sieger SF1 (SIR)"]
    page = client.get(reverse("tournament:my_matches", kwargs=where)).content.decode()
    assert 'value="de" lang="de" aria-pressed="true"' in page

    # The change shows at once, not after the minute the feed is kept.
    client.post(action, {"action": "language", "language": "en"})
    name, summaries = entries(link)
    assert name.endswith("- My schedule")
    assert summaries == ["Referee (Main): Mine v Winner SF1 (SIR)"]

    client.post(action, {"action": "language", "language": "xx"})
    link.refresh_from_db()
    assert link.language == "en"


def test_a_team_feed_and_a_link_without_a_language(tournament, match):
    team = match.home_team
    RescueRunFactory(stage__league__tournament=tournament)
    client, _user = contact_client(team)
    url = reverse("portal:calendar", kwargs={"slug": tournament.slug, "team_pk": team.pk})
    client.post(url, {"action": "create"})
    link = links.active_link(tournament, "team", team=team)
    assert link.language == ""
    assert entries(link)[1] == ["Soccer vs Winner SF1"]
    client.force_login(UserFactory(is_superuser=True))  # only an organizer changes a team's link
    client.post(url, {"action": "language", "language": "de"})
    assert entries(link)[1] == ["Soccer gegen Sieger SF1"]

    # The whole tournament's link follows its main language.
    whole = links.get_or_create_link(tournament, "event")[0]
    assert "Soccer: Mine v Winner SF1 (SIR)" in entries(whole)[1]
    tournament.main_language = "de"
    tournament.save()
    name, summaries = entries(whole)
    assert name.endswith("- Ganzes Turnier")
    assert "Soccer: Mine gegen Sieger SF1 (SIR)" in summaries


@pytest.mark.parametrize(
    ("account", "cookie", "subject"),
    [
        ("de", "", "Dein Anmeldelink für das RCJ Scoreboard"),
        ("", "de", "Dein Anmeldelink für das RCJ Scoreboard"),
        ("en", "de", "Your RCJ Scoreboard sign-in link"),
    ],
)
def test_the_sign_in_mail_is_in_the_language_of_the_account(client, account, cookie, subject):
    user = UserFactory(language=account)
    if cookie:
        client.cookies["django_language"] = cookie
    client.post(reverse("accounts:login"), {"email": user.email})
    assert [m.subject for m in mail.outbox] == [subject]


def test_the_line_under_an_answer_to_an_enquiry_is_in_the_askers_language(tournament):
    tournament.other_languages = ["de"]
    tournament.save()
    asker = UserFactory(language="de")
    enquiry = Enquiry.objects.create(tournament=tournament, from_email=asker.email, subject="Hallo")
    message = queue_reply(enquiry, None, "Ja.")
    assert "Bitte antworte nicht auf diese E-Mail." in message.outbound.plain_body
