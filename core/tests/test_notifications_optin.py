"""Opt-in, consent, audience, manage link, welcome mail, archive (#184, PR 2)."""

import pytest
from auditlog.models import LogEntry
from django.core.cache import cache
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from core.models import NotificationOptIn, NotificationSettings, OutboundEmail
from core.notifications import optin as optins
from core.notifications.audience import audience, enable_counts
from core.tests.factories import (
    LeagueFactory,
    OutboundEmailFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    UserFactory,
)
from core.tests.person_page_helpers import post_person_page
from soccer.tests.factories import MatchFactory, RefereeFactory
from tests.helpers import make_caller, team_edit_token
from tests.world import module_world

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _base_url():
    cache.clear()
    with override_settings(PUBLIC_BASE_URL="https://x.example.test"):
        yield


def build_world():
    tournament = TournamentFactory()
    league = LeagueFactory(tournament=tournament)
    team = TeamFactory(league=league)
    # The welcome mail waits for the host's first publish (Q6a): one published match here.
    MatchFactory(stage=StageFactory(league=league))
    return tournament, league, team


world = module_world(build_world)


def settings_on(tournament, **fields):
    return NotificationSettings.objects.update_or_create(
        tournament=tournament, defaults={"enabled": True, **fields}
    )[0]


def my_url(tournament):
    return reverse("tournament:my_notifications", kwargs={"slug": tournament.slug})


def test_the_audience_follows_the_optins_of_contacts_and_referees(world):
    tournament, _, team = world
    team.contacts.create(email="m@example.test", kind="member")
    assert audience(tournament) == {}, "a contact without an opt-in is not reached"
    optins.record_optin(tournament, "m@example.test", source="host")
    team.contacts.all().delete()
    assert audience(tournament) == {}, "an opt-in without a contact reaches nobody"
    team.contacts.create(email="M@example.test", kind="mentor")
    assert set(audience(tournament)) == {"m@example.test"}, (
        "the opt-in survives a recreated contact"
    )

    ref_user = UserFactory(email="ref@example.test")
    referee = RefereeFactory(tournament=tournament, person__user=ref_user)
    for email in ("ref@example.test", "nobody@example.test"):
        optins.record_optin(tournament, email, source="host")
    reach = audience(tournament)
    assert set(reach) == {"m@example.test", "ref@example.test"}, "strangers are ignored"
    assert reach["m@example.test"].team_ids == {team.pk}
    assert reach["ref@example.test"].referee_ids == {referee.pk}
    referee.active = False
    referee.save()
    # Still an approved person with an account, but no longer a referee seat.
    assert audience(tournament)["ref@example.test"].referee_ids == set()

    login_only = RefereeFactory(tournament=tournament, person__email="ref2@example.test")
    optins.record_optin(tournament, "ref2@example.test", source="host")
    assert audience(tournament)["ref2@example.test"].referee_ids == {login_only.pk}, "login email"

    team.contacts.create(email="back@example.test", kind="mentor")
    optins.record_optin(tournament, "back@example.test", source="host")
    optins.apply_host_choice(
        tournament, "back@example.test", notify=False, recorded_by=None, note=""
    )
    assert not optins.has_active_optin(tournament, "back@example.test")
    optins.apply_host_choice(
        tournament, "back@example.test", notify=True, recorded_by=None, note="agreed again"
    )
    assert optins.has_active_optin(tournament, "back@example.test"), "host switches it on again"


def test_a_signed_in_person_opts_in_through_the_my_notifications_page(world, client):
    from core.notifications import audience as aud_mod

    tournament, _, team = world
    user = UserFactory()
    team.contacts.create(email=user.email, kind="mentor")
    client.force_login(user)
    response = client.post(my_url(tournament), {"action": "on", "email": "victim@example.test"})
    assert response.status_code == 403, "a crafted post for another address is refused"
    assert not NotificationOptIn.objects.exists()
    client.force_login(UserFactory())
    assert client.post(my_url(tournament), {"action": "on"}).status_code == 404, "no role here"

    client.force_login(user)
    assert client.post(my_url(tournament), {"action": "on"}).status_code == 302
    row = NotificationOptIn.objects.get()
    assert row.source == "self" and row.active
    client.post(my_url(tournament), {"action": "off"})
    row.refresh_from_db()
    assert not row.active, "toggle off"

    referee_user = UserFactory()
    RefereeFactory(tournament=tournament, person__user=referee_user)
    client.force_login(referee_user)
    assert client.post(my_url(tournament), {"action": "on"}).status_code == 302
    assert NotificationOptIn.objects.filter(email=referee_user.email).exists(), "linked referee"

    tournament.is_public = True  # the account has no link of its own here
    tournament.save(update_fields=["is_public"])
    staff = UserFactory(email="staff@example.test")
    settings_on(tournament)
    source = lambda t: [("staff@example.test", ("user", staff.pk))]  # noqa: E731
    check = lambda u, t: u.pk == staff.pk  # noqa: E731
    aud_mod.AUDIENCE_SOURCES.append(source)
    aud_mod.ROLE_CHECKS.append(check)
    try:
        client.force_login(staff)
        assert client.post(my_url(tournament), {"action": "on"}).status_code == 302
        reach = audience(tournament)
        assert reach["staff@example.test"].extra_scopes == {("user", staff.pk)}
    finally:
        aud_mod.AUDIENCE_SOURCES.remove(source)
        aud_mod.ROLE_CHECKS.remove(check)
    client.force_login(UserFactory())
    assert client.post(my_url(tournament), {"action": "on"}).status_code == 403


