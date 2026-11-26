"""Team events through #184's planner: reminders, changes, publish counts (#435 E5)."""

import datetime as dt

import pytest
from django.utils import timezone

pytest.importorskip("core.notifications.items")  # needs #184
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core.fields.locations import room
from core.models import NotificationSettings, OutboundEmail, ReminderRule, TeamEvent
from core.notifications import optin as optins
from core.notifications.planner import plan_tournament
from core.team_events.notify import affected_recipients, team_event_items
from core.team_events.service import publish_events, set_cancelled
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory, UserFactory

pytestmark = pytest.mark.django_db

UTC = dt.UTC
SECRET = "Jury 2: private note"


def at(hour, minute=0):
    return dt.datetime(2030, 3, 14, hour, minute, tzinfo=UTC)


@pytest.fixture
def world():
    tournament = TournamentFactory(
        timezone="UTC", start_date=dt.date(2030, 3, 14), end_date=dt.date(2030, 3, 16)
    )
    NotificationSettings.objects.create(tournament=tournament, enabled=True, batch_minutes=10)
    # The old tournament lead time: a wildcard rule, everything 30 minutes before.
    ReminderRule.objects.update_or_create(  # the seed's wildcard row, 30 minutes before
        tournament=tournament,
        category="",
        discipline="",
        league=None,
        team=None,
        item_key="",
        defaults={"reminders": [{"before": 30}]},
    )
    league = LeagueFactory(tournament=tournament, abbrev="SO")
    team = TeamFactory(league=league, name="Alpha")
    team.contacts.create(email="a@example.test", kind="mentor")
    optins.record_optin(tournament, "a@example.test", source="host")

    class W:
        pass

    w = W()
    w.tournament, w.league, w.team = tournament, league, team
    return w


def make(w, *, published=True, public=False, lead=None, hour=14, **fields):
    row = TeamEvent.objects.create(
        tournament=w.tournament,
        name="Interview",
        kind="interview",
        starts_at=at(hour),
        ends_at=at(hour, 15),
        staff=SECRET,
        published_at=timezone.now() if published else None,
        public=public,
        **fields,
    )
    row.fields.set([room(w.tournament, "Room B")])
    row.teams.set([w.team])
    if lead is not None:  # the event's own reminders are an item rule
        ReminderRule.objects.create(
            tournament=w.tournament, item_key=f"event:{row.pk}", reminders=[{"before": lead}]
        )
    return row


def plan(w, now):
    return plan_tournament(w.tournament, now)


def deliveries(kind=None):
    qs = OutboundEmail.objects.filter(kind__in=OutboundEmail.NOTIFICATION_KINDS)
    return qs.filter(kind=kind) if kind else qs


def test_draft_events_notify_nobody_and_are_not_items(world):
    make(world, published=False)
    assert team_event_items(world.tournament) == []
    plan(world, at(8))
    plan(world, at(13, 50))
    assert not deliveries()


def test_a_reminder_reads_by_kind_with_the_place_and_never_the_staff_note(world):
    make(world)
    plan(world, at(8))  # baseline
    plan(world, at(13, 30))
    (reminder,) = deliveries("reminder")
    assert reminder.subject == "Reminder: Interview in 30 minutes, Room B"
    assert reminder.payload["lines"] == ["Interview in 30 minutes, Room B."]
    assert SECRET not in str(reminder.payload) and SECRET not in reminder.subject


def test_the_per_event_lead_overrides_the_tournament_lead(world):
    make(world, lead=15)
    plan(world, at(8))
    plan(world, at(13, 30))
    assert not deliveries("reminder")
    plan(world, at(13, 45))
    (reminder,) = deliveries("reminder")
    assert reminder.subject == "Reminder: Interview in 15 minutes, Room B"


def test_a_newly_published_event_is_one_new_line(world):
    plan(world, at(8))  # baseline with nothing
    make(world)
    plan(world, at(9))
    plan(world, at(9, 11))
    (notice,) = deliveries("change")
    assert "Room B" in notice.payload["lines"][0] and "New:" in notice.payload["lines"][0]


