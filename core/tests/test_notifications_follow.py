"""Public follow by email: double opt-in, abuse limits, public data only (#184, PR 5)."""

import datetime as dt
from types import SimpleNamespace

import pytest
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
    TournamentFactory,
)
from core.tests.test_notifications_planner import set_rule
from soccer.tests.factories import MatchFactory
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _clean():
    cache.clear()
    with override_settings(PUBLIC_BASE_URL="https://x.example.test"):
        yield


@pytest.fixture
def world():
    tournament = TournamentFactory(
        timezone="UTC",
        start_date=dt.date(2030, 3, 14),
        end_date=dt.date(2030, 3, 16),
        is_public=True,
    )
    NotificationSettings.objects.create(
        tournament=tournament, enabled=True, public_follow_enabled=True
    )
    league = LeagueFactory(tournament=tournament)
    team = TeamFactory(league=league)

    class W:
        pass

    w = W()
    w.tournament, w.league, w.team = tournament, league, team
    w.url = reverse(
        "tournament:team_follow",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "team_pk": team.pk},
    )
    return w


def set_follow(on):
    conf = NotificationSettings.objects.get()
    conf.public_follow_enabled = on
    conf.save()


def follow(client, w, email="v@example.test", **extra):
    return client.post(w.url, {"email": email}, **extra)


def test_follow_queues_one_confirmation_and_says_nothing_specific(client, world):
    response = follow(client, world, follow=True)
    assert b"If this address can receive e-mail" in response.content
    f = TeamFollow.objects.get()
    assert f.confirmed_at is None and not f.active
    d = OutboundEmail.objects.get()
    assert d.kind == "follow_confirm" and d.payload["link_path"] == f"/notify/confirm/{f.token}/"
    assert list(d.teams.all()) == [world.team]


def test_the_answer_is_the_same_for_an_address_already_following(client, world):
    first = follow(client, world, follow=True).content
    f = TeamFollow.objects.get()
    f.confirmed_at = f.created_at
    f.save()
    second = follow(client, world, follow=True).content
    assert b"If this address can receive e-mail" in second
    assert OutboundEmail.objects.count() == 1  # nothing more sent
    assert first and second


def test_confirm_needs_a_post_so_prefetching_scanners_cannot_confirm(client, world):
    follow(client, world)
    f = TeamFollow.objects.get()
    url = reverse("core:notify_confirm", args=[f.token])
    assert client.get(url).status_code == 200
    f.refresh_from_db()
    assert f.confirmed_at is None
    assert client.post(url).status_code == 200
    f.refresh_from_db()
    assert f.active and [e["event"] for e in f.events] == ["requested", "confirmed"]


def test_unknown_confirm_and_follow_tokens_get_neutral_pages(client):
    for name in ("core:notify_confirm", "core:notify_follow"):
        for method in (client.get, client.post):
            r = method(reverse(name, args=["nope"]))
            assert r.status_code == 200 and b"not valid any more" in r.content


def test_one_click_unfollow_needs_no_csrf_and_works_on_archived(world):
    f = TeamFollow.objects.create(
        tournament=world.tournament,
        team=world.team,
        email="v@example.test",
        confirmed_at=dt.datetime.now(dt.UTC),
    )
    world.tournament.is_archived = True
    world.tournament.save()
    strict = Client(enforce_csrf_checks=True)
    r = strict.post(
        reverse("core:notify_follow", args=[f.token]), {"List-Unsubscribe": "One-Click"}
    )
    assert r.status_code == 200
    f.refresh_from_db()
    assert f.unsubscribed_at is not None


def test_followers_are_in_the_audience_only_when_confirmed_and_the_feature_is_on(world):
    f = TeamFollow.objects.create(
        tournament=world.tournament, team=world.team, email="v@example.test"
    )
    assert audience(world.tournament) == {}
    f.confirmed_at = dt.datetime.now(dt.UTC)
    f.save()
    assert set(audience(world.tournament)) == {"v@example.test"}
    set_follow(False)
    assert audience(world.tournament) == {}


