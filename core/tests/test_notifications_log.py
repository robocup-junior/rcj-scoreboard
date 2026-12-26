"""Outgoing mails (the old delivery log) and the "Why wasn't I notified?" lookup (#184, PR 4)."""

import pytest
from django.urls import reverse

from core.models import NotificationSettings, OutboundEmail
from core.notifications import optin as optins
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory, UserFactory
from tests.helpers import make_caller
from tests.world import module_world

pytestmark = pytest.mark.django_db


def build_world():
    tournament = TournamentFactory()
    NotificationSettings.objects.create(tournament=tournament, enabled=True)
    so = LeagueFactory(tournament=tournament, abbrev="SO", league_type="soccer")
    rl = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    soccer_team, rescue_team = TeamFactory(league=so), TeamFactory(league=rl)
    soccer_team.contacts.create(email="s@example.test", kind="mentor")
    rescue_team.contacts.create(email="r@example.test", kind="mentor")
    for team, email in ((soccer_team, "s@example.test"), (rescue_team, "r@example.test")):
        d = OutboundEmail.objects.create(
            tournament=tournament,
            to_email=email,
            kind="reminder",
            subject=f"for {team.name}",
            status="sent",
            payload={"recipient_sports": {team.league.league_type: True}},
        )
        d.teams.add(team)
        d.sport, d.team_name = OutboundEmail.sport_and_name([team])
        d.save(update_fields=["sport", "team_name"])
    ref = OutboundEmail.objects.create(
        tournament=tournament,
        to_email="ref@example.test",
        kind="change",
        subject="ref",
        for_referee=True,
    )
    follow = OutboundEmail.objects.create(
        tournament=tournament, to_email="stranger@example.test", kind="follow_confirm", subject="f"
    )

    class W:
        pass

    w = W()
    w.__dict__.update(
        tournament=tournament, soccer=soccer_team, rescue=rescue_team, ref=ref, follow=follow
    )
    w.log = reverse("tournament:mail_outgoing", kwargs={"slug": tournament.slug})
    w.lookup = reverse("tournament:notification_lookup", kwargs={"slug": tournament.slug})
    return w


world = module_world(build_world)


def login(client, kind, w):
    client.force_login(make_caller(kind, w.tournament))


def test_lookup_stays_inside_the_committees_scope(client, world):
    import datetime as dt

    from django.utils import timezone

    from core import audience as aud
    from core.notifications.audience import audience
    from core.team_events.writes import save_team_event
    from core.tests.factories import StageFactory
    from rescue.tests.factories import RescueRunFactory
    from soccer.tests.factories import MatchFactory, RefereeFactory

    def lookup(email):
        return client.get(world.lookup, {"email": email})

    login(client, "soccer.committee", world)
    html = lookup("r@example.test").content.decode()
    assert "contact of" not in html and "not a team contact" in html, "roles outside the scope"

    # Consent details of a rescue contact, as a host, the rescue and the soccer committee.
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
    for role in ("host", "soccer.committee", "rescue.committee"):
        login(client, role, world)
        response = lookup("r@example.test")
        assert response.status_code == 200
        html = response.content.decode()
        if role == "soccer.committee":
            assert response.context["optin"] is None, role
            assert note not in html and recorder.email not in html, role
            assert "They opted out" not in html and "They have not opted in" not in html, role
            assert "Wants:" not in html, role
        else:
            assert response.context["optin"].pk == optin.pk, role
            assert note in html and recorder.email in html, role
            assert "Wants:" in html, role

    # Items are listed only for the viewer's sport.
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
        titles = " | ".join(r["title"] for r in lookup(both).context["rows"])
        assert all(t in titles for t in seen), (role, titles)
        assert not any(t in titles for t in hidden), (role, titles)

    # An event told only to a team's mentors is tracked under ("team_mentor", id); the committee
    # of that team's sport still sees it, the other sport's committee does not.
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
            "audience": aud.from_values(
                [f"l:teams:{team.league.pk}", f"c:{team.league.league_type}:mentor"], tournament
            ),
        },
        confirm=True,
    )
    saved.published_at = timezone.now()
    saved.save(update_fields=["published_at"])
    for role, shown in (("host", True), ("soccer.committee", True), ("rescue.committee", False)):
        login(client, role, world)
        titles = [r["title"] for r in lookup("s@example.test").context["rows"]]
        assert any("Mentor interview" in t for t in titles) is shown, (role, titles)

    # The referee's current delivery address decides whether the lookup finds their seat.
    login(client, "host", world)
    cases = (
        ("ref1@example.test", True, None, True),
        ("ref2@example.test", False, "ref2@example.test", False),
        ("ref3@example.test", True, "other@example.test", False),
    )
    for email, active, account_email, reachable in cases:
        referee = RefereeFactory(
            tournament=world.tournament,
            active=active,
            person__email=email,
            person__user=UserFactory(email=account_email) if account_email else None,
        )
        optins.record_optin(world.tournament, email, source="self")
        # A disabled referee's person is still an approved volunteer, so their account's address
        # may reach them as one: only the referee seat is checked here.
        reach = audience(world.tournament).get(email)
        assert (reach is not None and referee.pk in reach.referee_ids) is reachable, email
        response = lookup(email)
        assert response.status_code == 200
        assert bool(response.context["referees"]) is reachable, email
        if account_email == "other@example.test":
            assert response.context["reasons"]
        if reachable:
            assert referee in response.context["referees"]

    # A committee loses the current consent once the contact is gone, but keeps the history.
    optins.record_optin(
        world.tournament, "s@example.test", source="host", note="Private updated consent"
    )
    world.soccer.contacts.all().delete()
    login(client, "soccer.committee", world)
    response = lookup("s@example.test")
    assert response.context["optin"] is None
    assert "Private updated consent" not in response.content.decode()
    assert [mail.subject for mail in response.context["deliveries"]] == [f"for {world.soccer.name}"]