def test_publishing_150_slots_is_one_message_per_contact(world):
    plan(world, at(8))
    for index in range(150):
        row = TeamEvent.objects.create(
            tournament=world.tournament,
            name=f"Slot {index}",
            starts_at=at(15) + dt.timedelta(minutes=index),
            ends_at=at(15) + dt.timedelta(minutes=index + 1),
            published_at=timezone.now(),
        )
        row.teams.set([world.team])
    plan(world, at(9))
    plan(world, at(9, 11))
    assert deliveries("change").count() == 1


def test_a_moved_event_is_one_batched_change_and_a_revert_sends_nothing(world):
    row = make(world)
    plan(world, at(8))
    row.starts_at, row.ends_at = at(15), at(15, 15)
    row.save()
    plan(world, at(9))
    row.starts_at, row.ends_at = at(14), at(14, 15)
    row.save()
    plan(world, at(9, 20))
    assert not deliveries("change")
    row.fields.set([room(world.tournament, "Room C")])
    row.save()
    plan(world, at(9, 30))
    plan(world, at(9, 41))
    (notice,) = deliveries("change")
    assert "location changed from Room B to Room C" in notice.payload["lines"][0]


def test_cancelling_gives_one_cancellation_line_and_no_reminder(world):
    row = make(world)
    plan(world, at(8))
    set_cancelled(world.tournament, row, cancelled=True)
    plan(world, at(9))
    plan(world, at(9, 11))
    (notice,) = deliveries("change")
    assert notice.payload["lines"][0].startswith("Cancelled: Interview")
    plan(world, at(13, 30))
    assert not deliveries("reminder")


def test_other_teams_and_followers_of_a_teams_only_event(world):
    other = TeamFactory(league=LeagueFactory(tournament=world.tournament), name="Beta")
    other.contacts.create(email="b@example.test", kind="mentor")
    optins.record_optin(world.tournament, "b@example.test", source="host")
    make(world)
    items = team_event_items(world.tournament)
    assert {i.scope for i in items} == {("team", world.team.pk)}
    assert all(not i.public for i in items)
    plan(world, at(8))
    plan(world, at(13, 30))
    assert {d.to_email for d in deliveries("reminder")} == {"a@example.test"}


def test_public_events_are_flagged_public_for_followers(world):
    make(world, public=True)
    assert all(i.public for i in team_event_items(world.tournament))


def test_publish_counts_and_the_confirm_page(client, world):
    from tests.helpers import make_caller

    client.force_login(make_caller("host", world.tournament))
    host_client = client
    first = make(world, published=False)
    other = TeamFactory(league=world.league, name="Gamma")
    other.contacts.create(email="g@example.test", kind="mentor")
    optins.record_optin(world.tournament, "g@example.test", source="host")
    second = TeamEvent.objects.create(
        tournament=world.tournament, name="Talk", starts_at=at(16), ends_at=at(16, 15)
    )
    second.fields.set([room(world.tournament, "Room B")])
    second.teams.set([other])
    counts = affected_recipients(world.tournament, [first, second])
    assert counts["addresses"] == 2 and counts["teams"] == 2 and counts["batch_minutes"] == 10
    from tests.helpers import publish_items

    preview = host_client.get(
        reverse("tournament:calendar_publish_preview", kwargs={"slug": world.tournament.slug}),
        {"items": f"event:{first.pk},event:{second.pk}"},
    ).json()
    assert preview["notify"]["addresses"] == 2 and preview["notify"]["teams"] == 2
    done = publish_items(host_client, world.tournament, [("event", first.pk), ("event", second.pk)])
    assert done.status_code == 200
    assert not TeamEvent.objects.filter(published_at__isnull=True).exists()


