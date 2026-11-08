"""P-M14: saved texts, compose by purpose, the confirm preview and the derived "sent"."""

import json

import pytest
from django.core import mail
from django.urls import reverse

from core.mail_models import MailTemplate, OutboundEmail
from core.mail_texts import ensure_mail_texts
from core.tests.factories import LeagueFactory, TeamFactory
from documents.tests.factories import seed_standard

pytestmark = pytest.mark.django_db


@pytest.fixture
def league(tournament):
    league = LeagueFactory(tournament=tournament, abbrev="SOC", league_type="soccer")
    seed_standard(league)
    return league


def _team(league, name):
    team = TeamFactory(league=league, name=name)
    team.contacts.create(email=f"{name.lower()}@example.test", kind="mentor")
    return team


def _compose(tournament):
    return reverse("tournament:mail_compose", kwargs={"slug": tournament.slug})


def test_ensure_mail_texts_creates_one_row_per_purpose_once(tournament):
    texts = ensure_mail_texts(tournament)
    assert set(texts) == {"handin_link", "handin_reminder"}
    ensure_mail_texts(tournament)
    assert MailTemplate.objects.filter(tournament=tournament).exclude(purpose="").count() == 2


def test_the_mail_texts_page_is_gone(client, tournament, league, host):
    assert client.get(f"/{tournament.slug}/documents/mail-texts/").status_code == 404


def test_the_templates_page_writes_nothing_and_a_documents_tournament_lists_the_texts(
    client, tournament, host
):
    listing = reverse("tournament:mail_template_list", kwargs={"slug": tournament.slug})
    texts = MailTemplate.objects.filter(tournament=tournament).exclude(purpose="")
    assert client.get(listing).status_code == 200 and texts.count() == 0  # no write on GET
    league = LeagueFactory(tournament=tournament, abbrev="SOC", league_type="soccer")
    seed_standard(league)  # the first document creates the texts
    html = client.get(listing).content.decode()
    assert texts.count() == 2 and "Saved text" in html and "Hand-in link" in html
    edit = reverse(
        "tournament:mail_template_edit",
        kwargs={"slug": tournament.slug, "pk": texts.get(purpose="handin_link").pk},
    )
    assert client.get(edit).status_code == 200


def test_a_send_by_purpose_records_one_typed_row_per_team_and_the_hub_derives_sent(
    client, tournament, league, host, hub_url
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
    html = client.get(hub_url).content.decode()
    assert "to 2 teams" in html and "added since" not in html
    gamma = _team(league, "Gamma")
    html = client.get(hub_url).content.decode()
    assert "1 added since" in html and "Send to the 1 new team" in html
    assert f"teams={gamma.pk}" in html
    again = client.get(url, {"purpose": "handin_link", "league": league.pk, "teams": [gamma.pk]})
    sections = json.loads(again.context["rule_json"])["audience"]["sections"]
    assert sections[0]["teams"] == [gamma.pk] and sections[0]["leagues"] == [league.pk]


def test_the_template_list_marks_saved_texts(client, tournament, league, host):
    ensure_mail_texts(tournament)
    url = reverse("tournament:mail_template_list", kwargs={"slug": tournament.slug})
    assert "Saved text" in client.get(url).content.decode()


def test_the_status_page_mails_the_selected_teams_with_the_handin_text(
    client, tournament, league, host
):
    alpha = _team(league, "Alpha")
    seed_standard(league)
    page = reverse("documents:submissions", kwargs={"slug": tournament.slug})
    html = client.get(page).content.decode()
    assert 'name="purpose" value="handin_link"' in html
    assert (
        'name="purpose" value="handin_reminder"'
        in client.get(page, {"status": "missing"}).content.decode()
    )
    compose = client.get(_compose(tournament), {"purpose": "handin_reminder", "teams": [alpha.pk]})
    form = compose.context["form"]
    assert form.initial["purpose"] == "handin_reminder" and "Reminder" in form.initial["subject"]
    sections = json.loads(compose.context["rule_json"])["audience"]["sections"]
    assert sections[0]["teams"] == [alpha.pk]
