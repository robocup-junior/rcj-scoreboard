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

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _base_url():
    cache.clear()
    with override_settings(PUBLIC_BASE_URL="https://x.example.test"):
        yield


@pytest.fixture
def world():
    tournament = TournamentFactory()
    league = LeagueFactory(tournament=tournament)
    team = TeamFactory(league=league)
    # The welcome mail waits for the host's first publish (Q6a): one published match here.
    MatchFactory(stage=StageFactory(league=league))
    return tournament, league, team


def settings_on(tournament):
    return NotificationSettings.objects.update_or_create(
        tournament=tournament, defaults={"enabled": True}
    )[0]


def my_url(tournament):
    return reverse("tournament:my_notifications", kwargs={"slug": tournament.slug})


def test_a_contact_without_an_optin_is_not_in_the_audience(world):
    tournament, _, team = world
    team.contacts.create(email="m@example.test", kind="member")
    assert audience(tournament) == {}


def test_optin_matches_contacts_and_referees_and_ignores_strangers(world):
    tournament, _, team = world
    team.contacts.create(email="m@example.test", kind="mentor")
    ref_user = UserFactory(email="ref@example.test")
    referee = RefereeFactory(tournament=tournament, person__user=ref_user)
    for email in ("m@example.test", "ref@example.test", "nobody@example.test"):
        optins.record_optin(tournament, email, source="host")
    reach = audience(tournament)
    assert set(reach) == {"m@example.test", "ref@example.test"}
    assert reach["m@example.test"].team_ids == {team.pk}
    assert reach["ref@example.test"].referee_ids == {referee.pk}
    referee.active = False
    referee.save()
    # Still an approved person with an account, but no longer a referee seat.
    assert audience(tournament)["ref@example.test"].referee_ids == set()


def test_optin_survives_deleting_and_recreating_the_contact(world):
    tournament, _, team = world
    team.contacts.create(email="m@example.test", kind="mentor")
    optins.record_optin(tournament, "m@example.test", source="host")
    team.contacts.all().delete()
    assert audience(tournament) == {}
    team.contacts.create(email="M@example.test", kind="mentor")
    assert set(audience(tournament)) == {"m@example.test"}


def test_self_optin_for_a_contact_and_toggle_off(world, client):
    tournament, _, team = world
    user = UserFactory()
    team.contacts.create(email=user.email, kind="mentor")
    client.force_login(user)
    assert client.post(my_url(tournament), {"action": "on"}).status_code == 302
    row = NotificationOptIn.objects.get()
    assert row.source == "self" and row.active
    client.post(my_url(tournament), {"action": "off"})
    row.refresh_from_db()
    assert not row.active


def test_self_optin_for_a_linked_referee(world, client):
    tournament, _, _ = world
    user = UserFactory()
    RefereeFactory(tournament=tournament, person__user=user)
    client.force_login(user)
    assert client.post(my_url(tournament), {"action": "on"}).status_code == 302
    assert NotificationOptIn.objects.filter(email=user.email).exists()


def test_a_crafted_post_for_another_address_is_refused(world, client):
    tournament, _, team = world
    user = UserFactory()
    team.contacts.create(email=user.email, kind="mentor")
    client.force_login(user)
    response = client.post(my_url(tournament), {"action": "on", "email": "victim@example.test"})
    assert response.status_code == 403
    assert not NotificationOptIn.objects.exists()


def test_someone_with_no_role_here_is_refused(world, client):
    tournament, _, _ = world
    client.force_login(UserFactory())
    assert client.post(my_url(tournament), {"action": "on"}).status_code == 404


# --- host-recorded consent ------------------------------------------------------------


def team_post(host_client, team, notify=None, consent=None, existing=None):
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
        "contacts-0-email": "kid@example.test",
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