def test_publish_page_says_so_when_notifications_are_off(host_client, tournament, league):
    team = TeamFactory(league=league)
    row = TeamEvent.objects.create(
        tournament=tournament,
        name="x",
        starts_at=at(10),
        ends_at=at(11),
    )
    row.teams.set([team])
    assert affected_recipients(tournament, [row]) is None
    preview = host_client.get(
        reverse("tournament:calendar_publish_preview", kwargs={"slug": tournament.slug}),
        {"items": f"event:{row.pk}"},
    ).json()
    assert preview["items"] and preview["notify"] is None


def test_the_provider_query_count_is_flat(world):
    make(world)
    team_event_items(world.tournament)
    with CaptureQueriesContext(connection) as few:
        team_event_items(world.tournament)
    for _ in range(20):
        make(world)
    with CaptureQueriesContext(connection) as many:
        team_event_items(world.tournament)
    assert len(many) == len(few)


def test_an_archived_tournament_plans_nothing(world):
    make(world)
    plan(world, at(8))
    world.tournament.is_archived = True
    world.tournament.save(update_fields=["is_archived"])
    assert plan(world, at(13, 30)) == [] and not deliveries()


# --- the people running an event (#435, decision 2026-10-29) -----------------------------


def staff_referee(w, email="ref@example.test", *, optin=True):
    from soccer.tests.factories import RefereeFactory

    referee = RefereeFactory(
        tournament=w.tournament,
        person__user=UserFactory(email=email),
        person__first_name="Rita",
        person__last_name="Ref",
    )
    if optin:
        optins.record_optin(w.tournament, email, source="host")
    return referee


def test_a_linked_referee_running_an_event_is_an_item_on_their_seat(world):
    referee = staff_referee(world)
    row = make(world)
    row.staff_referees.add(referee)
    scopes = {i.scope for i in team_event_items(world.tournament)}
    assert scopes == {("team", world.team.pk), ("referee", referee.pk)}


def test_an_account_running_an_event_counts_through_its_referee_seat(world):
    referee = staff_referee(world)
    row = make(world)
    row.staff_users.add(referee.person.user)
    assert ("referee", referee.pk) in {i.scope for i in team_event_items(world.tournament)}
    stranger = UserFactory()
    row.staff_users.add(stranger)  # an account with no referee seat is a user seat instead
    scopes = {i.scope for i in team_event_items(world.tournament)}
    assert ("user", stranger.pk) in scopes and ("referee", referee.pk) in scopes


def test_staff_get_the_reminder_and_the_change_notice_like_teams_do(world):
    referee = staff_referee(world)
    row = make(world)
    row.staff_referees.add(referee)
    plan(world, at(8))
    plan(world, at(13, 30))
    reminders = {d.to_email: d for d in deliveries("reminder")}
    assert set(reminders) == {"a@example.test", "ref@example.test"}
    mine = reminders["ref@example.test"]
    assert mine.for_referee and mine.subject == "Reminder: Interview in 30 minutes, Room B"
    assert SECRET not in str(mine.payload) and "Alpha" not in str(mine.payload)
    row.fields.set([room(world.tournament, "Room C")])
    row.save()
    plan(world, at(13, 31))
    plan(world, at(13, 45))
    notices = {d.to_email: d for d in deliveries("change")}
    assert set(notices) == {"a@example.test", "ref@example.test"}
    assert (
        "location changed from Room B to Room C" in notices["ref@example.test"].payload["lines"][0]
    )


def test_staff_without_an_opt_in_get_nothing(world):
    referee = staff_referee(world, optin=False)
    row = make(world)
    row.staff_referees.add(referee)
    plan(world, at(8))
    plan(world, at(13, 30))
    assert {d.to_email for d in deliveries("reminder")} == {"a@example.test"}


def test_staff_who_switched_reminders_off_still_get_change_notices(world):
    referee = staff_referee(world, optin=False)
    optins.record_optin(
        world.tournament, "ref@example.test", source="self", reminders=False, changes=True
    )
    row = make(world)
    row.staff_referees.add(referee)
    plan(world, at(8))
    row.fields.set([room(world.tournament, "Room C")])
    row.save()
    plan(world, at(9))
    plan(world, at(9, 11))
    plan(world, at(13, 30))
    assert {d.to_email for d in deliveries("reminder")} == {"a@example.test"}
    assert "ref@example.test" in {d.to_email for d in deliveries("change")}


