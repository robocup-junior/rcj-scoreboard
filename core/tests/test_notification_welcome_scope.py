"""Welcome-mail grants follow the referee's current delivery address."""

from types import SimpleNamespace

import pytest
from django.urls import reverse

from core.models import NotificationSettings
from core.notifications import optin as optins
from core.notifications import outbox
from core.notifications.audience import audience
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory, UserFactory
from soccer.tests.factories import RefereeFactory
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _public_base(settings):
    settings.PUBLIC_BASE_URL = "https://scoreboard.example.test"


def _welcome(case):
    tournament = TournamentFactory()
    NotificationSettings.objects.create(tournament=tournament, enabled=True)
    LeagueFactory(tournament=tournament, league_type="soccer")
    rescue_team = TeamFactory(league=LeagueFactory(tournament=tournament, league_type="rescue"))
    account = None if case == "unlinked" else UserFactory(email="old@example.test")
    referee = RefereeFactory(
        tournament=tournament,
        person__email="old@example.test",
        person__user=account,
        active=case != "inactive",
    )
    if case in ("stale", "current", "blank_account"):
        account.email = "" if case == "blank_account" else "current@example.test"
        account.save(update_fields=["email"])
        referee.person.refresh_from_db()
        assert referee.person.email == "old@example.test"
    email = "current@example.test" if case == "current" else "old@example.test"
    rescue_team.contacts.create(email=email, kind="mentor")
    optin, _ = optins.record_optin(tournament, email, source="host")
    delivery = optins.queue_welcome(optin, force=True)
    assert delivery is not None
    return SimpleNamespace(
        tournament=tournament,
        team=rescue_team,
        referee=referee,
        email=email,
        optin=optin,
        delivery=delivery,
    )


@pytest.mark.parametrize(
    ("case", "is_referee"),
    [
        ("stale", False),
        ("current", True),
        ("unlinked", True),
        ("blank_account", True),
        ("inactive", False),
    ],
)
def test_welcome_referee_grant_matches_the_current_delivery_address(case, is_referee):
    world = _welcome(case)
    current = audience(world.tournament)[world.email]
    assert current.team_ids == {world.team.pk}
    assert bool(current.referee_ids) is is_referee

    assert world.delivery.for_referee is is_referee
    assert world.delivery.payload["recipient_sports"] == {"rescue": True}


# The soccer committee is the refused one, on both pages; the allowed roles on one page each.
@pytest.mark.parametrize(
    ("role", "surface"),
    [
        ("soccer.committee", "outgoing"),
        ("soccer.committee", "detail"),
        ("rescue.committee", "outgoing"),
        ("host", "detail"),
    ],
)
def test_stale_referee_address_does_not_grant_another_sports_welcome(client, role, surface):
    world = _welcome("stale")
    assert not audience(world.tournament)[world.email].referee_ids
    assert outbox.drain().sent == 1
    world.delivery.refresh_from_db()
    assert world.optin.manage_token in world.delivery.plain_body
    client.force_login(make_caller(role, world.tournament))
    if surface == "detail":
        url = reverse(
            "tournament:mail_detail",
            kwargs={"slug": world.tournament.slug, "pk": world.delivery.pk},
        )
        response = client.get(url)
    else:
        response = client.get(
            reverse("tournament:mail_outgoing", kwargs={"slug": world.tournament.slug}),
            {"type": "welcome"},
        )

    if role == "soccer.committee":
        assert response.status_code == (404 if surface == "detail" else 200)
        assert world.email.encode() not in response.content
        assert world.optin.manage_token.encode() not in response.content
    else:
        assert response.status_code == 200 and world.email.encode() in response.content
        if surface == "detail":
            assert world.optin.manage_token.encode() in response.content
