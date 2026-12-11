"""Notification consent details follow the viewer's current recipient scope."""

import pytest

from core.notifications import optin as optins
from core.tests.factories import TeamFactory, UserFactory
from core.tests.test_notifications_log import login
from core.tests.test_notifications_log import world as world

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("role", ["host", "soccer.committee", "rescue.committee"])
@pytest.mark.parametrize("active", [False, True])
def test_lookup_consent_details_stay_inside_the_committees_scope(client, world, role, active):
    recorder = UserFactory(email="rescue-consent-recorder@example.test")
    note = "Recorded on the Rescue registration sheet"
    optin, _ = optins.record_optin(
        world.tournament,
        "r@example.test",
        source="host",
        recorded_by=recorder,
        note=note,
        reminders=False,
        changes=True,
    )
    if not active:
        optins.opt_out(optin)
    login(client, role, world)

    response = client.get(world.lookup, {"email": "r@example.test"})

    assert response.status_code == 200
    html = response.content.decode()
    if role == "soccer.committee":
        assert response.context["optin"] is None
        assert note not in html and recorder.email not in html
        assert "They opted out" not in html and "They have not opted in" not in html
        assert "Wants:" not in html
    else:
        assert response.context["optin"].pk == optin.pk
        assert note in html and recorder.email in html
        assert "Wants:" in html


def test_lookup_hides_current_consent_after_role_removal_but_keeps_authorized_history(
    client, world
):
    optins.record_optin(
        world.tournament, "s@example.test", source="host", note="Private updated consent"
    )
    world.soccer.contacts.all().delete()
    login(client, "soccer.committee", world)

    response = client.get(world.lookup, {"email": "s@example.test"})

    assert response.status_code == 200
    assert response.context["optin"] is None
    assert "Private updated consent" not in response.content.decode()
    assert [mail.subject for mail in response.context["deliveries"]] == [f"for {world.soccer.name}"]


def test_lookup_rows_only_show_items_of_the_viewers_sport(client, world):
    import datetime as dt

    from core.tests.factories import StageFactory
    from rescue.tests.factories import RescueRunFactory
    from soccer.tests.factories import MatchFactory

    both = "both@example.test"
    world.soccer.contacts.create(email=both, kind="mentor")
    world.rescue.contacts.create(email=both, kind="mentor")
    optins.record_optin(world.tournament, both, source="host")
    later = dt.datetime.now(dt.UTC) + dt.timedelta(hours=5)
    MatchFactory(
        stage=StageFactory(league=world.soccer.league, status="open"),
        home_team=world.soccer,
        away_team=TeamFactory(league=world.soccer.league, name="Soccer Rivals"),
        scheduled_start=later,
    )
    RescueRunFactory(
        stage=StageFactory(league=world.rescue.league, status="open"),
        team=world.rescue,
        start_time=later,
    )

    for role, seen, hidden in (
        ("host", {"Soccer Rivals", "Rescue run"}, set()),
        ("soccer.committee", {"Soccer Rivals"}, {"Rescue run"}),
        ("rescue.committee", {"Rescue run"}, {"Soccer Rivals"}),
    ):
        login(client, role, world)
        titles = " | ".join(
            r["title"] for r in client.get(world.lookup, {"email": both}).context["rows"]
        )
        assert all(t in titles for t in seen), (role, titles)
        assert not any(t in titles for t in hidden), (role, titles)


def test_lookup_rows_keep_a_mentor_only_event_for_the_teams_committee(client, world):
    """An event told only to a team's mentors is tracked under ``("team_mentor", id)``; the
    committee of that team's sport still sees it, the other sport's committee does not."""
    import datetime as dt

    from django.utils import timezone

    from core import audience as aud
    from core.team_events.writes import save_team_event

    tournament, team = world.tournament, world.soccer
    optins.record_optin(tournament, "s@example.test", source="host")
    start = timezone.now() + dt.timedelta(hours=5)
    saved = save_team_event(
        tournament,
        {
            "name": "Mentor interview",
            "kind": "interview",
            "starts_at": start,
            "ends_at": start + dt.timedelta(hours=1),
            "new_room": "Hall",
            "audience": aud.from_values(
                [f"l:teams:{team.league.pk}", f"c:{team.league.league_type}:mentor"], tournament
            ),
        },
        confirm=True,
    )
    saved.published_at = timezone.now()
    saved.save(update_fields=["published_at"])

    for role, shown in (
        ("host", True),
        ("soccer.committee", True),
        ("rescue.committee", False),
    ):
        login(client, role, world)
        titles = [
            r["title"]
            for r in client.get(world.lookup, {"email": "s@example.test"}).context["rows"]
        ]
        assert any("Mentor interview" in t for t in titles) is shown, (role, titles)
