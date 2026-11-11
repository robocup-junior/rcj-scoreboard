"""Hosts can diagnose confirmed public follows without exposing them to committees."""

import datetime as dt

import pytest
from django.urls import reverse

from core.models import NotificationSettings, NotifiedItemState, OutboundEmail, TeamFollow
from core.notifications import optin as optins
from core.notifications.audience import audience
from core.notifications.planner import plan_tournament
from core.tests.factories import StageFactory, TeamFactory
from core.tests.test_notification_archive_retention import _request_follow
from core.tests.test_notification_archive_retention import world as world
from soccer.tests.factories import MatchFactory
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db
ADDRESS = "visitor@example.test"


def _prepare(client, world, *, timing="future", personal_optout=False, confirmed=True):
    _request_follow(client, world, ADDRESS, confirm=confirmed)
    follow = TeamFollow.objects.get(team=world.team, email=ADDRESS)
    if personal_optout:
        optin, _ = optins.record_optin(
            world.tournament, ADDRESS, source="host", note="Private personal consent record"
        )
        optins.opt_out(optin)
    match = MatchFactory(
        stage=StageFactory(league=world.league, status="open"),
        home_team=world.team,
        away_team=TeamFactory(league=world.league, name="Lookup rivals"),
        scheduled_start=world.clock.now.replace(hour=14),
    )
    plan_tournament(world.tournament, world.clock.now)
    if timing == "held":
        world.clock.now += dt.timedelta(hours=1)
        match.scheduled_start += dt.timedelta(hours=1)
        match.save(update_fields=["scheduled_start"])
        plan_tournament(world.tournament, world.clock.now)
        world.clock.now += dt.timedelta(minutes=1)
    else:
        world.clock.now = world.clock.now.replace(hour=13, minute=45 if timing == "due" else 40)
    return follow


def _lookup(client, world, role):
    client.force_login(make_caller(role, world.tournament))
    url = reverse("tournament:notification_lookup", kwargs={"slug": world.tournament.slug})
    return client.get(url, {"email": ADDRESS})


@pytest.mark.parametrize("timing", ["future", "due", "held"])
@pytest.mark.parametrize("personal_optout", [False, True])
def test_host_follow_lookup_uses_confirmed_consent_and_real_planner_timing(
    client, world, timing, personal_optout
):
    follow = _prepare(client, world, timing=timing, personal_optout=personal_optout)
    effective = audience(world.tournament).get(ADDRESS)
    assert effective is not None and effective.optin.reminders and effective.optin.changes
    states_before = list(NotifiedItemState.objects.values())
    mail_before = list(OutboundEmail.objects.values())

    response = _lookup(client, world, "host")

    assert response.status_code == 200
    html = response.content.decode()
    assert not response.context["reasons"]
    assert list(response.context["follows"]) == [follow]
    assert f"follower of {world.team.name}" in html and "confirmed public team follow" in html
    assert "They have not opted in" not in html and "They opted out on" not in html
    assert "reminders yes, change notices yes" in html
    rows = response.context["rows"]
    assert rows and "Lookup rivals" in html
    if timing == "held":
        assert "collecting changes until" in response.context["held"]
        assert "Pending changes are held" in html
    else:
        expected = "reminder queued for" if timing == "due" else "reminder due at"
        assert any(expected in row["note"] for row in rows)
        assert expected in html
    assert list(NotifiedItemState.objects.values()) == states_before
    assert list(OutboundEmail.objects.values()) == mail_before


@pytest.mark.parametrize("role", ["soccer.committee", "rescue.committee"])
def test_committee_lookup_does_not_disclose_follower_roles_consent_or_plan(client, world, role):
    _prepare(client, world, timing="held", personal_optout=True)

    response = _lookup(client, world, role)

    assert response.status_code == 200
    html = response.content.decode()
    assert not response.context.get("follows")
    assert response.context["optin"] is None
    assert not response.context["rows"] and not response.context["held"]
    assert "follower of" not in html and "confirmed public team follow" not in html
    assert "Lookup rivals" not in html and "Private personal consent record" not in html
    assert "Wants:" not in html


@pytest.mark.parametrize("state", ["unconfirmed", "stopped", "public_off", "master_off"])
def test_host_follow_lookup_explains_ineligible_follow_without_planning(client, world, state):
    follow = _prepare(client, world, confirmed=state != "unconfirmed")
    if state == "stopped":
        assert client.post(reverse("core:notify_follow", args=[follow.token])).status_code == 200
    elif state in ("public_off", "master_off"):
        conf = NotificationSettings.objects.get(tournament=world.tournament)
        if state == "public_off":
            conf.public_follow_enabled = False
        else:
            conf.enabled = False
        conf.save()
    assert ADDRESS not in audience(
        world.tournament,
        conf=NotificationSettings.objects.get(tournament=world.tournament),
    )

    response = _lookup(client, world, "host")

    assert response.status_code == 200
    assert not response.context["rows"] and not response.context["held"]
    reasons = " ".join(response.context["reasons"])
    if state == "public_off":
        assert "Public team following is switched off" in reasons
        assert "not opted in" not in reasons
    elif state == "master_off":
        assert "Notifications are switched off" in reasons
    else:
        assert "not a team contact" in reasons
        assert not response.context.get("follows")


def test_public_follow_off_does_not_block_a_legitimate_ordinary_contact_lookup(client, world):
    _prepare(client, world)
    world.team.contacts.create(email=ADDRESS, kind="mentor")
    optins.record_optin(world.tournament, ADDRESS, source="self")
    conf = NotificationSettings.objects.get(tournament=world.tournament)
    conf.public_follow_enabled = False
    conf.save()
    assert ADDRESS in audience(world.tournament, conf=conf)

    response = _lookup(client, world, "host")

    assert response.status_code == 200
    assert not response.context["reasons"] and response.context["rows"]
