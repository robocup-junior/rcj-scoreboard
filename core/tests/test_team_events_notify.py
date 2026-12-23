"""Team events through #184's planner: reminders, changes, publish counts (#435 E5)."""

import datetime as dt

import pytest
from django.utils import timezone

pytest.importorskip("core.notifications.items")  # needs #184
from django.urls import reverse

from core.fields.locations import room
from core.models import OutboundEmail, TeamEvent
from core.notifications import optin as optins
from core.notifications.planner import plan_tournament
from core.notifications.render import render_delivery
from core.team_events.notify import affected_recipients, team_event_items
from core.team_events.writes import publish_events, set_cancelled
from core.tests.factories import LeagueFactory, TeamFactory, UserFactory
from core.tests.team_events_notify_helpers import SECRET, at, build_world, make
from tests.world import module_world

pytestmark = pytest.mark.django_db

world = module_world(build_world)


def plan(w, now):
    return plan_tournament(w.tournament, now)


def deliveries(kind=None):
    qs = OutboundEmail.objects.filter(kind__in=OutboundEmail.NOTIFICATION_KINDS)
    return qs.filter(kind=kind) if kind else qs


def test_who_a_published_event_notifies_and_drafts_notify_nobody(world):
    make(world, published=False)
    assert team_event_items(world.tournament) == []
    plan(world, at(8))
    plan(world, at(9))
    assert not deliveries()
    # Other teams and followers of a teams-only event are not told.
    other = TeamFactory(league=LeagueFactory(tournament=world.tournament), name="Beta")
    other.contacts.create(email="b@example.test", kind="mentor")
    optins.record_optin(world.tournament, "b@example.test", source="host")
    published = make(world)
    items = team_event_items(world.tournament)
    assert {i.scope for i in items} == {("team", world.team.pk)}
    assert all(not i.public for i in items)
    published.public = True
    published.save()
    assert all(i.public for i in team_event_items(world.tournament))
    plan(world, at(13, 30))
    assert {d.to_email for d in deliveries("reminder")} == {"a@example.test"}


def test_a_reminder_reads_by_kind_with_the_place_and_never_the_staff_note(world):
    make(world)
    plan(world, at(8))  # baseline
    plan(world, at(13, 30))
    (reminder,) = deliveries("reminder")
    assert reminder.subject == "Reminder: Interview in 30 minutes, Room B"
    assert reminder.payload["lines"] == ["Interview in 30 minutes, Room B."]
    assert SECRET not in str(reminder.payload) and SECRET not in reminder.subject
    # An archived tournament plans nothing more.
    world.tournament.is_archived = True
    world.tournament.save(update_fields=["is_archived"])
    assert plan(world, at(13, 50)) == []
    assert deliveries().count() == 1


def test_the_per_event_lead_overrides_the_tournament_lead(world):
    make(world, lead=15)
    plan(world, at(8))
    plan(world, at(13, 30))
    assert not deliveries("reminder")
    plan(world, at(13, 45))
    (reminder,) = deliveries("reminder")
    assert reminder.subject == "Reminder: Interview in 15 minutes, Room B"


def test_a_newly_published_event_is_one_new_line_and_many_slots_are_one_message(world):
    plan(world, at(8))  # baseline with nothing
    make(world)
    plan(world, at(9))
    plan(world, at(9, 11))
    (notice,) = deliveries("change")
    assert "Room B" in notice.payload["lines"][0] and "New:" in notice.payload["lines"][0]
    for index in range(10):  # a whole slot sheet published at once, not one mail per slot
        row = TeamEvent.objects.create(
            tournament=world.tournament,
            name=f"Slot {index}",
            starts_at=at(15) + dt.timedelta(minutes=index),
            ends_at=at(15) + dt.timedelta(minutes=index + 1),
            published_at=timezone.now(),
        )
        row.teams.set([world.team])
    plan(world, at(10))
    plan(world, at(10, 11))
    assert deliveries("change").count() == 2


def test_a_moved_event_is_one_batched_change_and_a_revert_sends_nothing(world, settings):
    settings.PUBLIC_BASE_URL = "https://scoreboard.example"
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
    assert "Location: Room B → Room C" in notice.payload["lines"][0]
    # The HTML e-mail strikes the old location through and puts the new one in bold.
    rendered = render_delivery(notice)
    assert "Location: Room B → Room C" in rendered.plain
    assert '<s style="color: #777;">Room B</s> &rarr; <strong>Room C</strong>' in rendered.html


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
    staffed = make(world, hour=17)
    staffed.staff_referees.add(staff_referee(world))
    assert affected_recipients(world.tournament, [staffed])["addresses"] == 2
    assert affected_recipients(world.tournament, [staffed])["staff"] == 1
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


def test_a_referee_or_account_running_an_event_is_an_item_on_their_seat(world):
    referee = staff_referee(world)
    row = make(world)
    row.staff_referees.add(referee)
    scopes = {i.scope for i in team_event_items(world.tournament)}
    assert scopes == {("team", world.team.pk), ("referee", referee.pk)}
    # An account running it counts through its referee seat; one with no seat is a user seat.
    row.staff_users.add(referee.person.user)
    stranger = UserFactory()
    row.staff_users.add(stranger)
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
    assert "Location: Room B → Room C" in notices["ref@example.test"].payload["lines"][0]


def test_staff_without_an_opt_in_get_nothing_and_reminders_off_still_get_changes(world):
    nobody = staff_referee(world, "nobody@example.test", optin=False)
    make(world).staff_referees.add(nobody)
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
    assert "nobody@example.test" not in {d.to_email for d in deliveries()}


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
    silent = staff_account(world, "silent@example.test", optin=False)
    row.staff_users.add(silent)
    assert ("user", user.pk) in {i.scope for i in team_event_items(world.tournament)}
    plan(world, at(8))
    row.fields.set([room(world.tournament, "Room C")])
    row.save()
    plan(world, at(9))
    plan(world, at(9, 11))
    plan(world, at(13, 30))
    assert "vol@example.test" in {d.to_email for d in deliveries("change")}
    assert "vol@example.test" in {d.to_email for d in deliveries("reminder")}
    assert "silent@example.test" not in {d.to_email for d in deliveries()}, "no opt-in, not told"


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
