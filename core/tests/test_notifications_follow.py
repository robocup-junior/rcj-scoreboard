"""Public follow by email: double opt-in, abuse limits, public data only (#184, PR 5)."""

import datetime as dt
from types import SimpleNamespace

import pytest
from auditlog.models import LogEntry
from django.core import mail
from django.core.cache import cache
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from core.models import NotificationSettings, OutboundEmail, TeamFollow
from core.notifications import outbox
from core.tests.notification_follow_helpers import _clean as _clean
from core.tests.notification_follow_helpers import follow
from core.tests.notification_follow_helpers import world as world

pytestmark = pytest.mark.django_db


def set_follow(on):
    conf = NotificationSettings.objects.get()
    conf.public_follow_enabled = on
    conf.save()


def test_a_follow_is_confirmed_in_the_main_language_of_the_tournament(client, world):
    world.tournament.main_language = "de"
    world.tournament.save(update_fields=["main_language"])
    follow(client, world)
    d = OutboundEmail.objects.get()
    assert d.subject == f"Bitte bestätigen: {world.team.name} folgen"
    assert d.payload["link_label"] == "Folgen bestätigen" and d.payload["language"] == "de"


def test_a_follow_request_confirms_by_post_gives_everyone_the_same_answer_and_unsubscribes(
    client, world
):
    for name in ("core:notify_confirm", "core:notify_follow"):
        for method in (client.get, client.post):
            r = method(reverse(name, args=["nope"]))
            assert r.status_code == 200 and b"not valid any more" in r.content, "neutral page"

    response = follow(client, world, follow=True)
    assert b"If this address can receive e-mail" in response.content
    f = TeamFollow.objects.get()
    assert f.confirmed_at is None and not f.active
    d = OutboundEmail.objects.get()
    assert d.kind == "follow_confirm" and d.payload["link_path"] == f"/notify/confirm/{f.token}/"
    assert list(d.teams.all()) == [world.team]
    # ML-09 b: team followers are audited; the address, token and trail never reach the log.
    entries = list(LogEntry.objects.filter(object_pk=str(f.pk), content_type__model="teamfollow"))
    assert len(entries) == 1
    assert entries[0].additional_data["tournament_id"] == world.tournament.pk
    blob = str(entries[0].changes)
    assert "v@example.test" not in blob and f.token not in blob
    assert "email" in entries[0].changes and "token" not in entries[0].changes
    assert "events" not in entries[0].changes
    assert outbox.drain().sent == 1
    body = mail.outbox[0].body
    assert "Confirm following" in body and "this address was entered" in body

    url = reverse("core:notify_confirm", args=[f.token])
    assert client.get(url).status_code == 200
    f.refresh_from_db()
    assert f.confirmed_at is None, "a GET (a prefetching scanner) cannot confirm"
    assert client.post(url).status_code == 200
    f.refresh_from_db()
    assert f.active and [e["event"] for e in f.events] == ["requested", "confirmed"]
    second = follow(client, world, follow=True).content
    assert b"If this address can receive e-mail" in second, "the same answer for a follower"
    assert OutboundEmail.objects.count() == 1  # nothing more sent

    client.post(reverse("core:notify_follow", args=[f.token]))
    f.refresh_from_db()
    assert f.confirmed_at and f.unsubscribed_at and not f.active
    client.post(url)
    f.refresh_from_db()
    assert f.unsubscribed_at is not None and not f.active, "V2-12: an old link does not resubscribe"
    cache.clear()
    follow(client, world)
    f.refresh_from_db()
    # V2-1: typing a stranger's address must not re-activate it.
    assert f.confirmed_at is None and f.unsubscribed_at is None and not f.active
    assert OutboundEmail.objects.filter(kind="follow_confirm").count() == 2

    cache.clear()
    for _ in range(4):
        follow(client, world, "same@example.test")
    assert OutboundEmail.objects.filter(to_email="same@example.test").count() == 3
    cache.clear()
    for i in range(12):
        follow(client, world, f"p{i}@example.test")
    assert OutboundEmail.objects.filter(to_email__startswith="p").count() == 10
    cache.clear()
    with override_settings(FOLLOW_EMAILS_PER_HOUR=1):
        r = follow(client, world, "late@example.test", follow=True)
        assert b"If this address can receive e-mail" in r.content
    assert not OutboundEmail.objects.filter(to_email="late@example.test").exists()

    cache.clear()
    set_follow(False)
    assert follow(client, world, "off@example.test").status_code == 302
    assert not TeamFollow.objects.filter(email="off@example.test").exists()
    set_follow(True)
    oneclick = TeamFollow.objects.create(
        tournament=world.tournament,
        team=world.team,
        email="oc@example.test",
        confirmed_at=dt.datetime.now(dt.UTC),
    )
    world.tournament.is_archived = True
    world.tournament.save()
    assert follow(client, world, "arch@example.test").status_code == 423
    assert not TeamFollow.objects.filter(email="arch@example.test").exists()
    strict = Client(enforce_csrf_checks=True)
    r = strict.post(
        reverse("core:notify_follow", args=[oneclick.token]), {"List-Unsubscribe": "One-Click"}
    )
    assert r.status_code == 200, "one click needs no CSRF and works on an archived tournament"
    oneclick.refresh_from_db()
    assert oneclick.unsubscribed_at is not None


def test_a_signed_in_person_follows_and_stops_with_one_click(
    client, world, django_user_model, monkeypatch
):
    world.tournament.is_public = True
    world.tournament.save()
    page = reverse(
        "tournament:team_schedule",
        kwargs={
            "slug": world.tournament.slug,
            "abbrev": world.league.abbrev,
            "team_pk": world.team.pk,
        },
    )
    assert b"Follow this team" in client.get(page).content
    set_follow(False)
    assert b"Follow this team" not in client.get(page).content, "the form shows only when enabled"
    set_follow(True)
    client.force_login(django_user_model.objects.create_user("Ref@example.test"))
    assert b"Notify me about this team" in client.get(page).content

    response = client.post(world.url, {"action": "follow"}, follow=True)
    assert TeamFollow.objects.get(email="ref@example.test").active
    assert b"You get notifications for this team" in response.content
    assert not OutboundEmail.objects.exists()

    response = client.post(world.url, {"action": "stop"}, follow=True)
    assert not TeamFollow.objects.get().active
    assert b"Notify me about this team" in response.content

    from core.archive import TournamentArchived
    from core.notifications import views

    def archived(_pk):
        raise TournamentArchived(world.tournament)

    # The archive lands between the view's archive check and the write lock.
    monkeypatch.setattr(views, "lock_tournament", archived)
    TeamFollow.objects.all().delete()
    assert client.post(world.url, {"action": "follow"}).status_code == 423
    assert not TeamFollow.objects.exists()


@pytest.fixture
def privacy_clock(monkeypatch):
    clock = SimpleNamespace(now=dt.datetime(2030, 3, 14, 8, tzinfo=dt.UTC))
    monkeypatch.setattr(timezone, "now", lambda: clock.now)
    return clock
