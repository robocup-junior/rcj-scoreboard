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

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


@pytest.fixture(autouse=True)
def _public_base(settings):
    settings.PUBLIC_BASE_URL = "https://scoreboard.example.test"


CASES = ("stale", "current", "unlinked", "blank_account", "inactive")
IS_REFEREE = {
    "stale": False,
    "current": True,
    "unlinked": True,
    "blank_account": True,
    "inactive": False,
}


def _welcomes():
    """One welcome mail per referee address state, all in one tournament."""
    tournament = TournamentFactory()
    NotificationSettings.objects.create(tournament=tournament, enabled=True)
    LeagueFactory(tournament=tournament, league_type="soccer")
    rescue_team = TeamFactory(league=LeagueFactory(tournament=tournament, league_type="rescue"))
    worlds = {}
    for case in CASES:
        old = f"old-{case}@example.test"
        account = None if case == "unlinked" else UserFactory(email=old)
        referee = RefereeFactory(
            tournament=tournament,
            person__email=old,
            person__user=account,
            active=case != "inactive",
        )
        if case in ("stale", "current", "blank_account"):
            account.email = "" if case == "blank_account" else f"current-{case}@example.test"
            account.save(update_fields=["email"])
            referee.person.refresh_from_db()
            assert referee.person.email == old
        email = f"current-{case}@example.test" if case == "current" else old
        if case == "current":
            account.email = email
            account.save(update_fields=["email"])
        rescue_team.contacts.create(email=email, kind="mentor")
        optin, _ = optins.record_optin(tournament, email, source="host")
        delivery = optins.queue_welcome(optin, force=True)
        assert delivery is not None
        worlds[case] = SimpleNamespace(
            tournament=tournament,
            team=rescue_team,
            referee=referee,
            email=email,
            optin=optin,
            delivery=delivery,
        )
    return worlds


def test_the_welcome_referee_grant_follows_the_current_delivery_address(client):
    worlds = _welcomes()
    for case, world in worlds.items():
        current = audience(world.tournament)[world.email]
        assert current.team_ids == {world.team.pk}, case
        assert bool(current.referee_ids) is IS_REFEREE[case], case
        assert world.delivery.for_referee is IS_REFEREE[case], case
        assert world.delivery.payload["recipient_sports"] == {"rescue": True}, case

    # A stale referee address does not grant another sport's welcome to its committee.
    world = worlds["stale"]
    assert outbox.drain().sent == len(CASES)
    world.delivery.refresh_from_db()
    assert world.optin.manage_token in world.delivery.plain_body
    for role, surface in (
        ("soccer.committee", "outgoing"),
        ("soccer.committee", "detail"),
        ("rescue.committee", "outgoing"),
        ("host", "detail"),
    ):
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
        where = (role, surface)
        if role == "soccer.committee":
            assert response.status_code == (404 if surface == "detail" else 200), where
            assert world.email.encode() not in response.content, where
            assert world.optin.manage_token.encode() not in response.content, where
        else:
            assert response.status_code == 200 and world.email.encode() in response.content, where
            if surface == "detail":
                assert world.optin.manage_token.encode() in response.content, where
