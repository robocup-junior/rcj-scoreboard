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


@pytest.mark.sweep
def test_the_log_lists_by_role_and_scope_and_opens_what_it_lists(client, world):
    login(client, "host", world)
    html = client.get(world.log).content.decode()
    for needle in ("s@example.test", "r@example.test", "ref@example.test", "stranger@example.test"):
        assert needle in html, "the host sees everything, follower addresses included"

    login(client, "soccer.committee", world)
    html = client.get(world.log).content.decode()
    assert "s@example.test" in html
    assert "r@example.test" not in html and "stranger@example.test" not in html
    assert "ref@example.test" in html  # referees.manage in soccer

    login(client, "host", world)
    html = client.get(world.log, {"team": world.rescue.pk}).content.decode()
    assert "r@example.test" in html and "s@example.test" not in html
    html = client.get(world.log, {"type": "change"}).content.decode()
    assert "ref@example.test" in html and "r@example.test" not in html

    login(client, "viewer", world)
    assert client.get(world.log).status_code == 404
    assert client.get(world.lookup).status_code == 404

    # V2-15: listed in the log, so the detail must open too.
    url = reverse(
        "tournament:mail_detail", kwargs={"slug": world.tournament.slug, "pk": world.ref.pk}
    )
    login(client, "soccer.committee", world)
    assert client.get(url).status_code == 200
    login(client, "rescue.committee", world)
    assert client.get(url).status_code == 404

    # V2-17: the log says when it is capped and links only what can be opened.
    from django.utils import timezone

    from core.views import outgoing_mails as views

    OutboundEmail.objects.filter(pk__in=[world.ref.pk, world.follow.pk]).update(
        sent_at=timezone.now(), status="sent"
    )
    login(client, "host", world)
    html = client.get(world.log).content.decode()
    assert "latest 300" not in html and html.count(">View</a>") == 4
    old = views.LOG_LIMIT
    views.LOG_LIMIT = 2
    try:
        assert "latest 2" in client.get(world.log).content.decode()
    finally:
        views.LOG_LIMIT = old
    login(client, "soccer.committee", world)
    html = client.get(world.log).content.decode()
    assert html.count(">View</a>") == 2  # its team's row and the referee row; no follower rows

    # A notification about teams of several sports has no single sport, so the log lists it
    # through its teams and its detail page opens for a committee of either sport, not a third.
    mixed = OutboundEmail.objects.create(
        tournament=world.tournament,
        to_email="both@example.test",
        kind="reminder",
        subject="for both sports",
        status="sent",
        payload={"recipient_sports": {"soccer": True, "rescue": True}},
    )
    mixed.teams.add(world.soccer, world.rescue)
    mixed.sport, mixed.team_name = OutboundEmail.sport_and_name([world.soccer, world.rescue])
    mixed.save(update_fields=["sport", "team_name"])
    assert mixed.sport == ""
    detail = reverse(
        "tournament:mail_detail", kwargs={"slug": world.tournament.slug, "pk": mixed.pk}
    )
    for kind in ("soccer.committee", "rescue.committee"):  # the host sees all, as above
        login(client, kind, world)
        assert "both@example.test" in client.get(world.log).content.decode()
        response = client.get(detail)
        assert response.status_code == 200, kind
        assert "Rescue, Soccer" in response.content.decode()
    # A mail about only the other sport's team stays closed, and so does a follow confirmation.
    other = OutboundEmail.objects.get(teams=world.rescue, subject=f"for {world.rescue.name}")
    login(client, "soccer.committee", world)
    for pk in (other.pk, world.follow.pk):
        closed = reverse("tournament:mail_detail", kwargs={"slug": world.tournament.slug, "pk": pk})
        assert client.get(closed).status_code == 404

    world.soccer.delete()  # allowed; the stored sport keeps the mail in scope
    assert "s@example.test" in client.get(world.log).content.decode()
    login(client, "rescue.committee", world)
    assert "s@example.test" not in client.get(world.log).content.decode()