def test_followers_get_published_matches_and_never_internal_ones(world):
    TeamFollow.objects.create(
        tournament=world.tournament,
        team=world.team,
        email="v@example.test",
        confirmed_at=dt.datetime.now(dt.UTC),
    )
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


def test_the_confirmation_mail_is_sent_through_the_outbox(client, world):
    follow(client, world)
    assert outbox.drain().sent == 1
    body = mail.outbox[0].body
    assert "Confirm following" in body and "this address was entered" in body


def test_limits_per_address_per_ip_and_site_wide_give_the_same_answer_and_no_mail(client, world):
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


def test_off_by_default_and_archived_tournaments_refuse(client, world):
    set_follow(False)
    assert follow(client, world).status_code == 302
    assert not TeamFollow.objects.exists()
    set_follow(True)
    world.tournament.is_archived = True
    world.tournament.save()
    assert follow(client, world).status_code == 423
    assert not TeamFollow.objects.exists()


def test_the_follow_form_shows_only_when_enabled(client, world):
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
    assert b"Follow this team" not in client.get(page).content


def test_a_signed_in_person_follows_and_stops_with_one_click(client, world, django_user_model):
    page = reverse(
        "tournament:team_schedule",
        kwargs={
            "slug": world.tournament.slug,
            "abbrev": world.league.abbrev,
            "team_pk": world.team.pk,
        },
    )
    client.force_login(django_user_model.objects.create_user("Ref@example.test"))
    assert b"Notify me about this team" in client.get(page).content

    response = client.post(world.url, {"action": "follow"}, follow=True)
    assert TeamFollow.objects.get(email="ref@example.test").active
    assert b"You get notifications for this team" in response.content
    assert not OutboundEmail.objects.exists()

    response = client.post(world.url, {"action": "stop"}, follow=True)
    assert not TeamFollow.objects.get().active
    assert b"Notify me about this team" in response.content


def test_an_archive_that_lands_first_answers_the_signed_in_follow(
    client, world, django_user_model, monkeypatch
):
    from core.archive import TournamentArchived
    from core.notifications import views

    def archived(_pk):
        raise TournamentArchived(world.tournament)

    # The archive lands between the view's archive check and the write lock.
    monkeypatch.setattr(views, "lock_tournament", archived)
    client.force_login(django_user_model.objects.create_user("ref@example.test"))
    assert client.post(world.url, {"action": "follow"}).status_code == 423
    assert not TeamFollow.objects.exists()


def test_archiving_deletes_follows_and_item_state(world):
    from core.notifications.archive import purge_for_archive

    TeamFollow.objects.create(tournament=world.tournament, team=world.team, email="v@example.test")
    purge_for_archive(world.tournament)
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


@pytest.mark.parametrize("also_contact", [False, True])
def test_real_public_follow_confirmation_is_private_in_rendered_mail_views(
    client, world, privacy_clock, also_contact
):
    if also_contact:
        world.team.contacts.create(email="visitor@example.test", kind="mentor")
        optins.record_optin(world.tournament, "visitor@example.test", source="self")
    _subscription, delivery = _request_real_follow(client, world, "visitor@example.test")

    for role in ("soccer.committee", "host"):
        client.force_login(make_caller(role, world.tournament))
        for surface in ("outgoing", "detail"):
            response = _mail_surface(client, world, delivery, surface)
            where = (role, surface)
            if role == "host":
                assert response.status_code == 200, where
                assert b"visitor@example.test" in response.content, where
                if surface == "detail":
                    assert delivery.tracking_token.encode() in response.content, where
            elif surface == "detail":
                assert response.status_code == 404, where
                assert delivery.tracking_token.encode() not in response.content, where
            else:
                assert response.status_code == 200, where
                assert b"visitor@example.test" not in response.content, where


