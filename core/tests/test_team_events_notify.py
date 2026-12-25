"""Team events through #184's planner: reminders, changes, publish counts (#435 E5)."""

import datetime as dt

import pytest
from django.utils import timezone

pytest.importorskip("core.notifications.items")  # needs #184
from django.urls import reverse

from core.fields.locations import room
from core.models import NotifiedItemState, OutboundEmail, TeamEvent
from core.notifications import optin as optins
from core.notifications import outbox
from core.notifications.planner import plan_tournament
from core.notifications.render import render_delivery
from core.team_events.notify import affected_recipients, team_event_items
from core.team_events.writes import publish_events, set_cancelled
from core.tests.factories import LeagueFactory, TeamFactory, UserFactory
from core.tests.team_events_notify_helpers import SECRET, at, build_world, make
from tests.facets import facet
from tests.world import module_world

pytestmark = pytest.mark.django_db

world = module_world(build_world)


def plan(w, now):
    return plan_tournament(w.tournament, now)


def deliveries(kind=None):
    qs = OutboundEmail.objects.filter(kind__in=OutboundEmail.NOTIFICATION_KINDS)
    return qs.filter(kind=kind) if kind else qs


@pytest.mark.sweep
def test_reminders_who_gets_them_how_they_read_and_which_lead_wins(world):
    """Every facet starts from the same world (a team of one contact who opted in)."""
    with facet("a draft notifies nobody; others and followers of a teams-only event are not told"):
        make(world, published=False)
        assert team_event_items(world.tournament) == []
        plan(world, at(8))
        plan(world, at(9))
        assert not deliveries()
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

    with facet("a reminder has the name, the start and the place, never the staff note", world):
        make(world)
        plan(world, at(8))  # baseline
        plan(world, at(13, 30))
        (reminder,) = deliveries("reminder")
        assert reminder.subject == "Reminder: Interview at Thu 14 Mar 14:00 UTC"
        assert reminder.lines == ["Interview, Thu 14 Mar 14:00 UTC, Room B."]
        assert SECRET not in str(reminder.payload) and SECRET not in reminder.subject
        # An archived tournament plans nothing more.
        world.tournament.is_archived = True
        world.tournament.save(update_fields=["is_archived"])
        assert plan(world, at(13, 50)) == []
        assert deliveries().count() == 1

    with facet("the per-event lead overrides the tournament lead"):
        make(world, lead=15)
        plan(world, at(8))
        plan(world, at(13, 30))
        assert not deliveries("reminder")
        plan(world, at(13, 45))
        (reminder,) = deliveries("reminder")
        assert reminder.subject == "Reminder: Interview at Thu 14 Mar 14:00 UTC"


@pytest.mark.sweep
def test_changes_a_new_event_a_move_a_revert_and_a_cancellation(world, settings):
    with facet("a newly published event is one new line; a whole slot sheet is one message"):
        plan(world, at(8))  # baseline with nothing
        make(world)
        plan(world, at(9))
        plan(world, at(9, 11))
        (notice,) = deliveries("change")
        assert "Room B" in notice.lines[0] and "New:" in notice.lines[0]
        for index in range(4):  # many slots published at once, not one mail per slot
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

    with facet("a moved event is one batched change and a revert sends nothing", world):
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
        assert "Location: Room B → Room C" in notice.lines[0]
        # The HTML e-mail strikes the old location through and puts the new one in bold.
        rendered = render_delivery(notice)
        assert "Location: Room B → Room C" in rendered.plain
        assert '<s style="color: #777;">Room B</s> &rarr; <strong>Room C</strong>' in rendered.html

    with facet("cancelling gives one cancellation line and no reminder"):
        row = make(world)
        plan(world, at(8))
        set_cancelled(world.tournament, row, cancelled=True)
        plan(world, at(9))
        plan(world, at(9, 11))
        (notice,) = deliveries("change")
        assert notice.lines[0].startswith("Cancelled: Interview")
        plan(world, at(13, 30))
        assert not deliveries("reminder")


def test_a_changed_end_is_told_but_not_to_a_state_from_before_ends_were_tracked(world):
    row = make(world)
    plan(world, at(8))
    state = NotifiedItemState.objects.get()
    for fp in (state.notified_fp, state.current_fp):
        fp.pop("end", None)
    state.save()
    plan(world, at(8, 1))
    plan(world, at(8, 12))
    assert not deliveries("change")
    row.ends_at = at(16)
    row.save()
    plan(world, at(9))
    plan(world, at(9, 11))
    (line,) = deliveries("change").get().lines
    assert line.endswith("Ends: Thu 14 Mar 14:15 UTC → Thu 14 Mar 16:00 UTC")


