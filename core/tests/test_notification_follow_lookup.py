"""Hosts can diagnose confirmed public follows without exposing them to committees."""

import datetime as dt

import pytest
from django.urls import reverse

from core.models import NotificationSettings, NotifiedItemState, OutboundEmail, TeamFollow
from core.notifications import optin as optins
from core.notifications.audience import audience
from core.notifications.planner import plan_tournament
from core.tests.factories import StageFactory, TeamFactory
from core.tests.notification_retention_helpers import _request_follow
from core.tests.notification_retention_helpers import world as world
from soccer.tests.factories import MatchFactory
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db
ADDRESS = "visitor@example.test"


def _prepare(client, world, *, personal_optout=False, confirmed=True):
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
    return follow, match


def _clock(world, hour, minute=0):
    world.clock.now = world.clock.now.replace(hour=hour, minute=minute)


def _hold_a_change(world, match):
    """Move the match an hour later, plan, and stand a minute after: the change is being held."""
    _clock(world, 9)
    match.scheduled_start += dt.timedelta(hours=1)
    match.save(update_fields=["scheduled_start"])
    plan_tournament(world.tournament, world.clock.now)
    _clock(world, 9, 1)


def _lookup(client, world, role):
    client.force_login(make_caller(role, world.tournament))
    url = reverse("tournament:notification_lookup", kwargs={"slug": world.tournament.slug})
    return client.get(url, {"email": ADDRESS})


def _host_lookup_uses_confirmed_consent_and_real_planner_timing(client, world, follow, timing):
    effective = audience(world.tournament).get(ADDRESS)
    assert effective is not None and effective.optin.reminders and effective.optin.changes
    states_before = list(NotifiedItemState.objects.values())
    mail_before = list(OutboundEmail.objects.values())

    response = _lookup(client, world, "host")

    assert response.status_code == 200, timing
    html = response.content.decode()
    assert not response.context["reasons"], timing
    assert list(response.context["follows"]) == [follow], timing
    assert f"follower of {world.team.name}" in html and "confirmed public team follow" in html
    assert "They have not opted in" not in html and "They opted out on" not in html
    assert "reminders yes, change notices yes" in html
    rows = response.context["rows"]
    assert rows and "Lookup rivals" in html, timing
    if timing == "held":
        assert "collecting changes until" in response.context["held"]
        assert "Pending changes are held" in html
    else:
        expected = "reminder queued for" if timing == "due" else "reminder due at"
        assert any(expected in row["note"] for row in rows), timing
        assert expected in html, timing
    assert list(NotifiedItemState.objects.values()) == states_before
    assert list(OutboundEmail.objects.values()) == mail_before


@pytest.mark.sweep
def test_host_follow_lookup_uses_confirmed_consent_and_real_planner_timing(client, world):
    follow, match = _prepare(client, world)
    for timing, hour, minute in (("due", 13, 45),):
        _clock(world, hour, minute)
        _host_lookup_uses_confirmed_consent_and_real_planner_timing(client, world, follow, timing)
    _hold_a_change(world, match)
    _host_lookup_uses_confirmed_consent_and_real_planner_timing(client, world, follow, "held")


def test_a_host_sees_a_follow_despite_a_personal_optout_and_a_committee_sees_nothing_of_it(
    client, world
):
    follow, match = _prepare(client, world, personal_optout=True)
    _hold_a_change(world, match)
    _host_lookup_uses_confirmed_consent_and_real_planner_timing(client, world, follow, "held")

    for role in ("soccer.committee", "rescue.committee"):
        response = _lookup(client, world, role)

        assert response.status_code == 200, role
        html = response.content.decode()
        assert not response.context.get("follows"), role
        assert response.context["optin"] is None, role
        assert not response.context["rows"] and not response.context["held"], role
        assert "follower of" not in html and "confirmed public team follow" not in html, role
        assert "Lookup rivals" not in html and "Private personal consent record" not in html, role
        assert "Wants:" not in html, role


@pytest.mark.sweep
def test_host_follow_lookup_explains_ineligible_follows_without_planning(client, world):
    follow, _match = _prepare(client, world, confirmed=False)

    def explained(state):
        assert ADDRESS not in audience(
            world.tournament, conf=NotificationSettings.objects.get(tournament=world.tournament)
        ), state
        response = _lookup(client, world, "host")
        assert response.status_code == 200, state
        assert not response.context["rows"] and not response.context["held"], state
        return " ".join(response.context["reasons"]), response

    reasons, response = explained("unconfirmed")
    assert "not a team contact" in reasons and not response.context.get("follows")

    assert client.post(reverse("core:notify_confirm", args=[follow.token])).status_code == 200
    conf = NotificationSettings.objects.get(tournament=world.tournament)
    conf.public_follow_enabled = False
    conf.save()
    reasons, _ = explained("public_off")
    assert "Public team following is switched off" in reasons and "not opted in" not in reasons
    conf.public_follow_enabled = True
    conf.enabled = False
    conf.save()
    reasons, _ = explained("master_off")
    assert "Notifications are switched off" in reasons
    conf.enabled = True
    conf.save()

    assert client.post(reverse("core:notify_follow", args=[follow.token])).status_code == 200
    reasons, response = explained("stopped")
    assert "not a team contact" in reasons and not response.context.get("follows")

    # Public follow off does not block a legitimate ordinary contact.
    world.team.contacts.create(email=ADDRESS, kind="mentor")
    optins.record_optin(world.tournament, ADDRESS, source="self")
    conf.public_follow_enabled = False
    conf.save()
    assert ADDRESS in audience(world.tournament, conf=conf)
    response = _lookup(client, world, "host")
    assert response.status_code == 200
    assert not response.context["reasons"] and response.context["rows"]
