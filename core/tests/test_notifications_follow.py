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
from core.notifications import optin as optins
from core.notifications import outbox
from core.notifications.audience import audience
from core.notifications.planner import plan_tournament
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageFactory,
    TeamFactory,
)
from core.tests.notification_follow_helpers import _clean as _clean
from core.tests.notification_follow_helpers import follow
from core.tests.notification_follow_helpers import world as world
from core.tests.notification_planner_helpers import set_rule
from soccer.models import Match
from soccer.tests.factories import MatchFactory
from tests.helpers import make_caller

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


@pytest.mark.sweep
def test_followers_reach_the_audience_and_the_planner_and_archiving_forgets_them(world):
    from core.models import NotificationOptIn
    from core.notifications.archive import drop_queued_mail, forget_followers

    f = TeamFollow.objects.create(
        tournament=world.tournament, team=world.team, email="v@example.test"
    )
    assert audience(world.tournament) == {}, "an unconfirmed follower is not in the audience"
    f.confirmed_at = dt.datetime.now(dt.UTC)
    f.save()
    assert set(audience(world.tournament)) == {"v@example.test"}
    set_follow(False)
    assert audience(world.tournament) == {}, "and not while the feature is off"
    set_follow(True)

    stage = StageFactory(league=world.league)
    for visibility, name in (("published", "PublicRival"), ("internal", "DraftRival")):
        MatchFactory(
            stage=stage,
            visibility=visibility,
            home_team=world.team,
            away_team=TeamFactory(league=world.league, name=name),
            scheduled_start=dt.datetime(2030, 3, 14, 14, tzinfo=dt.UTC),
        )
    plan_tournament(world.tournament, dt.datetime(2030, 3, 14, 8, tzinfo=dt.UTC))
    plan_tournament(world.tournament, dt.datetime(2030, 3, 14, 13, 50, tzinfo=dt.UTC))
    d = OutboundEmail.objects.get(kind="reminder")
    assert "PublicRival" in str(d.payload) and "DraftRival" not in str(d.payload)
    assert d.payload["manage_path"].startswith("/notify/follow/")

    # V2-16: archiving blanks a follower's address in mail rows but not an opted-in one.
    t = world.tournament
    TeamFollow.objects.create(tournament=t, team=world.team, email="both@example.test")
    NotificationOptIn.objects.create(tournament=t, email="both@example.test", source="self")
    for email in ("v@example.test", "both@example.test"):
        OutboundEmail.objects.create(
            tournament=t, to_email=email, kind="reminder", subject="r", status="sent"
        )
    drop_queued_mail(t)
    forget_followers(t)
    assert not TeamFollow.objects.exists(), "archiving deletes the follows"
    assert set(OutboundEmail.objects.values_list("to_email", flat=True)) == {
        "",
        "both@example.test",
    }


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


def _request_real_follow(client, world, email, *, confirm=False):
    assert follow(client, world, email).status_code == 302
    subscription = TeamFollow.objects.get(team=world.team, email=email)
    delivery = OutboundEmail.objects.get(kind="follow_confirm", to_email=email)
    # These are the real public writer's scope fields, absent from the old privacy test.
    assert delivery.team == world.team and delivery.sport == world.league.league_type
    assert list(delivery.teams.all()) == [world.team]
    assert outbox.drain().sent == 1
    delivery.refresh_from_db()
    # Confirmation links are wrapped in the real click redirect rather than printed raw.
    assert any(subscription.token in target for target in delivery.click_map.values())
    assert delivery.tracking_token in delivery.plain_body
    if confirm:
        assert (
            client.post(reverse("core:notify_confirm", args=[subscription.token])).status_code
            == 200
        )
    return subscription, delivery


def _mail_surface(client, world, delivery, surface):
    if surface == "detail":
        return client.get(
            reverse(
                "tournament:mail_detail", kwargs={"slug": world.tournament.slug, "pk": delivery.pk}
            )
        )
    return client.get(
        reverse("tournament:mail_outgoing", kwargs={"slug": world.tournament.slug}),
        {"type": delivery.kind},
    )


def _public_follow_match(world):
    set_rule(world.tournament, "match", [15])
    return MatchFactory(
        stage=StageFactory(league=world.league, status="open"),
        home_team=world.team,
        away_team=TeamFactory(league=world.league),
        scheduled_start=dt.datetime(2030, 3, 14, 14, tzinfo=dt.UTC),
        field=FieldFactory(tournament=world.tournament),
    )


def _confirmation_is_private(client, world, delivery, email, roles=("soccer.committee", "host")):
    for role in roles:
        client.force_login(make_caller(role, world.tournament))
        for surface in ("outgoing", "detail"):
            response = _mail_surface(client, world, delivery, surface)
            where = (email, role, surface)
            if role == "host":
                assert response.status_code == 200, where
                assert email.encode() in response.content, where
                if surface == "detail":
                    assert delivery.tracking_token.encode() in response.content, where
            elif surface == "detail":
                assert response.status_code == 404, where
                assert delivery.tracking_token.encode() not in response.content, where
            else:
                assert response.status_code == 200, where
                assert email.encode() not in response.content, where


