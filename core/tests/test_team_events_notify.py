"""Team events through #184's planner: reminders, changes, publish counts (#435 E5)."""

import datetime as dt

import pytest

pytest.importorskip("core.notifications.items")  # needs #184
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core.models import NotificationDelivery, NotificationSettings, TeamEvent
from core.notifications import optin as optins
from core.notifications.planner import plan_tournament
from core.team_events import set_cancelled
from core.team_events_notify import affected_recipients, team_event_items
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory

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
    NotificationSettings.objects.create(
        tournament=tournament, enabled=True, reminder_lead_minutes=30, batch_minutes=10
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


def make(w, *, visibility="teams", lead=None, hour=14, **fields):
    row = TeamEvent.objects.create(
        tournament=w.tournament,
        name="Interview",
        kind="interview",
        starts_at=at(hour),
        ends_at=at(hour, 15),
        place="Room B",
        staff=SECRET,
        visibility=visibility,
        reminder_lead_minutes=lead,
        **fields,
    )
    row.teams.set([w.team])
    return row


def plan(w, now):
    return plan_tournament(w.tournament, now)


def deliveries(kind=None):
    qs = NotificationDelivery.objects.all()
    return qs.filter(kind=kind) if kind else qs


def test_draft_events_notify_nobody_and_are_not_items(world):
    make(world, visibility="draft")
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
            place="Room B",
            visibility="teams",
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
    row.place = "Room C"
    row.save()
    plan(world, at(9, 30))
    plan(world, at(9, 41))
    (notice,) = deliveries("change")
    assert "place changed from Room B to Room C" in notice.payload["lines"][0]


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
    assert {d.email for d in deliveries("reminder")} == {"a@example.test"}


def test_public_events_are_flagged_public_for_followers(world):
    make(world, visibility="public")
    assert all(i.public for i in team_event_items(world.tournament))


def test_publish_counts_and_the_confirm_page(client, world):
    from tests.helpers import make_caller

    client.force_login(make_caller("host", world.tournament))
    host_client = client
    first = make(world, visibility="draft")
    other = TeamFactory(league=world.league, name="Gamma")
    other.contacts.create(email="g@example.test", kind="mentor")
    optins.record_optin(world.tournament, "g@example.test", source="host")
    second = TeamEvent.objects.create(
        tournament=world.tournament, name="Talk", starts_at=at(16), ends_at=at(16, 15), place="R"
    )
    second.teams.set([other])
    counts = affected_recipients(world.tournament, [first, second], "teams")
    assert counts["addresses"] == 2 and counts["teams"] == 2 and counts["batch_minutes"] == 10
    page = reverse("tournament:team_event_publish", kwargs={"slug": world.tournament.slug})
    html = host_client.get(page).content.decode()
    assert "notifies about 2 addresses" in html
    host_client.post(page, {"visibility": "teams"})
    assert set(TeamEvent.objects.values_list("visibility", flat=True)) == {"teams"}


def test_publish_page_says_so_when_notifications_are_off(host_client, tournament, league):
    team = TeamFactory(league=league)
    row = TeamEvent.objects.create(
        tournament=tournament,
        name="x",
        starts_at=at(10),
        ends_at=at(11),
        place="R",
    )
    row.teams.set([team])
    assert affected_recipients(tournament, [row], "teams") is None
    page = reverse("tournament:team_event_publish", kwargs={"slug": tournament.slug})
    assert "Notifications are off" in host_client.get(page).content.decode()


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
