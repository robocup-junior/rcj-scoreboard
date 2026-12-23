"""``templates/403.html`` and the signed-in account in the top bar (#243)."""

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import MailTemplate
from core.tests.factories import UserFactory
from soccer.tests.factories import MatchFactory, MatchRefereeFactory, RefereeFactory
from tests.helpers import get_home, make_caller

pytestmark = pytest.mark.django_db

SCOPE = ", its region admins and site admins."
TOURNAMENT_ADVICE = "ask an organizer of the tournament"
REGION_ADVICE = "ask a site admin to make your account a region admin"


def test_the_403_page_and_the_top_bar_name_the_account_the_missing_role_and_the_way_back(
    client, tournament, league, public_tournament, stage, system_mail_templates
):
    # Names the account and the role needed, suggests asking for one, links the way back.
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    scorer = make_caller("scorer", tournament)
    client.force_login(scorer)
    url = reverse("tournament:field_types", kwargs={"slug": tournament.slug})
    response = client.get(url)
    assert response.status_code == 403
    body = response.content.decode()
    assert f"This page is only for organizers of {tournament.name}{SCOPE}" in body
    assert f"signed in as <strong>{scorer.email}</strong>" in body
    assert reverse("tournament:dashboard", kwargs={"slug": tournament.slug}) in body
    assert TOURNAMENT_ADVICE in body
    # Result staff roles are named.
    client.force_login(make_caller("viewer", tournament))
    response = client.get(reverse("soccer:results_entry", kwargs={"slug": tournament.slug}))
    assert response.status_code == 403
    expected = "only for Soccer committee and organizers of "
    assert f"{expected}{tournament.name}{SCOPE}" in response.content.decode()
    # Non-admins asking to create a tournament go to the organizer request.
    response = client.get("/tournaments/new/")
    assert response.status_code == 302
    assert response["Location"] == reverse("core:organizer_request_create")
    # A site admin page points to a site admin.
    client.force_login(UserFactory())
    response = client.get(reverse("core:shortlink_list"))
    assert response.status_code == 403
    body = response.content.decode()
    assert "Only site admins can manage short links." in body
    assert "To get access, ask a site admin." in body
    assert TOURNAMENT_ADVICE not in body
    assert REGION_ADVICE not in body
    # A read-only system template skips the role advice.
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
    # The top bar names the signed-in account in full (CSS may truncate or hide it, so the title
    # names it too).
    host = make_caller("host", tournament)
    client.force_login(host)
    body = get_home(client).content.decode()
    assert f'<div class="topbar-account" title="{host.email}">' in body
    assert f'<span class="topbar-account-email">{host.email}</span>' in body
    # A linked referee sees their private tournament (#240), so the way back goes there.
    match = MatchFactory(stage=stage, scheduled_start=timezone.now() + datetime.timedelta(days=1))
    user = UserFactory()
    referee = RefereeFactory(tournament=stage.league.tournament, person__user=user)
    MatchRefereeFactory(match=match, referee=referee)
    client.force_login(user)
    url = reverse(
        "soccer:match_referee_assign",
        kwargs={"slug": stage.league.tournament.slug, "number": match.number},
    )
    response = client.post(url, {})
    assert response.status_code == 403
    assert "Back to the tournament" in response.content.decode()