def _public_follow_match(world):
    set_rule(world.tournament, "match", [15])
    return MatchFactory(
        stage=StageFactory(league=world.league, status="open"),
        home_team=world.team,
        away_team=TeamFactory(league=world.league),
        scheduled_start=dt.datetime(2030, 3, 14, 14, tzinfo=dt.UTC),
        field=FieldFactory(tournament=world.tournament),
    )


# role x kind x surface share one planned world: the loops below check all eight on it.
@pytest.mark.parametrize(
    "contact_scope", ["none", "same_team", "same_sport", "former_contact", "other_sport"]
)
def test_real_follower_notifications_are_private_without_hiding_contact_mail(
    client, world, privacy_clock, contact_scope
):
    email = "visitor@example.test" if contact_scope == "none" else "both@example.test"
    subscription, _confirmation = _request_real_follow(client, world, email, confirm=True)
    team_ids = {world.team.pk}
    if contact_scope != "none":
        if contact_scope in ("same_team", "former_contact"):
            contact_team = world.team
        elif contact_scope == "same_sport":
            contact_team = TeamFactory(league=world.league)
        else:
            contact_team = TeamFactory(
                league=LeagueFactory(tournament=world.tournament, league_type="rescue")
            )
        contact_team.contacts.create(email=email, kind="mentor")
        optins.record_optin(world.tournament, email, source="self")
        team_ids.add(contact_team.pk)
    match = _public_follow_match(world)
    plan_tournament(world.tournament, privacy_clock.now)
    privacy_clock.now += dt.timedelta(hours=1)
    match.scheduled_start += dt.timedelta(hours=1)
    match.save(update_fields=["scheduled_start"])
    plan_tournament(world.tournament, privacy_clock.now)
    privacy_clock.now += dt.timedelta(minutes=30)
    plan_tournament(world.tournament, privacy_clock.now)
    assert outbox.drain().sent == 1  # the actual change notice
    privacy_clock.now = dt.datetime(2030, 3, 14, 14, 45, tzinfo=dt.UTC)
    plan_tournament(world.tournament, privacy_clock.now)
    assert outbox.drain().sent == 1  # the actual reminder for the changed start
    if contact_scope == "former_contact":
        world.team.contacts.filter(
            email=email
        ).delete()  # sent ordinary mail retains its sport scope
    for kind in ("change", "reminder"):
        delivery = OutboundEmail.objects.get(kind=kind, to_email=email)
        assert delivery.sport == (
            "" if contact_scope == "other_sport" else world.league.league_type
        )
        assert set(delivery.teams.values_list("pk", flat=True)) == team_ids
        if contact_scope == "none":
            assert delivery.payload["manage_path"].startswith("/notify/follow/")
            assert subscription.token in delivery.plain_body
        else:
            assert delivery.payload["manage_path"].startswith("/notify/")
            assert not delivery.payload["manage_path"].startswith("/notify/follow/")
            assert subscription.token not in delivery.plain_body
        for role in ("soccer.committee", "host"):
            client.force_login(make_caller(role, world.tournament))
            for surface in ("outgoing", "detail"):
                response = _mail_surface(client, world, delivery, surface)
                where = (kind, role, surface)
                if role == "host" or contact_scope in ("same_team", "same_sport", "former_contact"):
                    assert response.status_code == 200, where
                    assert email.encode() in response.content, where
                elif surface == "detail":
                    assert response.status_code == 404, where
                    assert subscription.token.encode() not in response.content, where
                else:
                    assert response.status_code == 200, where
                    assert email.encode() not in response.content, where


