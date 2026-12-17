"""Outgoing mails (the old delivery log) and the "Why wasn't I notified?" lookup (#184, PR 4)."""

import pytest
from django.urls import reverse

from core.models import NotificationSettings, OutboundEmail
from core.notifications import optin as optins
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory, UserFactory
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db


@pytest.fixture
def world(client):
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


def login(client, kind, w):
    client.force_login(make_caller(kind, w.tournament))


def test_host_sees_everything_including_follower_addresses(client, world):
    login(client, "host", world)
    html = client.get(world.log).content.decode()
    for needle in ("s@example.test", "r@example.test", "ref@example.test", "stranger@example.test"):
        assert needle in html


def test_a_committee_sees_only_its_sport_and_never_followers(client, world):
    login(client, "soccer.committee", world)
    html = client.get(world.log).content.decode()
    assert "s@example.test" in html
    assert "r@example.test" not in html and "stranger@example.test" not in html
    assert "ref@example.test" in html  # referees.manage in soccer


def test_a_committee_keeps_a_notification_after_its_team_is_deleted(client, world):
    world.soccer.delete()  # allowed; the stored sport keeps the mail in scope
    login(client, "soccer.committee", world)
    assert "s@example.test" in client.get(world.log).content.decode()
    login(client, "rescue.committee", world)
    assert "s@example.test" not in client.get(world.log).content.decode()


def test_log_filters(client, world):
    login(client, "host", world)
    html = client.get(world.log, {"team": world.rescue.pk}).content.decode()
    assert "r@example.test" in html and "s@example.test" not in html
    html = client.get(world.log, {"type": "change"}).content.decode()
    assert "ref@example.test" in html and "r@example.test" not in html


def test_lookup_explains_each_reason(client, world):
    from zoneinfo import ZoneInfo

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


def test_lookup_runs_the_planner_and_shows_tracked_items(client, world):
    import datetime as dt
    from zoneinfo import ZoneInfo

    from core.tests.factories import StageFactory
    from soccer.tests.factories import MatchFactory

    world.tournament.timezone = "Asia/Tokyo"  # UTC+9 all year, so a UTC reading differs
    world.tournament.save(update_fields=["timezone"])
    optins.record_optin(world.tournament, "s@example.test", source="host")
    start = dt.datetime.now(dt.UTC) + dt.timedelta(hours=5)
    MatchFactory(
        stage=StageFactory(league=world.soccer.league, status="open"),
        home_team=world.soccer,
        away_team=TeamFactory(league=world.soccer.league, name="Rivals"),
        scheduled_start=start,
    )
    login(client, "host", world)
    html = client.get(world.lookup, {"email": "s@example.test"}).content.decode()
    assert "Rivals" in html and "reminder due at" in html
    # The item's start, stored as a UTC instant, reads in the tournament's zone.
    assert f"{start.astimezone(ZoneInfo('Asia/Tokyo')):%a %d %b %H:%M} JST" in html


def test_lookup_hides_roles_outside_the_committees_scope(client, world):
    login(client, "soccer.committee", world)
    html = client.get(world.lookup, {"email": "r@example.test"}).content.decode()
    assert "contact of" not in html and "not a team contact" in html


def test_a_viewer_is_refused(client, world):
    login(client, "viewer", world)
    assert client.get(world.log).status_code == 404
    assert client.get(world.lookup).status_code == 404


def test_a_notification_about_teams_of_several_sports_opens_for_each_committee(client, world):
    """It has no single sport, so the log lists it through its teams; its detail page opens
    the same way (it used to answer 404), for a committee of either sport, not for a third."""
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

    for kind in ("soccer.committee", "rescue.committee", "host"):
        login(client, kind, world)
        assert "both@example.test" in client.get(world.log).content.decode()
        response = client.get(detail)
        assert response.status_code == 200, kind
        assert "Rescue, Soccer" in response.content.decode()

    # A mail about only the other sport's team stays closed, and so does a follow confirmation.
    other = OutboundEmail.objects.get(teams=world.rescue, subject=f"for {world.rescue.name}")
    login(client, "soccer.committee", world)
    assert (
        client.get(
            reverse(
                "tournament:mail_detail", kwargs={"slug": world.tournament.slug, "pk": other.pk}
            )
        ).status_code
        == 404
    )
    assert (
        client.get(
            reverse(
                "tournament:mail_detail",
                kwargs={"slug": world.tournament.slug, "pk": world.follow.pk},
            )
        ).status_code
        == 404
    )


def test_a_committee_can_open_the_referee_mail_the_log_lists(client, world):
    """V2-15: listed in the log, so the detail must open too."""
    url = reverse(
        "tournament:mail_detail", kwargs={"slug": world.tournament.slug, "pk": world.ref.pk}
    )
    login(client, "soccer.committee", world)
    assert client.get(url).status_code == 200
    login(client, "rescue.committee", world)
    assert client.get(url).status_code == 404


def test_the_log_says_when_it_is_capped_and_links_only_what_can_be_opened(client, world):
    """V2-17."""
    from django.utils import timezone

    OutboundEmail.objects.filter(pk__in=[world.ref.pk, world.follow.pk]).update(
        sent_at=timezone.now(), status="sent"
    )
    login(client, "host", world)
    html = client.get(world.log).content.decode()
    assert "latest 300" not in html and html.count(">View</a>") == 4
    from core.views import outgoing_mails as views

    old = views.LOG_LIMIT
    views.LOG_LIMIT = 2
    try:
        assert "latest 2" in client.get(world.log).content.decode()
    finally:
        views.LOG_LIMIT = old
    login(client, "soccer.committee", world)
    html = client.get(world.log).content.decode()
    assert html.count(">View</a>") == 2  # its team's row and the referee row; no follower rows


@pytest.mark.parametrize(
    ("active", "account_email", "reachable"),
    [(True, None, True), (False, "ref@example.test", False), (True, "other@example.test", False)],
)
def test_lookup_uses_the_referees_current_delivery_address(
    client, world, active, account_email, reachable
):
    from core.notifications.audience import audience
    from core.tests.factories import UserFactory
    from soccer.tests.factories import RefereeFactory

    referee = RefereeFactory(
        tournament=world.tournament,
        active=active,
        person__email="ref@example.test",
        person__user=UserFactory(email=account_email) if account_email else None,
    )
    optins.record_optin(world.tournament, "ref@example.test", source="self")
    # A disabled referee's person is still an approved volunteer, so their account's address may
    # reach them as one: only the referee seat is checked here.
    reach = audience(world.tournament).get("ref@example.test")
    assert (reach is not None and referee.pk in reach.referee_ids) is reachable
    login(client, "host", world)

    response = client.get(world.lookup, {"email": "ref@example.test"})

    assert response.status_code == 200
    assert bool(response.context["referees"]) is reachable
    if account_email == "other@example.test":
        assert response.context["reasons"]
    if reachable:
        assert referee in response.context["referees"]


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