# --- host-recorded consent ------------------------------------------------------------


def team_post(host_client, team, notify=None, consent=None, email="kid@example.test"):
    url = reverse(
        "tournament:team_edit",
        kwargs={
            "slug": team.league.tournament.slug,
            "abbrev": team.league.abbrev,
            "pk": team.pk,
        },
    )
    data = {
        "name": team.name,
        "token": team_edit_token(team),
        "contacts-TOTAL_FORMS": "1",
        "contacts-INITIAL_FORMS": "0",
        "contacts-0-kind": "member",
        "contacts-0-name": "Kid",
        "contacts-0-email": email,
    }
    if notify:
        data["contacts-0-notify"] = "on"
    if consent:
        data["contacts-0-notify_consent"] = "on"
    return host_client.post(url, data)


@pytest.fixture
def host_client(client, world):
    client.force_login(make_caller("host", world[0]))
    return client


def test_host_recorded_team_consent_stores_who_and_when_and_welcomes_once(host_client, world):
    tournament, league, team = world
    refused = team_post(host_client, team, notify=True)
    assert refused.status_code == 400
    # V2-8: the host is told why, next to the boxes.
    assert b"Tick that the contact agreed" in refused.content
    assert not NotificationOptIn.objects.exists()
    assert not team.contacts.exists()
    team_post(host_client, team)
    assert not NotificationOptIn.objects.exists(), "no tick means no opt-in"

    off_team = TeamFactory(league=league)
    assert team_post(host_client, off_team, notify=True, consent=True).status_code == 302
    row = NotificationOptIn.objects.get()
    assert row.source == "host" and row.recorded_by is not None and row.consent_note
    assert not OutboundEmail.objects.exists(), "no welcome while the setting is off"

    settings_on(tournament)
    on_team = TeamFactory(league=league)
    team_post(host_client, on_team, notify=True, consent=True, email="kid3@example.test")
    welcome = OutboundEmail.objects.get()
    assert welcome.kind == "welcome" and welcome.to_email == "kid3@example.test"
    assert welcome.payload["manage_path"].startswith("/notify/")
    assert "link_path" not in welcome.payload, "a team contact gets no login instructions"
    # V2-14: committees must see the welcome mail of their contacts.
    assert welcome.sport == league.league_type and welcome.team_name == on_team.name
    assert welcome.team_id == on_team.pk and list(welcome.teams.all()) == [on_team]
    assert not welcome.for_referee
    optin = NotificationOptIn.objects.get(email="kid3@example.test")
    assert optins.queue_welcome(optin) is None  # idempotent
    assert OutboundEmail.objects.count() == 1
    # A referee-only address is soccer referee mail.
    RefereeFactory(tournament=tournament, person__email="ref2@example.test", active=True)
    row, _ = optins.record_optin(tournament, "ref2@example.test", source="host")
    mail_row = optins.queue_welcome(row)
    assert mail_row.for_referee and mail_row.sport == "soccer"