def test_host_ticking_notify_without_consent_is_refused(host_client, world):
    response = team_post(host_client, world[2], notify=True)
    assert response.status_code == 400
    # V2-8: the host is told why, next to the boxes.
    assert b"Tick that the contact agreed" in response.content
    assert not NotificationOptIn.objects.exists()
    assert not world[2].contacts.exists()


def test_host_recorded_consent_stores_who_and_when_and_queues_no_welcome_while_off(
    host_client, world
):
    team = world[2]
    assert team_post(host_client, team, notify=True, consent=True).status_code == 302
    row = NotificationOptIn.objects.get()
    assert row.source == "host" and row.recorded_by is not None and row.consent_note
    assert not OutboundEmail.objects.exists()


def test_host_recorded_consent_queues_exactly_one_welcome_when_on(host_client, world):
    tournament, _, team = world
    settings_on(tournament)
    team_post(host_client, team, notify=True, consent=True)
    welcome = OutboundEmail.objects.get()
    assert welcome.kind == "welcome" and welcome.to_email == "kid@example.test"
    assert welcome.payload["manage_path"].startswith("/notify/")
    optin = NotificationOptIn.objects.get()
    assert optins.queue_welcome(optin) is None  # idempotent
    assert OutboundEmail.objects.count() == 1


def test_old_team_form_cannot_restore_an_opted_out_address(host_client, world):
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
    assert response.status_code == 409
    assert optins.has_opted_out(tournament, contact.email)


def test_no_tick_means_no_optin(host_client, world):
    team_post(host_client, world[2])
    assert not NotificationOptIn.objects.exists()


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


def test_host_ticking_notify_on_a_referee_without_consent_is_refused(host_client, world):
    referee = RefereeFactory(tournament=world[0])
    assert referee_post(host_client, referee, notify="on").status_code == 400
    assert not NotificationOptIn.objects.exists()


def test_host_ticking_notify_on_a_referee_without_an_email_is_refused(host_client, world):
    referee = RefereeFactory(tournament=world[0])
    response = referee_post(host_client, referee, notify="on", notify_consent="on", email="")
    assert response.status_code == 400
    assert not NotificationOptIn.objects.exists()


def test_host_recorded_referee_consent_stores_who_when_how_and_welcomes_once(host_client, world):
    tournament = world[0]
    settings_on(tournament)
    ref_user = UserFactory(email="ref@example.test")
    referee = RefereeFactory(tournament=tournament)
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


def test_host_unticking_withdraws_the_referees_consent_and_the_referee_can_switch_off(
    host_client, world, client
):
    tournament = world[0]
    user = UserFactory(email="ref@example.test")
    referee = RefereeFactory(tournament=tournament)
    referee_post(host_client, referee, notify="on", notify_consent="on")
    referee_post(host_client, referee)
    assert not NotificationOptIn.objects.get().active
    referee_post(host_client, referee, notify="on", notify_consent="on")
    assert NotificationOptIn.objects.get().active
    client.force_login(user)
    client.post(my_url(tournament), {"action": "off"})
    assert not NotificationOptIn.objects.get().active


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
    second = host_client.post(url, {**form, "confirm_enable": "1"})
    assert second.status_code == 302
    assert NotificationSettings.objects.get().enabled
    assert OutboundEmail.objects.filter(kind="welcome").count() == 1


def test_a_stale_confirm_count_is_shown_again(host_client, world):
    tournament = world[0]
    url = reverse("tournament:notification_settings", kwargs={"slug": tournament.slug})
    form = {
        "enabled": "on",
        "batch_minutes": "10",
        "confirm_enable": "5",
    }
    assert host_client.post(url, form).status_code == 200


# --- manage link ------------------------------------------------------------------------


@pytest.fixture
def optin(world):
    tournament, _, team = world
    team.contacts.create(email="a@example.test", kind="mentor")
    team.contacts.create(email="other@example.test", kind="mentor")
    return optins.record_optin(tournament, "a@example.test", source="host")[0]


def manage_url(optin):
    return reverse("core:notify_manage", args=[optin.manage_token])


