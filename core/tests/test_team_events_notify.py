"""Team events through #184's planner: reminders, changes, publish counts (#435 E5)."""

import pytest

pytest.importorskip("core.notifications.items")  # needs #184
from django.urls import reverse

from core.fields.locations import room
from core.models import OutboundEmail, TeamEvent
from core.notifications import optin as optins
from core.notifications.planner import plan_tournament
from core.team_events.notify import affected_recipients
from core.tests.factories import TeamFactory, UserFactory
from core.tests.team_events_notify_helpers import at, build_world, make
from tests.world import module_world

pytestmark = pytest.mark.django_db

world = module_world(build_world)


def plan(w, now):
    return plan_tournament(w.tournament, now)


def deliveries(kind=None):
    qs = OutboundEmail.objects.filter(kind__in=OutboundEmail.NOTIFICATION_KINDS)
    return qs.filter(kind=kind) if kind else qs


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
    assert welcome.to_email == other.email and "sign in" in " ".join(welcome.payload["lines"])