def test_the_team_form_cannot_forge_or_restore_a_consent(host_client, world):
    tournament, _, team = world
    team_post(host_client, team, notify=True, consent=True)
    opened = team_edit_token(team)
    optins.opt_out(NotificationOptIn.objects.get())
    contact = team.contacts.get()
    url = reverse(
        "tournament:team_edit",
        kwargs={"slug": tournament.slug, "abbrev": team.league.abbrev, "pk": team.pk},
    )
    response = host_client.post(
        url,
        {
            "token": opened,
            "name": team.name,
            "contacts-TOTAL_FORMS": 1,
            "contacts-INITIAL_FORMS": 1,
            "contacts-0-id": contact.pk,
            "contacts-0-kind": contact.kind,
            "contacts-0-email": contact.email,
            "contacts-0-name": contact.name,
            "contacts-0-notify": "on",
            "contacts-0-notify_consent": "on",
        },
    )
    assert response.status_code == 409, "an old form cannot restore an opted-out address"
    assert optins.has_opted_out(tournament, contact.email)

    # V2-9: the old address's opt-in must not stand in for the new one.
    data = {
        "name": team.name,
        "country": "SK",
        "token": team_edit_token(team),
        "contacts-TOTAL_FORMS": "1",
        "contacts-INITIAL_FORMS": "1",
        "contacts-0-id": contact.pk,
        "contacts-0-team": team.pk,
        "contacts-0-kind": "member",
        "contacts-0-name": "Kid",
        "contacts-0-email": "other@example.test",
        "contacts-0-notify": "on",
    }
    assert host_client.post(url, data).status_code == 400
    assert not NotificationOptIn.objects.filter(email="other@example.test").exists()
    data["contacts-0-notify_consent"] = "on"
    assert host_client.post(url, data).status_code == 302
    assert NotificationOptIn.objects.get(email="other@example.test").source == "host"


# --- host-recorded consent of a referee -------------------------------------------------


def referee_post(host_client, referee, *, email="ref@example.test", **card):
    """Post the person's page with the Referee card's ``notify`` choice and the sign-in e-mail."""
    return post_person_page(
        host_client,
        referee.tournament,
        referee.person,
        card,
        email=email,
        link_account="on" if email else None,
    )


def test_host_recorded_referee_consent_stores_who_when_how_and_welcomes_once(
    host_client, world, client
):
    tournament = world[0]
    referee = RefereeFactory(tournament=tournament)
    assert referee_post(host_client, referee, notify="on").status_code == 400, "no consent tick"
    response = referee_post(host_client, referee, notify="on", notify_consent="on", email="")
    assert response.status_code == 400, "no e-mail"
    assert not NotificationOptIn.objects.exists()

    settings_on(tournament)
    ref_user = UserFactory(email="ref@example.test")
    assert referee_post(host_client, referee, notify="on", notify_consent="on").status_code == 302
    row = NotificationOptIn.objects.get()
    assert row.email == "ref@example.test" and row.source == "host"
    assert row.recorded_by is not None and row.consent_note and row.opted_in_at
    assert OutboundEmail.objects.filter(kind="welcome").count() == 1
    assert LogEntry.objects.filter(content_type__model="notificationoptin").exists()
    # linked now, so the referee is in the audience
    referee.person.refresh_from_db()
    assert referee.person.user == ref_user
    assert audience(tournament)["ref@example.test"].referee_ids == {referee.pk}
    # saving again with the box still ticked records and welcomes nothing more
    referee_post(host_client, referee, notify="on")
    assert NotificationOptIn.objects.count() == 1
    assert OutboundEmail.objects.count() == 1

    # A sign-in e-mail with no account yet: the welcome explains how to sign in.
    second = RefereeFactory(tournament=tournament)
    referee_post(host_client, second, email="ref3@example.test", notify="on", notify_consent="on")
    welcome = OutboundEmail.objects.get(kind="welcome", to_email="ref3@example.test")
    assert "login" in welcome.payload["link_path"]
    assert any("sign in" in line for line in welcome.payload["lines"])
    assert welcome.payload["manage_path"].startswith("/notify/")

    referee_post(host_client, referee)
    assert not NotificationOptIn.objects.get(email="ref@example.test").active, "host unticks"
    referee_post(host_client, referee, notify="on", notify_consent="on")
    assert NotificationOptIn.objects.get(email="ref@example.test").active
    client.force_login(ref_user)
    client.post(my_url(tournament), {"action": "off"})
    assert not NotificationOptIn.objects.get(email="ref@example.test").active, "referee opts out"


# --- enabling shows who is reached ------------------------------------------------------


def test_enabling_shows_counts_first_and_then_welcomes_host_signups(host_client, world):
    tournament, _, team = world
    team_post(host_client, team, notify=True, consent=True)
    url = reverse("tournament:notification_settings", kwargs={"slug": tournament.slug})
    form = {
        "enabled": "on",
        "reminders_enabled": "on",
        "batch_minutes": "10",
    }
    first = host_client.post(url, form)
    assert first.status_code == 200 and b"1 person has opted in" in first.content
    assert not NotificationSettings.objects.filter(enabled=True).exists()
    assert enable_counts(tournament)["welcomes"] == 1
    stale = host_client.post(url, {**form, "confirm_enable": "5"})
    assert stale.status_code == 200, "a stale confirm count is shown again"
    assert not NotificationSettings.objects.filter(enabled=True).exists()
    second = host_client.post(url, {**form, "confirm_enable": "1"})
    assert second.status_code == 302
    assert NotificationSettings.objects.get().enabled
    assert OutboundEmail.objects.filter(kind="welcome").count() == 1