def test_manage_page_shows_only_its_own_address(optin, client):
    html = client.get(manage_url(optin)).content.decode()
    assert "a@example.test" in html and "other@example.test" not in html


def test_one_click_unsubscribe_needs_no_session_or_csrf(optin):
    strict = Client(enforce_csrf_checks=True)
    response = strict.post(manage_url(optin), {"List-Unsubscribe": "One-Click"})
    assert response.status_code == 200
    optin.refresh_from_db()
    assert not optin.active


def test_one_click_is_audited_without_an_actor_and_marked(optin, client):
    client.post(manage_url(optin), {"List-Unsubscribe": "One-Click"})
    entry = LogEntry.objects.filter(
        content_type__model="notificationoptin", object_pk=str(optin.pk)
    ).latest("timestamp")
    assert entry.actor is None and entry.additional_data["via"] == "manage_link"
    assert "manage_token" not in str(entry.changes)


def test_an_unknown_token_gets_a_neutral_page(client):
    for method in (client.get, client.post):
        response = method(reverse("core:notify_manage", args=["nope"]))
        assert response.status_code == 200 and b"not valid any more" in response.content


def test_choosing_parts_and_switching_back_on(optin, client):
    client.post(manage_url(optin), {"reminders": "on"})
    optin.refresh_from_db()
    assert optin.reminders and not optin.changes and optin.active
    client.post(manage_url(optin), {"action": "optout"})
    optin.refresh_from_db()
    assert not optin.active
    client.post(manage_url(optin), {"reminders": "on", "changes": "on"})
    optin.refresh_from_db()
    assert optin.active and optin.source == "self"


def test_opting_out_works_on_an_archived_tournament_but_switching_on_is_refused(optin, client):
    t = optin.tournament
    t.is_archived = True
    t.save()
    assert client.post(manage_url(optin), {"action": "optout"}).status_code == 200
    optin.refresh_from_db()
    assert not optin.active
    response = client.post(manage_url(optin), {"reminders": "on", "changes": "on"})
    assert response.status_code == 423
    optin.refresh_from_db()
    assert not optin.active


@override_settings(RATELIMIT_ENABLE=True)
def test_manage_post_is_rate_limited_per_ip(optin, client):
    statuses = [client.post(manage_url(optin), {"reminders": "on"}).status_code for _ in range(31)]
    assert statuses[:30] == [200] * 30 and statuses[30] == 429


# --- archive ------------------------------------------------------------------------------


def test_archiving_drops_queued_deliveries_and_keeps_the_optins(world, optin):
    tournament = optin.tournament
    settings_on(tournament)
    queued = OutboundEmail.objects.create(
        tournament=tournament, to_email="a@example.test", kind="reminder", subject="s"
    )
    from core.notifications.archive import purge_for_archive

    purge_for_archive(tournament)
    queued.refresh_from_db()
    assert queued.status == "dropped" and "archived" in queued.reason
    assert NotificationOptIn.objects.filter(pk=optin.pk).exists()


def test_the_archive_view_calls_the_purge(world, optin, client):
    tournament = optin.tournament
    settings_on(tournament)
    queued = OutboundEmail.objects.create(
        tournament=tournament, to_email="a@example.test", kind="reminder", subject="s"
    )
    client.force_login(make_caller("host", tournament))
    client.post(reverse("tournament:archive", kwargs={"slug": tournament.slug}), {"archive": "1"})
    queued.refresh_from_db()
    assert queued.status == "dropped"


def test_a_repeated_archive_post_does_not_purge_again(world, optin, client):
    tournament = optin.tournament
    settings_on(tournament)
    client.force_login(make_caller("host", tournament))
    url = reverse("tournament:archive", kwargs={"slug": tournament.slug})
    client.post(url, {"archive": "1"})
    queued = OutboundEmail.objects.create(
        tournament=tournament, to_email="a@example.test", kind="reminder", subject="s"
    )
    client.post(url, {"archive": "1"})
    queued.refresh_from_db()
    assert queued.status != "dropped"