def test_a_waiting_reminder_of_a_changed_item_goes_to_every_team(world, settings):
    settings.PUBLIC_BASE_URL = "https://scoreboard.example"
    row = make(world)
    beta = TeamFactory(league=world.league, name="Beta")
    beta.contacts.create(email="b@example.test", kind="mentor")
    optins.record_optin(world.tournament, "b@example.test", source="host")
    row.teams.add(beta)
    plan(world, at(8))
    plan(world, at(13, 30))
    row.fields.set([room(world.tournament, "Room C")])

    assert outbox.drain(at(13, 31)).sent == 2

    sent = {mail.to_email: mail.payload for mail in deliveries("reminder")}
    assert {email: [part["scope"] for part in p["parts"]] for email, p in sent.items()} == {
        "a@example.test": [["team", world.team.pk]],
        "b@example.test": [["team", beta.pk]],
    }
    assert all("Room C" in p["parts"][0]["line"] for p in sent.values())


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


@pytest.mark.sweep
def test_staff_running_an_event_are_items_get_reminders_and_changes_by_their_opt_in(world):
    with facet("a referee or an account running an event is an item on their seat"):
        referee = staff_referee(world)
        row = make(world)
        row.staff_referees.add(referee)
        scopes = {i.scope for i in team_event_items(world.tournament)}
        assert scopes == {("team", world.team.pk), ("referee", referee.pk)}
        # An account counts through its referee seat; one with no seat is a user seat.
        row.staff_users.add(referee.person.user)
        stranger = UserFactory()
        row.staff_users.add(stranger)
        scopes = {i.scope for i in team_event_items(world.tournament)}
        assert ("user", stranger.pk) in scopes and ("referee", referee.pk) in scopes

    with facet("staff get the reminder and the change notice like teams do"):
        referee = staff_referee(world)
        user = staff_account(world)
        row = make(world)
        row.staff_referees.add(referee)
        row.staff_users.add(user)
        plan(world, at(8))
        plan(world, at(13, 30))
        reminders = {d.to_email: d for d in deliveries("reminder")}
        assert set(reminders) == {"a@example.test", "ref@example.test", "vol@example.test"}
        mine = reminders["ref@example.test"]
        assert mine.for_referee and mine.subject == "Reminder: Interview at Thu 14 Mar 14:00 UTC"
        assert SECRET not in str(mine.payload) and "Alpha" not in str(mine.payload)
        row.fields.set([room(world.tournament, "Room C")])
        row.save()
        plan(world, at(13, 31))
        plan(world, at(13, 45))
        notices = {d.to_email: d for d in deliveries("change")}
        assert set(notices) == {"a@example.test", "ref@example.test", "vol@example.test"}
        assert "Location: Room B → Room C" in notices["ref@example.test"].lines[0]

    with facet("staff without an opt-in get nothing; reminders off still get changes"):
        nobody = staff_referee(world, "nobody@example.test", optin=False)
        silent = staff_account(world, "silent@example.test", optin=False)
        make(world).staff_referees.add(nobody)
        referee = staff_referee(world, optin=False)
        optin, _ = optins.record_optin(world.tournament, "ref@example.test", source="self")
        optin.reminders = False
        optin.save()
        row = make(world)
        row.staff_referees.add(referee)
        row.staff_users.add(silent)
        plan(world, at(8))
        row.fields.set([room(world.tournament, "Room C")])
        row.save()
        plan(world, at(9))
        plan(world, at(9, 11))
        plan(world, at(13, 30))
        assert {d.to_email for d in deliveries("reminder")} == {"a@example.test"}
        assert "ref@example.test" in {d.to_email for d in deliveries("change")}
        sent = {d.to_email for d in deliveries()}
        assert not {"nobody@example.test", "silent@example.test"} & sent

    with facet("a draft or cancelled event tells staff what it tells teams"):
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


def staff_account(w, email="vol@example.test", *, optin=True):
    from core.models import Person

    user = UserFactory(email=email)
    Person.objects.create(tournament=w.tournament, user=user, first_name="V", last_name="O")
    if optin:
        optins.record_optin(w.tournament, email, source="host")
    return user


def test_an_account_toggles_its_own_emails_and_a_host_records_its_consent(world, client):
    from tests.helpers import make_caller

    user = staff_account(world, optin=False)
    stranger = UserFactory()
    url = reverse("tournament:my_notifications", kwargs={"slug": world.tournament.slug})
    client.force_login(user)
    assert client.post(url, {"action": "on"}).status_code == 302
    assert optins.has_active_optin(world.tournament, user.email)
    client.force_login(stranger)
    assert client.post(url, {"action": "on"}).status_code == 404

    # The host records another account's consent and it welcomes at once.
    other = staff_account(world, "other@example.test", optin=False)
    make(world)  # something published: the welcome mail waits for the first publish
    client.force_login(make_caller("host", world.tournament))
    people = reverse("tournament:team_event_people", kwargs={"slug": world.tournament.slug})
    assert client.post(people, {f"notify_{other.pk}": "on"}).status_code == 400
    assert not optins.has_active_optin(world.tournament, other.email)
    response = client.post(people, {f"notify_{other.pk}": "on", f"consent_{other.pk}": "on"})
    assert response.status_code == 302
    assert optins.has_active_optin(world.tournament, other.email)
    welcome = deliveries("welcome").get()
    assert welcome.to_email == other.email and "sign in" in " ".join(welcome.lines)