# --- manage link ------------------------------------------------------------------------


@pytest.fixture
def optin(world):
    tournament, _, team = world
    team.contacts.create(email="a@example.test", kind="mentor")
    team.contacts.create(email="other@example.test", kind="mentor")
    return optins.record_optin(tournament, "a@example.test", source="host")[0]


def manage_url(optin):
    return reverse("core:notify_manage", args=[optin.manage_token])


def test_the_manage_link_works_without_a_session(optin, client):
    from core.models import NotificationRecipientState, NotifiedItemState

    html = client.get(manage_url(optin)).content.decode()
    assert "a@example.test" in html and "other@example.test" not in html, "only its own address"
    for method in (client.get, client.post):
        response = method(reverse("core:notify_manage", args=["nope"]))
        assert response.status_code == 200 and b"not valid any more" in response.content

    client.post(manage_url(optin), {"reminders": "on"})
    optin.refresh_from_db()
    assert optin.reminders and not optin.changes and optin.active, "choosing parts"
    NotifiedItemState.objects.create(
        tournament=optin.tournament, email=optin.email, channel="email", item_key="match:1"
    )
    NotificationRecipientState.objects.create(
        tournament=optin.tournament, email=optin.email, channel="email", baselined_at=timezone.now()
    )
    client.post(manage_url(optin), {"action": "optout"})
    optin.refresh_from_db()
    assert not optin.active
    client.post(manage_url(optin), {"reminders": "on", "changes": "on"})
    optin.refresh_from_db()
    assert optin.active and optin.source == "self"
    # V2-3: opting in again forgets the old pending state.
    assert not NotifiedItemState.objects.filter(email=optin.email).exists()
    assert not NotificationRecipientState.objects.filter(email=optin.email).exists()

    strict = Client(enforce_csrf_checks=True)
    response = strict.post(manage_url(optin), {"List-Unsubscribe": "One-Click"})
    assert response.status_code == 200, "one click needs no session or CSRF"
    optin.refresh_from_db()
    assert not optin.active
    entry = LogEntry.objects.filter(
        content_type__model="notificationoptin", object_pk=str(optin.pk)
    ).latest("timestamp")
    assert entry.actor is None and entry.additional_data["via"] == "manage_link"
    assert "manage_token" not in str(entry.changes)

    client.post(manage_url(optin), {"reminders": "on", "changes": "on"})
    t = optin.tournament
    t.is_archived = True
    t.save()
    assert client.post(manage_url(optin), {"action": "optout"}).status_code == 200
    optin.refresh_from_db()
    assert not optin.active, "opting out works on an archived tournament"
    response = client.post(manage_url(optin), {"reminders": "on", "changes": "on"})
    assert response.status_code == 423, "switching on is refused there"
    optin.refresh_from_db()
    assert not optin.active


@override_settings(RATELIMIT_ENABLE=True)
def test_manage_post_is_rate_limited_per_ip(optin, client):
    statuses = [client.post(manage_url(optin), {"reminders": "on"}).status_code for _ in range(31)]
    assert statuses[:30] == [200] * 30 and statuses[30] == 429


def test_reopting_in_drops_queued_reminders_and_changes_but_keeps_sent_mail(world, optin):
    from core.models import NotificationRecipientState

    tournament = optin.tournament
    NotificationRecipientState.objects.create(
        tournament=tournament, email=optin.email, channel="email", baselined_at=timezone.now()
    )
    optins.opt_out(optin)
    queued_change = OutboundEmailFactory(
        tournament=tournament, to_email=optin.email, kind="change", status="queued"
    )
    queued_welcome = OutboundEmailFactory(
        tournament=tournament, to_email=optin.email, kind="welcome", status="queued"
    )
    sent_reminder = OutboundEmailFactory(
        tournament=tournament, to_email=optin.email, kind="reminder", status="sent"
    )
    optins.record_optin(tournament, optin.email, source="self")
    assert not OutboundEmail.objects.filter(pk=queued_change.pk).exists()
    assert OutboundEmail.objects.filter(pk=queued_welcome.pk).exists()
    assert OutboundEmail.objects.filter(pk=sent_reminder.pk).exists()
    assert not NotificationRecipientState.objects.filter(email=optin.email).exists()