# --- referees by login email, no login needed; the welcome explains it (#184) --------------


def test_a_referee_with_only_a_login_email_is_in_the_audience(world):
    tournament = world[0]
    referee = RefereeFactory(tournament=tournament, person__email="ref@example.test")
    optins.record_optin(tournament, "ref@example.test", source="host")
    assert audience(tournament)["ref@example.test"].referee_ids == {referee.pk}


def test_host_consent_with_a_known_login_email_welcomes_at_once_with_login_and_stop_links(
    host_client, world
):
    tournament = world[0]
    settings_on(tournament)
    referee = RefereeFactory(tournament=tournament)
    referee_post(host_client, referee, notify="on", notify_consent="on")
    welcome = OutboundEmail.objects.get(kind="welcome")
    assert welcome.to_email == "ref@example.test"
    assert (
        welcome.payload["link_path"].endswith("/login/") or "login" in welcome.payload["link_path"]
    )
    assert any("sign in" in line for line in welcome.payload["lines"])
    assert welcome.payload["manage_path"].startswith("/notify/")
    assert audience(tournament)["ref@example.test"].referee_ids == {referee.pk}


def test_a_team_contacts_welcome_has_no_login_instructions(host_client, world):
    tournament, _, team = world
    settings_on(tournament)
    team_post(host_client, team, notify=True, consent=True)
    welcome = OutboundEmail.objects.get(kind="welcome")
    assert "link_path" not in welcome.payload


def test_audience_sources_and_role_checks_open_the_toggle_to_other_accounts(world, client):
    from core.notifications import audience as aud_mod

    tournament = world[0]
    tournament.is_public = True  # the account has no link of its own here
    tournament.save(update_fields=["is_public"])
    user = UserFactory(email="staff@example.test")
    settings_on(tournament)
    calls = []
    source = lambda t: [("staff@example.test", ("user", user.pk))]  # noqa: E731
    check = lambda u, t: u.pk == user.pk  # noqa: E731
    aud_mod.AUDIENCE_SOURCES.append(source)
    aud_mod.ROLE_CHECKS.append(check)
    try:
        client.force_login(user)
        assert client.post(my_url(tournament), {"action": "on"}).status_code == 302
        reach = audience(tournament)
        assert reach["staff@example.test"].extra_scopes == {("user", user.pk)}
        assert calls == []
    finally:
        aud_mod.AUDIENCE_SOURCES.remove(source)
        aud_mod.ROLE_CHECKS.remove(check)
    client.force_login(UserFactory())
    assert client.post(my_url(tournament), {"action": "on"}).status_code == 403


def test_changing_a_contacts_email_needs_the_consent_tick_for_the_new_address(host_client, world):
    """V2-9: the old address's opt-in must not stand in for the new one."""
    tournament, _, team = world
    team_post(host_client, team, notify=True, consent=True)
    contact = team.contacts.get()
    url = reverse(
        "tournament:team_edit",
        kwargs={"slug": tournament.slug, "abbrev": team.league.abbrev, "pk": team.pk},
    )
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


def test_a_welcome_mail_is_scoped_to_its_teams_sport_and_referee_flag(host_client, world):
    """V2-14: committees must see the welcome mail of their contacts."""
    tournament, _, team = world
    settings_on(tournament)
    team_post(host_client, team, notify=True, consent=True)
    welcome = OutboundEmail.objects.get(kind="welcome")
    assert welcome.sport == team.league.league_type and welcome.team_name == team.name
    assert welcome.team_id == team.pk and list(welcome.teams.all()) == [team]
    assert not welcome.for_referee
    # A referee-only address is soccer referee mail.
    referee = RefereeFactory(tournament=tournament, person__email="ref2@example.test", active=True)
    row, _ = optins.record_optin(tournament, "ref2@example.test", source="host")
    mail_row = optins.queue_welcome(row)
    assert mail_row.for_referee and mail_row.sport == "soccer" and referee.pk


