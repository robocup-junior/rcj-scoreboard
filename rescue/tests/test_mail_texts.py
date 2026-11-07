"""P-M14: saved texts, compose by purpose, the confirm preview and the derived "sent"."""

import json

import pytest
from django.core import mail
from django.urls import reverse

from core.mail_models import MailTemplate, OutboundEmail
from core.mail_texts import ensure_mail_texts
from core.models import TournamentMembership
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory, UserFactory
from rescue.materials import ensure_soccer_materials

pytestmark = pytest.mark.django_db


@pytest.fixture
def tournament():
    return TournamentFactory()


@pytest.fixture
def league(tournament):
    league = LeagueFactory(tournament=tournament, abbrev="SOC", league_type="soccer")
    ensure_soccer_materials(league)
    return league


@pytest.fixture
def host(client, tournament):
    user = UserFactory()
    TournamentMembership.objects.create(user=user, tournament=tournament, role="host")
    client.force_login(user)
    return user


def _team(league, name):
    team = TeamFactory(league=league, name=name)
    team.contacts.create(email=f"{name.lower()}@example.test", kind="mentor")
    return team


def _hub(tournament):
    return reverse("materials:hub", kwargs={"slug": tournament.slug})


def _texts(tournament):
    return reverse("materials:mail_texts", kwargs={"slug": tournament.slug})


def _compose(tournament):
    return reverse("tournament:mail_compose", kwargs={"slug": tournament.slug})


def test_ensure_mail_texts_creates_one_row_per_purpose_once(tournament):
    texts = ensure_mail_texts(tournament)
    assert set(texts) == {"handin_link", "handin_reminder"}
    ensure_mail_texts(tournament)
    assert MailTemplate.objects.filter(tournament=tournament).exclude(purpose="").count() == 2


def test_the_first_mail_texts_visit_creates_the_texts_and_shows_a_preview(
    client, tournament, league, host
):
    _team(league, "Alpha")
    html = client.get(_texts(tournament)).content.decode()
    assert MailTemplate.objects.filter(tournament=tournament).exclude(purpose="").count() == 2
    assert "Message texts" in html and "Document link" in html and "Hi Alpha" in html


def test_a_saved_text_is_edited_and_sanitized(client, tournament, league, host):
    client.get(_texts(tournament))
    client.post(
        _texts(tournament),
        {
            "purpose": "handin_link",
            "subject": "Links for ${tournament_name}",
            "html_body": "<p>Go <script>x()</script>${portal_url}</p>",
        },
    )
    text = MailTemplate.objects.get(tournament=tournament, purpose="handin_link")
    assert text.subject == "Links for ${tournament_name}" and "<script>" not in text.html_body


def test_a_send_by_purpose_records_one_typed_row_per_team_and_the_hub_derives_sent(
    client, tournament, league, host
):
    alpha, beta = _team(league, "Alpha"), _team(league, "Beta")
    url = _compose(tournament)
    response = client.get(url, {"purpose": "handin_link", "league": league.pk})
    form = response.context["form"]
    data = {
        "subject": form.initial["subject"],
        "html_body": form.initial["html_body"],
        "teams": [alpha.pk, beta.pk],
        "purpose": "handin_link",
    }
    confirm = client.post(url, data)
    assert "As Alpha would receive it" in confirm.content.decode()  # the sample
    data["confirm_recipients"] = confirm.context["recipient_count"]
    assert client.post(url, data).status_code == 302
    rows = OutboundEmail.objects.filter(kind="handin_link")
    assert {r.team_id for r in rows} == {alpha.pk, beta.pk} and len(mail.outbox) == 2
    html = client.get(_hub(tournament)).content.decode()
    assert "to 2 teams" in html and "added since" not in html
    gamma = _team(league, "Gamma")
    html = client.get(_hub(tournament)).content.decode()
    assert "1 added since" in html and "Send to the 1 new team" in html
    assert f"teams={gamma.pk}" in html
    again = client.get(url, {"purpose": "handin_link", "league": league.pk, "teams": [gamma.pk]})
    sections = json.loads(again.context["rule_json"])["audience"]["sections"]
    assert sections[0]["teams"] == [gamma.pk] and sections[0]["leagues"] == [league.pk]


def test_the_template_list_marks_saved_texts(client, tournament, league, host):
    ensure_mail_texts(tournament)
    url = reverse("tournament:mail_template_list", kwargs={"slug": tournament.slug})
    assert "Saved text" in client.get(url).content.decode()