# --- archive ------------------------------------------------------------------------------


def test_archiving_drops_queued_deliveries_once_and_keeps_the_optins(world, optin, client):
    from core.notifications.archive import drop_queued_mail

    tournament = optin.tournament
    settings_on(tournament)

    def queue():
        return OutboundEmail.objects.create(
            tournament=tournament, to_email="a@example.test", kind="reminder", subject="s"
        )

    queued = queue()
    drop_queued_mail(tournament)
    queued.refresh_from_db()
    assert queued.status == "dropped" and "archived" in queued.reason
    assert NotificationOptIn.objects.filter(pk=optin.pk).exists()

    client.force_login(make_caller("host", tournament))
    url = reverse("tournament:archive", kwargs={"slug": tournament.slug})
    queued = queue()
    client.post(url, {"archive": "1"})
    queued.refresh_from_db()
    assert queued.status == "dropped", "the archive view calls the purge"
    queued = queue()
    client.post(url, {"archive": "1"})
    queued.refresh_from_db()
    assert queued.status != "dropped", "a repeated archive post does not purge again"


# --- referees who have not activated their account yet (D-W2b-1) ----------------------------


def test_unactivated_referees_are_welcomed_only_when_the_setting_is_on(world):
    from core.tests.factories import PersonFactory

    tournament, _league, _team = world
    settings_on(tournament)
    RefereeFactory(tournament=tournament, person__email="new@example.org")
    assert optins.enroll_unactivated_referees(tournament) == 0, "left out while the setting is off"
    assert not NotificationOptIn.objects.exists()

    settings_on(tournament, email_unactivated_referees=True)
    RefereeFactory(tournament=tournament, person__email="off@example.org", active=False)
    declined = PersonFactory(tournament=tournament, email="no@example.org", status="declined")
    RefereeFactory(tournament=tournament, person=declined)
    RefereeFactory(
        tournament=tournament, person__email="in@example.org", person__user=UserFactory()
    )
    RefereeFactory(tournament=tournament, person__email="out@example.org")
    row, _ = optins.record_optin(tournament, "out@example.org", source="host")
    optins.opt_out(row)
    assert optins.enroll_unactivated_referees(tournament) == 1
    emails = set(NotificationOptIn.objects.values_list("email", flat=True))
    assert emails == {"new@example.org", "out@example.org"}, "never disabled/declined/activated"
    assert NotificationOptIn.objects.get(email="out@example.org").opted_out_at is not None
    assert OutboundEmail.objects.filter(to_email="new@example.org").count() == 1
    assert optins.enroll_unactivated_referees(tournament) == 0  # once
    assert "new@example.org" in audience(tournament)


def _settings_form(**extra):
    return {
        "enabled": "on",
        "reminders_enabled": "on",
        "batch_minutes": "10",
        **extra,
    }


def test_switching_the_referee_setting_on_shows_the_count_confirm_page_first(host_client, world):
    tournament, _league, _team = world
    settings_on(tournament)
    RefereeFactory(tournament=tournament, person__email="one@example.org")
    RefereeFactory(tournament=tournament, person__email="two@example.org")
    url = reverse("tournament:notification_settings", kwargs={"slug": tournament.slug})
    form = _settings_form(email_unactivated_referees="on")
    first = host_client.post(url, form)
    assert first.status_code == 200
    assert b"2 referees without an account yet" in first.content
    assert not NotificationSettings.objects.get().email_unactivated_referees
    assert not NotificationOptIn.objects.exists()
    stale = host_client.post(url, {**form, "confirm_enable": "5"})
    assert stale.status_code == 200
    assert not NotificationOptIn.objects.exists()
    done = host_client.post(url, {**form, "confirm_enable": "2"})
    assert done.status_code == 302
    assert NotificationSettings.objects.get().email_unactivated_referees
    assert NotificationOptIn.objects.count() == 2


def test_switching_notifications_on_counts_the_unactivated_referees_too(host_client, world):
    tournament, _league, _team = world
    RefereeFactory(tournament=tournament, person__email="one@example.org")
    url = reverse("tournament:notification_settings", kwargs={"slug": tournament.slug})
    form = _settings_form(email_unactivated_referees="on")
    first = host_client.post(url, form)
    assert first.status_code == 200 and b"1 referee without an account yet" in first.content
    done = host_client.post(url, {**form, "confirm_enable": "1"})
    assert done.status_code == 302
    assert NotificationOptIn.objects.get().email == "one@example.org"
    assert OutboundEmail.objects.filter(to_email="one@example.org").count() == 1
