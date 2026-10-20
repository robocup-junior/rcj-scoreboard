"""``templates/403.html`` and the signed-in account in the top bar (#243)."""

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import MailTemplate
from core.tests.factories import UserFactory
from soccer.tests.factories import MatchFactory, MatchRefereeFactory, RefereeFactory
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db

SCOPE = ", its region admins and site admins."
TOURNAMENT_ADVICE = "ask a host of the tournament"
REGION_ADVICE = "ask a site admin to make your account a region admin"


def test_403_names_account_role_and_way_back(client, tournament, league):
    editor = make_caller("editor", tournament)
    client.force_login(editor)
    url = reverse("tournament:field_create", kwargs={"slug": tournament.slug, "abbrev": "IR"})
    response = client.get(url)
    assert response.status_code == 403
    body = response.content.decode()
    assert f"This page is only for hosts of {tournament.name}{SCOPE}" in body
    assert f"signed in as <strong>{editor.email}</strong>" in body
    assert reverse("tournament:dashboard", kwargs={"slug": tournament.slug}) in body


def test_403_outside_a_tournament_links_home(client, tournament):
    client.force_login(make_caller("viewer", tournament))
    response = client.get("/tournaments/new/")
    assert response.status_code == 403
    body = response.content.decode()
    assert "Only region admins and site admins can create tournaments." in body
    assert f'href="{reverse("core:home")}"' in body


def test_403_for_tournament_create_points_to_a_site_admin(client, tournament):
    client.force_login(make_caller("viewer", tournament))
    body = client.get("/tournaments/new/").content.decode()
    assert REGION_ADVICE in body
    assert TOURNAMENT_ADVICE not in body


def test_403_for_a_site_admin_page_points_to_a_site_admin(client):
    client.force_login(UserFactory())
    response = client.get(reverse("core:shortlink_list"))
    assert response.status_code == 403
    body = response.content.decode()
    assert "Only site admins can manage short links." in body
    assert "To get access, ask a site admin." in body
    assert TOURNAMENT_ADVICE not in body
    assert REGION_ADVICE not in body


def test_editor_role_is_named(client, public_tournament):
    client.force_login(make_caller("viewer", public_tournament))
    response = client.get(reverse("soccer:results_entry", kwargs={"slug": public_tournament.slug}))
    assert response.status_code == 403
    expected = "only for Soccer committee, Scorekeeper, editors and hosts of "
    assert f"{expected}{public_tournament.name}{SCOPE}" in response.content.decode()


def test_top_bar_names_the_signed_in_account(client, tournament):
    """The email is rendered in full; CSS may truncate or hide it, so the title names it too."""
    host = make_caller("host", tournament)
    client.force_login(host)
    body = client.get(reverse("core:home")).content.decode()
    assert f'<div class="topbar-account" title="{host.email}">' in body
    assert f'<span class="topbar-account-email">{host.email}</span>' in body


def test_403_for_assigned_referee_outside_private_tournament_links_home(client, stage):
    """The referee may open their match but not the dashboard, so the way back goes home."""
    match = MatchFactory(stage=stage, scheduled_start=timezone.now() + datetime.timedelta(days=1))
    user = UserFactory()
    referee = RefereeFactory(tournament=stage.league.tournament, user=user)
    MatchRefereeFactory(match=match, referee=referee)
    client.force_login(user)
    url = reverse(
        "soccer:match_referee_assign",
        kwargs={"slug": stage.league.tournament.slug, "code": match.code},
    )
    response = client.post(url, {})
    assert response.status_code == 403
    body = response.content.decode()
    assert "Back to the tournament" not in body
    assert f'href="{reverse("core:home")}"' in body


def test_403_for_a_missing_role_suggests_asking_for_one(client, tournament, league):
    client.force_login(make_caller("editor", tournament))
    url = reverse("tournament:field_create", kwargs={"slug": tournament.slug, "abbrev": "IR"})
    assert TOURNAMENT_ADVICE in client.get(url).content.decode()


def test_403_for_a_read_only_system_template_skips_role_advice(client, tournament):
    client.force_login(make_caller("host", tournament))
    template = MailTemplate.objects.filter(is_system=True).first()
    url = reverse(
        "tournament:mail_template_edit", kwargs={"slug": tournament.slug, "pk": template.pk}
    )
    response = client.get(url)
    assert response.status_code == 403
    body = response.content.decode()
    assert "System templates are read-only." in body
    assert TOURNAMENT_ADVICE not in body
    assert "ask a site admin" not in body