def test_a_draft_or_cancelled_event_tells_staff_what_it_tells_teams(world):
    referee = staff_referee(world)
    draft = make(world, published=False)
    draft.staff_referees.add(referee)
    assert team_event_items(world.tournament) == []
    publish_events(world.tournament, [draft])
    plan(world, at(8))
    set_cancelled(world.tournament, draft, cancelled=True)
    plan(world, at(9))
    assert not deliveries("change")  # a cancel is told at Publish, like any change
    publish_events(world.tournament, [draft])
    plan(world, at(10))
    plan(world, at(10, 11))
    assert {d.to_email for d in deliveries("change")} == {"a@example.test", "ref@example.test"}
    plan(world, at(13, 30))
    assert not deliveries("reminder")


def test_publish_counts_include_the_staff_addresses_once(world):
    referee = staff_referee(world)
    row = make(world)
    row.staff_referees.add(referee)
    counts = affected_recipients(world.tournament, [row])
    assert counts["addresses"] == 2 and counts["staff"] == 1


# --- volunteer and staff accounts (#435 / #184, decision 2026-10-29 late) ---------------------


def staff_account(w, email="vol@example.test", *, optin=True):
    from core.models import Person

    user = UserFactory(email=email)
    Person.objects.create(tournament=w.tournament, user=user, first_name="V", last_name="O")
    if optin:
        optins.record_optin(w.tournament, email, source="host")
    return user


def test_an_account_running_an_event_gets_reminders_and_changes_with_its_own_opt_in(world):
    user = staff_account(world)
    row = make(world)
    row.staff_users.add(user)
    assert ("user", user.pk) in {i.scope for i in team_event_items(world.tournament)}
    plan(world, at(8))
    row.fields.set([room(world.tournament, "Room C")])
    row.save()
    plan(world, at(9))
    plan(world, at(9, 11))
    plan(world, at(13, 30))
    assert "vol@example.test" in {d.to_email for d in deliveries("change")}
    assert "vol@example.test" in {d.to_email for d in deliveries("reminder")}


def test_an_account_without_an_opt_in_is_not_told(world):
    user = staff_account(world, optin=False)
    make(world).staff_users.add(user)
    plan(world, at(8))
    plan(world, at(13, 30))
    assert {d.to_email for d in deliveries("reminder")} == {"a@example.test"}


def test_the_account_may_toggle_its_own_emails_and_a_stranger_may_not(world, client):
    user = staff_account(world, optin=False)
    stranger = UserFactory()
    url = reverse("tournament:my_notifications", kwargs={"slug": world.tournament.slug})
    client.force_login(user)
    assert client.post(url, {"action": "on"}).status_code == 302
    assert optins.has_active_optin(world.tournament, user.email)
    client.force_login(stranger)
    assert client.post(url, {"action": "on"}).status_code == 404


def test_a_host_records_an_accounts_consent_and_it_welcomes_at_once(client, world):
    from tests.helpers import make_caller

    user = staff_account(world, optin=False)
    make(world)  # something published: the welcome mail waits for the first publish
    client.force_login(make_caller("host", world.tournament))
    url = reverse("tournament:team_event_people", kwargs={"slug": world.tournament.slug})
    assert client.post(url, {f"notify_{user.pk}": "on"}).status_code == 400
    assert not optins.has_active_optin(world.tournament, user.email)
    response = client.post(url, {f"notify_{user.pk}": "on", f"consent_{user.pk}": "on"})
    assert response.status_code == 302
    assert optins.has_active_optin(world.tournament, user.email)
    welcome = deliveries("welcome").get()
    assert welcome.to_email == user.email and "sign in" in " ".join(welcome.payload["lines"])
    assert client.get(url).status_code == 200