@pytest.mark.sweep
def test_lookup_explains_each_reason_and_shows_tracked_items(client, world):
    import datetime as dt
    from zoneinfo import ZoneInfo

    from core.tests.factories import StageFactory
    from soccer.tests.factories import MatchFactory

    world.tournament.timezone = "Asia/Tokyo"  # UTC+9 all year, so a UTC reading differs
    world.tournament.save(update_fields=["timezone"])
    login(client, "host", world)

    def page(email):
        return client.get(world.lookup, {"email": email}).content.decode()

    assert "not opted in" in page("s@example.test")
    assert "not a team contact" in page("nobody@example.test")
    optin = optins.record_optin(world.tournament, "s@example.test", source="host")[0]
    html = page("s@example.test")
    assert "opted in" in html and "recorded by" not in html
    optins.opt_out(optin)
    tokyo = optin.opted_out_at.astimezone(ZoneInfo("Asia/Tokyo"))
    assert f"They opted out on {tokyo.day} {tokyo:%b %Y %H:%M} JST." in page("s@example.test")
    world.soccer.contacts.all().delete()
    optins.record_optin(world.tournament, "s@example.test", source="self")
    assert "not a team contact" in page("s@example.test")

    world.soccer.contacts.create(email="t@example.test", kind="mentor")
    optins.record_optin(world.tournament, "t@example.test", source="host")
    start = dt.datetime.now(dt.UTC) + dt.timedelta(hours=5)
    MatchFactory(
        stage=StageFactory(league=world.soccer.league, status="open"),
        home_team=world.soccer,
        away_team=TeamFactory(league=world.soccer.league, name="Rivals"),
        scheduled_start=start,
    )
    html = page("t@example.test")
    assert "Rivals" in html and "reminder due at" in html
    # The item's start, stored as a UTC instant, reads in the tournament's zone.
    assert f"{start.astimezone(ZoneInfo('Asia/Tokyo')):%a %-d %b %H:%M} JST" in html


def test_lookup_finds_staff_and_the_items_of_custom_contact_kinds(client, world):
    import datetime as dt

    from django.utils import timezone

    from core.audience import Audience, Directory
    from core.models import TeamEvent
    from core.team_events.writes import publish_events
    from core.teams import contact_kinds

    tournament, email = world.tournament, "staff@example.test"
    contact_kinds.add_kind(tournament, "Coach")
    world.soccer.contacts.create(email="coach@example.test", kind="coach")
    optins.record_optin(tournament, "coach@example.test", source="host")
    staff = make_caller("soccer.committee", tournament)
    staff.email = email
    staff.save(update_fields=["email"])
    start = timezone.now() + dt.timedelta(hours=5)
    event = TeamEvent.objects.create(
        tournament=tournament,
        name="Coaches meeting",
        kind="interview",
        starts_at=start,
        ends_at=start + dt.timedelta(hours=1),
        audience=Audience.from_values(
            ["s:teams:soccer", "c:soccer:coach", f"u:{staff.pk}"], Directory(tournament)
        ).to_json(),
    )
    publish_events(tournament, [event])

    def lookup(role, address):
        login(client, role, world)
        return client.get(world.lookup, {"email": address})

    assert lookup("host", email).context["reasons"] == [
        "They have not opted in: nobody recorded their consent."
    ]
    optins.record_optin(tournament, email, source="self")
    response = lookup("host", email)
    assert response.context["reasons"] == []
    assert [row["title"] for row in response.context["rows"]] == ["Coaches meeting"]

    response = lookup("soccer.committee", "coach@example.test")
    assert [row["title"] for row in response.context["rows"]] == ["Coaches meeting"]


def test_lookup_stays_inside_the_committees_scope(client, world):
    import datetime as dt

    from django.utils import timezone

    from core.audience import Audience, Directory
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
    )
    optin.reminders = False
    optin.save()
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
            "audience": Audience.from_values(
                [f"l:teams:{team.league.pk}", f"c:{team.league.league_type}:mentor"],
                Directory(tournament),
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