@pytest.mark.sweep
def test_real_follower_mail_is_private_without_hiding_contact_mail(client, world, privacy_clock):
    """One planned world checks every follower/contact overlap and each mail surface (slow: ~30 views)."""
    scopes = ("none", "same_sport", "former_contact", "other_sport")
    emails = {scope: f"{scope.replace('_', '-')}@example.test" for scope in scopes}
    contact_teams = {
        "same_sport": TeamFactory(league=world.league),
        "former_contact": world.team,
        "other_sport": TeamFactory(
            league=LeagueFactory(tournament=world.tournament, league_type="rescue")
        ),
    }

    def add_contact(scope):
        contact_teams[scope].contacts.create(email=emails[scope], kind="mentor")
        optins.record_optin(world.tournament, emails[scope], source="self")

    add_contact("same_sport")  # a contact before the follow: its confirmation stays private
    subscriptions, confirmations = {}, {}
    for scope in scopes:
        subscriptions[scope], confirmations[scope] = _request_real_follow(
            client, world, emails[scope], confirm=True
        )
    for scope in ("none", "same_sport"):
        _confirmation_is_private(
            client,
            world,
            confirmations[scope],
            emails[scope],
            ("soccer.committee", "host") if scope == "none" else ("soccer.committee",),
        )
    add_contact("former_contact")
    add_contact("other_sport")

    _public_follow_match(world)
    match = Match.objects.get()
    plan_tournament(world.tournament, privacy_clock.now)
    before = OutboundEmail.objects.count()
    assert not OutboundEmail.objects.filter(kind="reminder").exists()
    # The future rows hide a private follower and keep a contact at the same address.
    for role in ("soccer.committee", "host"):
        client.force_login(make_caller(role, world.tournament))
        response = client.get(
            reverse("tournament:mail_outgoing", kwargs={"slug": world.tournament.slug}),
            {"type": "reminder"},
        )
        assert response.status_code == 200, role
        [reminder] = [r for r in response.context["future"] if r.source == "reminder"]
        assert reminder.pk is None and not reminder.can_open  # dry run, no invented detail route
        for scope in scopes:
            email = emails[scope]
            if role == "host" or scope in ("same_sport", "former_contact"):
                assert email.encode() in response.content and email in reminder.to, (role, scope)
            else:
                assert email.encode() not in response.content, (role, scope)
                assert email not in reminder.to, (role, scope)
        assert OutboundEmail.objects.count() == before

    privacy_clock.now += dt.timedelta(hours=1)
    match.scheduled_start += dt.timedelta(hours=1)
    match.save(update_fields=["scheduled_start"])
    plan_tournament(world.tournament, privacy_clock.now)
    privacy_clock.now += dt.timedelta(minutes=30)
    plan_tournament(world.tournament, privacy_clock.now)
    assert outbox.drain().sent == len(scopes)  # the actual change notices
    privacy_clock.now = dt.datetime(2030, 3, 14, 14, 45, tzinfo=dt.UTC)
    plan_tournament(world.tournament, privacy_clock.now)
    assert outbox.drain().sent == len(scopes)  # the actual reminders for the changed start
    world.team.contacts.filter(
        email=emails["former_contact"]
    ).delete()  # sent ordinary mail retains its sport scope
    for scope in scopes:
        email = emails[scope]
        team_ids = {world.team.pk}
        if scope in contact_teams:
            team_ids.add(contact_teams[scope].pk)
        for kind in ("change", "reminder"):
            delivery = OutboundEmail.objects.get(kind=kind, to_email=email)
            assert delivery.sport == ("" if scope == "other_sport" else world.league.league_type)
            assert set(delivery.teams.values_list("pk", flat=True)) == team_ids
            if scope == "none":
                assert delivery.payload["manage_path"].startswith("/notify/follow/")
                assert subscriptions[scope].token in delivery.plain_body
            else:
                assert delivery.payload["manage_path"].startswith("/notify/")
                assert not delivery.payload["manage_path"].startswith("/notify/follow/")
                assert subscriptions[scope].token not in delivery.plain_body
            if kind == "change" or scope == "none":
                continue  # one rule for both kinds; the plain follower's was checked above
            for role in ("soccer.committee", "host"):
                client.force_login(make_caller(role, world.tournament))
                for surface in ("outgoing", "detail"):
                    response = _mail_surface(client, world, delivery, surface)
                    where = (scope, kind, role, surface)
                    if role == "host" or scope in ("same_sport", "former_contact"):
                        assert response.status_code == 200, where
                        assert email.encode() in response.content, where
                    elif surface == "detail":
                        assert response.status_code == 404, where
                        assert subscriptions[scope].token.encode() not in response.content, where
                    else:
                        assert response.status_code == 200, where
                        assert email.encode() not in response.content, where
