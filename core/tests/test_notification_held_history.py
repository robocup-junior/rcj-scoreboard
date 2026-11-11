"""Suppressing held mail retains ordinary grants without exposing visitors."""

import pytest
from django.core.cache import cache
from django.urls import reverse

from core.models import NotificationSettings, NotifiedItemState, OutboundEmail, TeamFollow
from core.notifications.archive import purge_for_archive
from core.tests.factories import LeagueFactory
from core.tests.test_outgoing_mails import hold_a_change
from core.tests.test_outgoing_mails import world as world
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _clean_cache():
    cache.clear()


def _detail(world, delivery):
    return reverse(
        "tournament:mail_detail", kwargs={"slug": world.tournament.slug, "pk": delivery.pk}
    )


def test_committee_keeps_the_dropped_record_of_an_in_scope_held_change(world):
    LeagueFactory(tournament=world.tournament, league_type="rescue")
    hold_a_change(world)
    world.client.force_login(make_caller("soccer.committee", world.tournament))
    key = "held-h1@example.test"
    before = world.client.get(world.url)
    assert key in {row.key for row in before.context["future"]}

    response = world.client.post(world.act, {"row": key, "do": "dont_send"})

    assert response.status_code == 302
    dropped = OutboundEmail.objects.get(to_email="h1@example.test", kind="change")
    assert dropped.status == "dropped"
    assert not NotifiedItemState.objects.filter(
        email="h1@example.test", pending_since__isnull=False
    ).exists()
    lookup = reverse("tournament:notification_lookup", kwargs={"slug": world.tournament.slug})
    for role in ("host", "soccer.committee", "rescue.committee"):
        world.client.force_login(make_caller(role, world.tournament))
        page = world.client.get(world.url, {"type": "change", "status": "dropped"})
        history = world.client.get(lookup, {"email": "h1@example.test"})
        visible = role != "rescue.committee"
        assert (dropped.pk in {row.pk for row in page.context["past"]}) is visible
        assert (dropped.pk in {row.pk for row in history.context["deliveries"]}) is visible
        assert world.client.get(_detail(world, dropped)).status_code == (200 if visible else 404)


def test_a_hosts_dropped_held_visitor_record_stays_private_and_is_purged_on_archive(world):
    conf = NotificationSettings.objects.get(tournament=world.tournament)
    conf.public_follow_enabled = True
    conf.save(update_fields=["public_follow_enabled"])
    email = "visitor@example.test"
    follow_url = reverse(
        "tournament:team_follow",
        kwargs={
            "slug": world.tournament.slug,
            "abbrev": world.league.abbrev,
            "team_pk": world.home.pk,
        },
    )
    assert world.client.post(follow_url, {"email": email}).status_code == 302
    follow = TeamFollow.objects.get(email=email)
    assert world.client.post(reverse("core:notify_confirm", args=[follow.token])).status_code == 200
    hold_a_change(world)

    response = world.client.post(world.act, {"row": f"held-{email}", "do": "dont_send"})

    assert response.status_code == 302
    dropped = OutboundEmail.objects.get(to_email=email, kind="change")
    assert dropped.status == "dropped"
    assert world.client.get(_detail(world, dropped)).status_code == 200
    world.client.force_login(make_caller("soccer.committee", world.tournament))
    page = world.client.get(world.url, {"status": "dropped"})
    assert dropped.pk not in {row.pk for row in page.context["past"]}
    assert world.client.get(_detail(world, dropped)).status_code == 404

    world.match.delete()
    world.home.delete()
    assert not TeamFollow.objects.filter(email=email).exists()
    purge_for_archive(world.tournament)
    dropped.refresh_from_db()
    assert dropped.to_email == ""
