"""P-M14b: the template pool as two groups, and "Save as template…"."""

import pytest
from django.urls import reverse

from core.mail.models import MailTemplate
from core.mail.texts import ensure_mail_texts
from core.mail.views import template_groups
from core.models import TournamentMembership
from core.tests.factories import MailTemplateFactory, TournamentFactory, UserFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def tournament():
    return TournamentFactory()


@pytest.fixture
def host(client, tournament):
    user = UserFactory(first_name="Chris", last_name="Weber")
    TournamentMembership.objects.create(user=user, tournament=tournament, role="host")
    client.force_login(user)
    return user


def test_the_groups_are_the_apps_texts_and_the_others(tournament):
    ensure_mail_texts(tournament)
    own = MailTemplateFactory(tournament=tournament, name="Welcome desk", purpose="")
    system = MailTemplateFactory(tournament=None, name="Plain note", is_system=True, purpose="")
    other = MailTemplateFactory(tournament=TournamentFactory(), name="Not ours", purpose="")
    groups = {g["key"]: g["templates"] for g in template_groups(tournament)}
    assert [t.purpose for t in groups["app"]] == ["handin_reminder"]
    assert groups["other"][0] == own  # the tournament's own rows come before the built-in ones
    assert system in groups["other"]
    assert other not in [t for g in groups.values() for t in g]


def test_an_empty_group_is_left_out(tournament, system_mail_templates):
    # a fresh tournament has no per-purpose texts; only the seeded system rows (in "other")
    assert [g["key"] for g in template_groups(tournament)] == ["other"]


def test_the_list_page_shows_the_groups(client, tournament, host):
    ensure_mail_texts(tournament)
    MailTemplateFactory(tournament=tournament, name="Welcome desk", purpose="", created_by=host)
    MailTemplateFactory(tournament=None, name="Plain note", is_system=True, purpose="")
    html = client.get(
        reverse("tournament:mail_template_list", kwargs={"slug": tournament.slug})
    ).content.decode()
    for text in (
        "Message templates the app uses",
        "Other message templates",
        "Welcome desk",
        "Chris Weber",
    ):
        assert text in html
    assert html.index("Message templates the app uses") < html.index("Other message templates")
    assert "System templates" not in html and "Saved texts" not in html


def test_save_as_template_creates_a_row_owned_by_the_tournament(client, tournament, host):
    url = reverse("tournament:mail_template_save_as", kwargs={"slug": tournament.slug})
    response = client.post(
        url,
        {
            "name": "Poster nudge",
            "subject": "Poster, please",
            "html_body": "<p>Hi ${team_name}</p><script>x</script>",
        },
        headers={"Accept": "application/json"},
    )
    assert response.status_code == 201
    row = MailTemplate.objects.get(pk=response.json()["id"])
    assert row.tournament == tournament and not row.is_system and row.created_by == host
    assert row.purpose == "" and "<script>" not in row.html_body and "${team_name}" in row.html_body
    again = client.post(
        url,
        {"name": "Poster nudge", "subject": "S", "html_body": ""},
        headers={"Accept": "application/json"},
    )
    assert again.json()["name"] == "Poster nudge (2)"
    bad = client.post(url, {"name": "", "subject": "S"}, headers={"Accept": "application/json"})
    assert bad.status_code == 400


def test_system_rows_stay_read_only(client, tournament, host):
    system = MailTemplateFactory(tournament=None, name="Plain note", is_system=True, purpose="")
    url = reverse(
        "tournament:mail_template_edit", kwargs={"slug": tournament.slug, "pk": system.pk}
    )
    assert client.get(url).status_code == 403
    delete = reverse(
        "tournament:mail_template_delete", kwargs={"slug": tournament.slug, "pk": system.pk}
    )
    assert client.post(delete).status_code == 403
    assert MailTemplate.objects.filter(pk=system.pk).exists()