# --- V2-3: opting in again forgets the old pending and unsent items ------------------------


def test_switching_back_on_from_the_manage_page_forgets_the_pending_state(optin, client):
    from core.models import NotificationRecipientState, NotifiedItemState

    NotifiedItemState.objects.create(
        tournament=optin.tournament, email=optin.email, channel="email", item_key="match:1"
    )
    NotificationRecipientState.objects.create(
        tournament=optin.tournament, email=optin.email, channel="email", baselined_at=timezone.now()
    )
    client.post(manage_url(optin), {"action": "optout"})
    client.post(manage_url(optin), {"reminders": "on", "changes": "on"})
    assert not NotifiedItemState.objects.filter(email=optin.email).exists()
    assert not NotificationRecipientState.objects.filter(email=optin.email).exists()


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


def test_a_host_switching_emails_on_again_on_the_persons_page_reactivates(world):
    tournament, _, team = world
    team.contacts.create(email="back@example.test", kind="mentor")
    optins.record_optin(tournament, "back@example.test", source="host")
    optins.apply_host_choice(
        tournament, "back@example.test", notify=False, recorded_by=None, note=""
    )
    assert not optins.has_active_optin(tournament, "back@example.test")
    optins.apply_host_choice(
        tournament, "back@example.test", notify=True, recorded_by=None, note="agreed again"
    )
    assert optins.has_active_optin(tournament, "back@example.test")


# --- D-W2b-1: referees who have not activated their account yet -------------------------------


def _enable(tournament, **fields):
    return NotificationSettings.objects.update_or_create(
        tournament=tournament, defaults={"enabled": True, **fields}
    )[0]


def test_unactivated_referees_are_left_out_while_the_setting_is_off(world):
    tournament, _league, _team = world
    _enable(tournament)
    RefereeFactory(tournament=tournament, person__email="new@example.org")
    assert optins.enroll_unactivated_referees(tournament) == 0
    assert not NotificationOptIn.objects.exists()


def test_unactivated_referees_get_a_welcome_when_the_setting_is_on(world):
    tournament, _league, _team = world
    _enable(tournament, email_unactivated_referees=True)
    RefereeFactory(tournament=tournament, person__email="New@Example.org")
    assert optins.enroll_unactivated_referees(tournament) == 1
    assert NotificationOptIn.objects.get().email == "new@example.org"
    assert OutboundEmail.objects.filter(to_email="new@example.org").count() == 1
    assert optins.enroll_unactivated_referees(tournament) == 0  # once
    assert "new@example.org" in audience(tournament)


def test_disabled_rejected_activated_and_opted_out_referees_are_never_emailed(world):
    from core.tests.factories import PersonFactory

    tournament, _league, _team = world
    _enable(tournament, email_unactivated_referees=True)
    RefereeFactory(tournament=tournament, person__email="off@example.org", active=False)
    declined = PersonFactory(tournament=tournament, email="no@example.org", status="declined")
    RefereeFactory(tournament=tournament, person=declined)
    RefereeFactory(
        tournament=tournament, person__email="in@example.org", person__user=UserFactory()
    )
    RefereeFactory(tournament=tournament, person__email="out@example.org")
    row, _ = optins.record_optin(tournament, "out@example.org", source="host")
    optins.opt_out(row)
    assert optins.enroll_unactivated_referees(tournament) == 0
    assert set(NotificationOptIn.objects.values_list("email", flat=True)) == {"out@example.org"}
    assert NotificationOptIn.objects.get().opted_out_at is not None


def _settings_form(**extra):
    return {
        "enabled": "on",
        "reminders_enabled": "on",
        "batch_minutes": "10",
        **extra,
    }


def test_switching_the_referee_setting_on_shows_the_count_confirm_page_first(host_client, world):
    tournament, _league, _team = world
    _enable(tournament)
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
