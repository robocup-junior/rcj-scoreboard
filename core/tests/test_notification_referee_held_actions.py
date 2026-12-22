"""Held-action authority follows current ordinary recipient roles."""

import pytest
from django.core.cache import cache
from django.urls import reverse

from core.models import (
    NotificationOptIn,
    NotificationSettings,
    NotifiedItemState,
    OutboundEmail,
    TeamFollow,
)
from core.notifications import optin as optins
from core.tests.factories import LeagueFactory, UserFactory
from core.tests.notification_held_helpers import hold_a_change
from core.tests.notification_held_helpers import world as world
from soccer.tests.factories import MatchRefereeFactory, RefereeFactory
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db


def _referee(world, email):
    referee = RefereeFactory(
        tournament=world.tournament, person__email=email, person__user=None, active=True
    )
    assignment = MatchRefereeFactory(match=world.match, referee=referee)
    optins.record_optin(world.tournament, email, source="self")
    return referee, assignment


def _follower(world, email):
    """A contact who also follows the team publicly."""
    world.home.contacts.create(email=email, kind="mentor")
    optins.record_optin(world.tournament, email, source="host")
    url = reverse(
        "tournament:team_follow",
        kwargs={
            "slug": world.tournament.slug,
            "abbrev": world.league.abbrev,
            "team_pk": world.home.pk,
        },
    )
    assert world.client.post(url, {"email": email}).status_code == 302
    follow = TeamFollow.objects.get(email=email)
    assert world.client.post(reverse("core:notify_confirm", args=[follow.token])).status_code == 200


def test_held_actions_follow_the_current_roles_of_the_recipient(world):
    """One held change per recipient in one world, then each role acts on it (slow: ten recipients)."""
    cache.clear()
    conf = NotificationSettings.objects.get(tournament=world.tournament)
    conf.public_follow_enabled = True
    conf.save(update_fields=["public_follow_enabled"])
    LeagueFactory(tournament=world.tournament, league_type="rescue")
    managers = {  # (role, action) -> the referee's address
        ("host", "send_now"): "ref-host-send@example.test",
        ("soccer.committee", "send_now"): "ref-soccer-send@example.test",
        ("rescue.committee", "send_now"): "ref-rescue-send@example.test",
        ("host", "dont_send"): "ref-host-dont@example.test",
    }
    for email in managers.values():
        _referee(world, email)
    inactive, assignment = _referee(world, "ref-inactive@example.test")
    elsewhere, _ = _referee(world, "ref-elsewhere@example.test")
    followers = {
        ("host", "send_now"): "fol-host-send@example.test",
        ("host", "dont_send"): "fol-host-dont@example.test",
        ("soccer.committee", "send_now"): "fol-soccer@example.test",
    }
    for email in followers.values():
        _follower(world, email)
    hold_a_change(world)
    for email in followers.values():
        personal = NotificationOptIn.objects.get(tournament=world.tournament, email=email)
        manage = reverse("core:notify_manage", args=[personal.manage_token])
        assert world.client.post(manage, {"action": "optout"}).status_code == 200
        assert world.home.contacts.filter(email=email).exists()
    assignment.delete()
    inactive.active = False
    inactive.save(update_fields=["active"])
    elsewhere.person.user = UserFactory(email="new-login@example.test")
    elsewhere.person.save(update_fields=["user"])

    def act(role, email, action):
        world.client.force_login(make_caller(role, world.tournament))
        return world.client.post(world.act, {"row": f"held-{email}", "do": action})

    for (role, action), email in managers.items():
        world.client.force_login(make_caller(role, world.tournament))
        key = f"held-{email}"
        visible = role != "rescue.committee"
        page = world.client.get(world.url)
        assert (key in {row.key for row in page.context["future"]}) is visible, (role, action)
        confirm = world.client.get(world.act, {"row": key, "do": action})
        response = world.client.post(world.act, {"row": key, "do": action})
        assert response.status_code == 302
        assert confirm.status_code == (200 if visible else 302), (role, action)
        rows = OutboundEmail.objects.filter(to_email=email, kind="change")
        pending = NotifiedItemState.objects.filter(email=email, pending_since__isnull=False)
        if visible:
            notice = rows.get()
            assert notice.status == ("queued" if action == "send_now" else "dropped")
            assert notice.for_referee
            assert not pending.exists()
        else:
            assert not rows.exists()
            assert pending.exists()

    # An old referee role (assignment gone and inactive, or linked to another login) authorizes nothing.
    for email, action in (
        ("ref-inactive@example.test", "send_now"),
        ("ref-elsewhere@example.test", "dont_send"),
    ):
        before = list(NotifiedItemState.objects.filter(email=email).values())
        assert act("soccer.committee", email, action).status_code == 302
        assert not OutboundEmail.objects.filter(to_email=email, kind="change").exists(), email
        assert list(NotifiedItemState.objects.filter(email=email).values()) == before, email

    # A personal opt-out makes a remaining follow host-only for held actions.
    for (role, action), email in followers.items():
        before = list(NotifiedItemState.objects.filter(email=email).values())
        assert act(role, email, action).status_code == 302
        rows = OutboundEmail.objects.filter(to_email=email, kind="change")
        if role == "host":
            notice = rows.get()
            assert notice.status == ("queued" if action == "send_now" else "dropped")
            assert notice.payload["recipient_sports"] == {} and not notice.for_referee
        else:
            assert not rows.exists()
            assert list(NotifiedItemState.objects.filter(email=email).values()) == before