@pytest.mark.parametrize("private_contact_elsewhere", [False, True])
def test_future_reminder_rows_hide_private_followers_and_keep_a_contact_at_the_same_address(
    client, world, privacy_clock, private_contact_elsewhere
):
    private, _delivery = _request_real_follow(client, world, "visitor@example.test", confirm=True)
    if private_contact_elsewhere:
        other_team = TeamFactory(
            league=LeagueFactory(tournament=world.tournament, league_type="rescue")
        )
        other_team.contacts.create(email=private.email, kind="mentor")
        optins.record_optin(world.tournament, private.email, source="self")
    contact, _delivery = _request_real_follow(client, world, "both@example.test", confirm=True)
    world.team.contacts.create(email=contact.email, kind="mentor")
    optins.record_optin(world.tournament, contact.email, source="self")
    _public_follow_match(world)
    plan_tournament(world.tournament, privacy_clock.now)
    before = OutboundEmail.objects.count()
    assert not OutboundEmail.objects.filter(kind="reminder").exists()

    for role in ("soccer.committee", "host"):
        client.force_login(make_caller(role, world.tournament))
        response = client.get(
            reverse("tournament:mail_outgoing", kwargs={"slug": world.tournament.slug}),
            {"type": "reminder"},
        )

        assert response.status_code == 200, role
        [reminder] = [r for r in response.context["future"] if r.source == "reminder"]
        assert reminder.pk is None and not reminder.can_open  # dry run, no invented detail route
        assert contact.email.encode() in response.content, role
        assert contact.email in reminder.to, role
        if role == "host":
            assert private.email.encode() in response.content and private.email in reminder.to
        else:
            assert private.email.encode() not in response.content, role
            assert private.email not in reminder.to, role
        assert OutboundEmail.objects.count() == before


def _confirmed_then_unsubscribed(client, world):
    follow(client, world)
    f = TeamFollow.objects.get()
    client.post(reverse("core:notify_confirm", args=[f.token]))
    client.post(reverse("core:notify_follow", args=[f.token]))
    f.refresh_from_db()
    assert f.confirmed_at and f.unsubscribed_at and not f.active
    return f


def test_refollowing_an_unsubscribed_address_needs_a_new_confirmation(client, world):
    """V2-1: typing a stranger's address must not re-activate it."""
    f = _confirmed_then_unsubscribed(client, world)
    cache.clear()
    follow(client, world)
    f.refresh_from_db()
    assert f.confirmed_at is None and f.unsubscribed_at is None and not f.active
    assert OutboundEmail.objects.filter(kind="follow_confirm").count() == 2


def test_an_old_confirm_link_does_not_resubscribe_after_unsubscribe(client, world):
    """V2-12."""
    f = _confirmed_then_unsubscribed(client, world)
    client.post(reverse("core:notify_confirm", args=[f.token]))
    f.refresh_from_db()
    assert f.unsubscribed_at is not None and not f.active


def test_archiving_blanks_a_followers_address_in_mail_rows_but_not_an_opted_in_one(world):
    """V2-16."""
    from core.models import NotificationOptIn
    from core.notifications.archive import purge_for_archive

    t = world.tournament
    for email in ("v@example.test", "both@example.test"):
        TeamFollow.objects.create(tournament=t, team=world.team, email=email)
    NotificationOptIn.objects.create(tournament=t, email="both@example.test", source="self")
    for email in ("v@example.test", "both@example.test"):
        OutboundEmail.objects.create(
            tournament=t, to_email=email, kind="reminder", subject="r", status="sent"
        )
    purge_for_archive(t)
    assert sorted(OutboundEmail.objects.values_list("to_email", flat=True)) == [
        "",
        "both@example.test",
    ]


def test_following_a_team_writes_an_activity_entry_with_the_address_masked(client, world):
    """ML-09 b: team followers are audited; the address, token and trail never reach the log."""
    from auditlog.models import LogEntry

    follow(client, world, email="secret-visitor@example.test")
    f = TeamFollow.objects.get()
    entries = list(LogEntry.objects.filter(object_pk=str(f.pk), content_type__model="teamfollow"))
    assert len(entries) == 1
    assert entries[0].additional_data["tournament_id"] == world.tournament.pk
    blob = str(entries[0].changes)
    assert "secret-visitor@example.test" not in blob and f.token not in blob
    assert "email" in entries[0].changes and "token" not in entries[0].changes
    assert "events" not in entries[0].changes
