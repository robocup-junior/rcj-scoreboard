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
REF_EMAIL = "referee@example.test"


def _referee_change(world):
    LeagueFactory(tournament=world.tournament, league_type="rescue")
    referee = RefereeFactory(
        tournament=world.tournament, person__email=REF_EMAIL, person__user=None, active=True
    )
    assignment = MatchRefereeFactory(match=world.match, referee=referee)
    optins.record_optin(world.tournament, REF_EMAIL, source="self")
    hold_a_change(world)
    return referee, assignment


# One axis at a time from the baseline (host, send now): the role, then the action.
@pytest.mark.parametrize(
    ("role", "action"),
    [
        ("host", "send_now"),
        ("soccer.committee", "send_now"),
        ("rescue.committee", "send_now"),
        ("host", "dont_send"),
    ],
)
def test_referee_managers_can_act_on_current_held_referee_notices(world, role, action):
    _referee_change(world)
    actor = make_caller(role, world.tournament)
    world.client.force_login(actor)
    key = f"held-{REF_EMAIL}"
    visible = role != "rescue.committee"
    page = world.client.get(world.url)
    assert (key in {row.key for row in page.context["future"]}) is visible
    confirm = world.client.get(world.act, {"row": key, "do": action})

    response = world.client.post(world.act, {"row": key, "do": action})

    assert response.status_code == 302
    assert confirm.status_code == (200 if visible else 302)
    rows = OutboundEmail.objects.filter(to_email=REF_EMAIL, kind="change")
    if visible:
        notice = rows.get()
        assert notice.status == ("queued" if action == "send_now" else "dropped")
        assert notice.for_referee
        assert not NotifiedItemState.objects.filter(
            email=REF_EMAIL, pending_since__isnull=False
        ).exists()
    else:
        assert not rows.exists()
        assert NotifiedItemState.objects.filter(
            email=REF_EMAIL, pending_since__isnull=False
        ).exists()


@pytest.mark.parametrize("role_state", ["inactive", "linked_elsewhere"])
@pytest.mark.parametrize("action", ["send_now", "dont_send"])
def test_old_referee_roles_do_not_authorize_held_actions(world, role_state, action):
    referee, assignment = _referee_change(world)
    if role_state == "inactive":
        assignment.delete()
        referee.active = False
        referee.save(update_fields=["active"])
    else:
        referee.person.user = UserFactory(email="new-login@example.test")
        referee.person.save(update_fields=["user"])
    world.client.force_login(make_caller("soccer.committee", world.tournament))
    before = list(NotifiedItemState.objects.filter(email=REF_EMAIL).values())

    response = world.client.post(world.act, {"row": f"held-{REF_EMAIL}", "do": action})

    assert response.status_code == 302
    assert not OutboundEmail.objects.filter(to_email=REF_EMAIL, kind="change").exists()
    assert list(NotifiedItemState.objects.filter(email=REF_EMAIL).values()) == before


@pytest.mark.parametrize("role", ["host", "soccer.committee"])
@pytest.mark.parametrize("action", ["send_now", "dont_send"])
def test_personal_optout_makes_a_remaining_follow_host_only_for_held_actions(world, role, action):
    cache.clear()
    conf = NotificationSettings.objects.get(tournament=world.tournament)
    conf.public_follow_enabled = True
    conf.save(update_fields=["public_follow_enabled"])
    email = "h1@example.test"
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
    hold_a_change(world)
    personal = NotificationOptIn.objects.get(tournament=world.tournament, email=email)
    assert (
        world.client.post(
            reverse("core:notify_manage", args=[personal.manage_token]), {"action": "optout"}
        ).status_code
        == 200
    )
    assert world.home.contacts.filter(email=email).exists()
    world.client.force_login(make_caller(role, world.tournament))
    before = list(NotifiedItemState.objects.filter(email=email).values())

    response = world.client.post(world.act, {"row": f"held-{email}", "do": action})

    assert response.status_code == 302
    rows = OutboundEmail.objects.filter(to_email=email, kind="change")
    if role == "host":
        notice = rows.get()
        assert notice.status == ("queued" if action == "send_now" else "dropped")
        assert notice.payload["recipient_sports"] == {} and not notice.for_referee
    else:
        assert not rows.exists()
        assert list(NotifiedItemState.objects.filter(email=email).values()) == before
