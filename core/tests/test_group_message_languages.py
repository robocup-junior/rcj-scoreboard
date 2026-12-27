"""A message to a group in several languages (Shape 63): each reader gets one, all of it."""

import datetime as dt

import pytest
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from core.mail.models import Mailing, OutboundEmail
from core.models import TeamContact, TournamentMembership
from core.notifications import outbox
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory, UserFactory
from documents.tests.factories import DocumentFactory

pytestmark = pytest.mark.django_db

DEADLINE = dt.datetime(2027, 3, 30, 12, 0, tzinfo=dt.UTC)


@pytest.fixture
def world(client, settings):
    from types import SimpleNamespace

    settings.PUBLIC_BASE_URL = "https://scores.example"
    t = TournamentFactory(timezone="Europe/Berlin", other_languages=["de"])
    league = LeagueFactory(tournament=t, abbrev="SE", league_type="soccer")
    DocumentFactory(league=league, name="Poster", default_deadline=DEADLINE)
    team = TeamFactory(league=league, name="Gap")
    for email in ("greta@x.test", "emma@x.test", "nobody@x.test"):
        TeamContact.objects.create(team=team, email=email, kind="mentor")
    UserFactory(email="Greta@x.test", language="de")
    UserFactory(email="emma@x.test", language="en")
    host = UserFactory()
    TournamentMembership.objects.create(user=host, tournament=t, role="host")
    client.force_login(host)
    url = reverse("tournament:mail_compose", kwargs={"slug": t.slug})
    return SimpleNamespace(t=t, team=team, c=client, url=url)


def _form(world, **extra):
    return {
        "subject": "Poster, please",
        "html_body": "<p>Hi ${team_name}, by ${deadline}: ${portal_url}</p>",
        "tr_de_subject": "Euer Poster fehlt",
        "tr_de_html_body": "<p>Hallo ${team_name}, bis ${deadline}: ${portal_url}</p>",
        "audience": [f"t:{world.team.pk}", "c:soccer:member", "c:soccer:mentor"],
        "handin": "any",
        "teams_shown": "1",
        "teams": [world.team.pk],
        "action": "send_now",
    } | extra


def _confirmed(world, data):
    page = world.c.post(world.url, data)
    assert page.status_code == 200, page
    data["confirm_recipients"] = page.context["recipient_count"]
    assert world.c.post(world.url, data).status_code == 302
    return page.content.decode()


def _sent():
    return {row.to_email: row for row in OutboundEmail.objects.all()}


def _check_languages(rows):
    german = rows["greta@x.test"]
    assert german.subject == "Euer Poster fehlt"
    assert "Hallo Gap, bis Di 30. M" in german.html_body and "Hallo Gap" in german.plain_body
    assert "/mail/c" in german.html_body and german.click_map
    for email in ("emma@x.test", "nobody@x.test"):
        assert rows[email].subject == "Poster, please"
        assert "Hi Gap, by Tue 30 Mar" in rows[email].html_body


def test_each_reader_gets_their_language_and_the_confirm_page_says_who(world):
    html = _confirmed(world, _form(world))
    assert "Deutsch (Du): 1" in html and "English: 2" in html
    assert "Hallo Gap, bis Di 30. M" in html and "Hi Gap, by Tue 30 Mar" in html
    _check_languages(_sent())
    assert len(mail.outbox) == 3


def test_a_scheduled_message_keeps_its_languages(world):
    when = (timezone.now() + dt.timedelta(days=1)).strftime("%Y-%m-%dT%H:%M")
    _confirmed(world, _form(world, action="send_rule", send_at_rule=when))
    assert not mail.outbox
    assert outbox.expand_due_mailings(timezone.now() + dt.timedelta(days=2)) == 3
    _check_languages(_sent())


def test_a_draft_whose_main_text_changed_goes_out_in_the_main_language(world):
    world.c.post(world.url, _form(world, action="save_draft", tr_de_html_body=""))
    draft = Mailing.objects.get()
    assert list(draft.translations["de"]) == ["subject"]  # a draft may be half translated
    world.c.post(world.url, _form(world, action="save_draft", draft=draft.pk))

    data = _form(world, draft=draft.pk, html_body="<p>It moved to Friday.</p>")
    html = _confirmed(world, data)
    assert "Deutsch (Du): 1" in html and "No current translation" in html
    german = _sent()["greta@x.test"]
    assert german.subject == "Poster, please" and "It moved to Friday." in german.html_body


def test_half_a_translation_is_refused_and_a_localhost_link_in_one_is_asked_about(world):
    refused = world.c.post(world.url, _form(world, tr_de_subject=""))
    assert refused.status_code == 400 and "or neither" in refused.content.decode()
    link = '<p><a href="http://localhost:8000/x">Hier</a></p>'
    asked = world.c.post(world.url, _form(world, tr_de_html_body=link))
    assert "This message links to localhost" in asked.content.decode()
    assert not OutboundEmail.objects.exists()


def test_a_translation_is_cleaned_and_a_tournament_with_one_language_has_none(world):
    script = "<p>Hallo<script>x</script></p>"
    world.c.post(world.url, _form(world, action="save_draft", tr_de_html_body=script))
    draft = Mailing.objects.get()
    assert "script" not in draft.translations["de"]["html_body"]["text"]

    world.t.other_languages = []
    world.t.save(update_fields=["other_languages"])
    assert "tr_de_subject" not in world.c.get(world.url).content.decode()
    # A page from before that still has the German text: not sent without it.
    old_page = _form(world)
    assert world.c.post(world.url, old_page).status_code == 400
    # One team and one language: sent without asking.
    data = {name: value for name, value in old_page.items() if not name.startswith("tr_")}
    assert world.c.post(world.url, data).status_code == 302
    assert {row.subject for row in _sent().values()} == {"Poster, please"}
