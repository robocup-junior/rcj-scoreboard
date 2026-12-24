"""Team and referee calendar feeds and the pages that hand them out (#411)."""

import datetime as dt
from zoneinfo import ZoneInfo

import pytest
from auditlog.models import LogEntry
from django.core import mail
from django.core.cache import cache
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from core.fields.locations import room
from core.ical import links
from core.ical.models import CalendarExportLink
from core.models import Stage, StageEntry, StageRound, TeamContact, TeamEvent
from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TeamFactory,
    UserFactory,
    make_event_block,
)
from core.tests.ical_team_referee_helpers import contact_client, feed
from documents.portal import portal_url
from rescue.tests.factories import RescueRunFactory
from soccer.models import Match, ScheduleTemplate
from soccer.tests.factories import (
    MatchFactory,
    MatchRefereeFactory,
    PersonAvailabilityFactory,
    RefereeFactory,
    report_match,
)

pytestmark = pytest.mark.django_db

LONDON = ZoneInfo("Europe/London")


@pytest.fixture(autouse=True)
def _fresh_cache():
    cache.clear()


@pytest.fixture
def world(tournament):
    ScheduleTemplate.objects.get_or_create(
        tournament=tournament, defaults={"default_match_duration": dt.timedelta(minutes=20)}
    )
    league = LeagueFactory(tournament=tournament, abbrev="SIR")
    stage = StageFactory(league=league, status=Stage.Status.OPEN)
    start = dt.datetime.combine(tournament.start_date, dt.time(10), tzinfo=LONDON)
    mine = TeamFactory(league=league, name="Mine")
    rival = TeamFactory(league=league, name="Rival")
    other = TeamFactory(league=league, name="Someone Else")
    match = MatchFactory(
        stage=stage,
        scheduled_start=start,
        home_team=mine,
        away_team=rival,
        comment="STAFF NOTE do not share",
    )
    unrelated = MatchFactory(
        stage=stage, scheduled_start=start + dt.timedelta(hours=1), home_team=other, away_team=rival
    )
    return {
        "t": tournament,
        "league": league,
        "stage": stage,
        "start": start,
        "mine": mine,
        "rival": rival,
        "other": other,
        "match": match,
        "unrelated": unrelated,
    }


def calendar_url(team):
    return reverse(
        "portal:calendar", kwargs={"slug": team.league.tournament.slug, "team_pk": team.pk}
    )


def overview(client, team):
    return client.get(portal_url(team)).content.decode()


def team_link(world, team=None):
    return links.get_or_create_link(world["t"], "team", team=team or world["mine"])[0]


def fresh_feed(link):
    """The feed as it is rebuilt after the minute it is cached for."""
    cache.clear()
    return feed(link)


def _block(world, name, kind, league=None, **extra):
    t = world["t"]
    return make_event_block(
        tournament=t,
        name=name,
        date=t.start_date,
        starts_at=dt.time(12),
        ends_at=dt.time(13),
        kind=kind,
        league=league,
        grid_after="restart" if kind == "blocked" else "",
        **extra,
    )


def _team_event(world, name, published=True, *, teams=(), leagues=(), referees=(), **extra):
    start = dt.datetime.combine(world["t"].start_date, dt.time(15), tzinfo=LONDON)
    event = TeamEvent.objects.create(
        tournament=world["t"],
        name=name,
        starts_at=extra.pop("starts_at", start),
        ends_at=extra.pop("ends_at", start + dt.timedelta(minutes=25)),
        published_at=timezone.now() if published else None,
        public=extra.pop("public", False),
        staff=extra.pop("staff", ""),
        **extra,
    )
    event.fields.set([room(world["t"], "Room B")])
    event.teams.set(teams)
    event.leagues.set(leagues)
    event.staff_referees.set(referees)
    return event


def test_the_team_feed(world):
    """One team's feed as the world grows: its public rows only, what is left out, rescue runs,
    a pending Swiss row, event blocks and scoped calendar events."""
    t, league = world["t"], world["league"]
    link = team_link(world)
    response, events = feed(link)
    assert response.status_code == 200
    assert len(events) == 1
    event = events[0]
    assert str(event["SUMMARY"]) == "Soccer vs Rival"
    assert event["DTSTART"].dt == world["start"].astimezone(dt.UTC)
    assert event["DTEND"].dt > event["DTSTART"].dt
    assert str(event["UID"]).startswith("match-")

    # It leaks no referees, results, contacts or staff notes.
    referee = RefereeFactory(tournament=t, person__first_name="Zelda", person__last_name="Refman")
    MatchRefereeFactory(match=world["match"], referee=referee)
    report_match(world["match"], 7, 3)
    TeamContact.objects.create(team=world["mine"], email="secretcontact@example.org", name="Mum")
    text = fresh_feed(link)[0].content.decode()
    for needle in ("Zelda", "Refman", "secretcontact", "STAFF NOTE", "7 : 3", "7:3", "Mum"):
        assert needle not in text, needle
    assert "Soccer vs Rival" in text

    # Cancelled and internal matches and other teams' matches are left out.
    for hours, extra in ((2, {"status": Match.Status.CANCELLED}), (3, {"visibility": "internal"})):
        MatchFactory(
            stage=world["stage"],
            scheduled_start=world["start"] + dt.timedelta(hours=hours),
            home_team=world["mine"],
            away_team=world["rival"],
            **extra,
        )
    assert len(fresh_feed(link)[1]) == 1
    _, other_events = feed(team_link(world, world["other"]))
    assert len(other_events) == 1 and "Someone Else" not in str(other_events[0]["SUMMARY"])

    # Rescue runs.
    rescue = StageFactory(
        league=LeagueFactory(tournament=t, league_type="rescue", abbrev="RL"),
        league_app="rescue",
        stage_type="line",
        status=Stage.Status.OPEN,
    )
    team = TeamFactory(league=rescue.league, name="Rescuers")
    run = RescueRunFactory(stage=rescue, team=team, start_time=world["start"])
    _, run_events = feed(team_link(world, team))
    assert [str(e["SUMMARY"]) for e in run_events] == [f"Rescue run {run.reference}"]
    assert run_events[0]["DTEND"].dt > run_events[0]["DTSTART"].dt

    # A pending Swiss row has no opponent, and a window.
    swiss = StageFactory(league=league, status=Stage.Status.OPEN, stage_type="swiss")
    StageEntry.objects.create(stage=swiss, team=world["mine"], seed=1, status="active")
    round_ = StageRound.objects.create(stage=swiss, index=3, paired_at=None)
    MatchFactory(
        stage=swiss,
        stage_round=round_,
        scheduled_start=world["start"] + dt.timedelta(hours=4),
        home_team=None,
        away_team=None,
    )
    pending = [e for e in fresh_feed(link)[1] if "to be decided" in str(e["SUMMARY"])]
    assert len(pending) == 1
    assert "Rival" not in str(pending[0]["SUMMARY"])
    assert str(pending[0]["UID"]).startswith("round-")

    # Lunch and blocked periods, for its league only; draft, staff-only and soft ones never.
    other_league = LeagueFactory(tournament=t, abbrev="OTH")
    _block(world, "Lunch", "lunch")
    _block(world, "Ceremony", "blocked", league=league)
    _block(world, "Other league ceremony", "blocked", league=other_league)
    _block(world, "VIP visit", "blocked", public=False)
    _block(world, "Staff lunch", "lunch", public=False)
    _block(world, "Ceremony for all", "blocked")
    teams_only = _block(world, "Briefing break", "blocked")
    teams_only.published_at = timezone.now()
    teams_only.save(update_fields=["published_at"])
    _block(world, "Open day", "info", public=True)
    _block(world, "Staff briefing", "info", public=False)
    _block(world, "Soft thing", "soft", public=True)
    names = {str(e["SUMMARY"]) for e in fresh_feed(link)[1]}
    assert {"Lunch", "Ceremony", "Ceremony for all", "Briefing break", "Open day"} <= names
    gone = {"Other league ceremony", "VIP visit", "Staff lunch", "Staff briefing", "Soft thing"}
    assert names.isdisjoint(gone)

    # Scoped calendar events: the scope decides, and a migrated block keeps its UID.
    _team_event(world, "Opening briefing", True)  # the whole competition
    _team_event(world, "Soccer talk", True, disciplines="soccer")
    _team_event(world, "Rescue talk", True, disciplines="rescue")
    _team_event(world, "Draft talk", False, disciplines="soccer")
    _team_event(world, "Migrated lunch", True, kind="lunch", external_ref={"event_block_id": 77})
    _team_event(world, "Soft event", True, kind="soft")
    # Events of the team, public ones of the league, with a real end and no staff note.
    mine = _team_event(world, "Interview", True, teams=[world["mine"]], staff="Jury 2 SECRET")
    _team_event(world, "Awards", True, public=True, leagues=[league])
    _team_event(world, "Draft", False, teams=[world["mine"]])
    _team_event(world, "Called off", True, teams=[world["mine"]], status="cancelled")
    _team_event(world, "Theirs", True, teams=[world["other"]])
    _team_event(world, "Other league", True, leagues=[other_league])
    _, events = fresh_feed(link)
    by_name = {str(e["SUMMARY"]): e for e in events}
    assert {"Opening briefing", "Soccer talk", "Migrated lunch", "Interview", "Awards"} <= set(
        by_name
    )
    absent = {"Rescue talk", "Draft talk", "Soft event", "Draft", "Called off", "Theirs"}
    assert not absent & set(by_name)
    assert "Other league" not in by_name
    assert "block-77@" in str(by_name["Migrated lunch"]["UID"])
    interview = by_name["Interview"]
    assert interview["DTEND"].dt - interview["DTSTART"].dt == dt.timedelta(minutes=25)
    assert str(interview["LOCATION"]) == "Room B"
    assert f"teamevent-{mine.pk}@" in str(interview["UID"])
    assert "SECRET" not in str(interview.to_ical())
    # The UID is stable across fetches.
    _, again = fresh_feed(link)
    assert {str(e["UID"]) for e in again} == {str(e["UID"]) for e in events}


@pytest.mark.sweep
def test_the_referee_feed(world):
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    me = RefereeFactory(tournament=world["t"], person__first_name="Me", person__last_name="Myself")
    co = RefereeFactory(
        tournament=world["t"], person__first_name="Colleague", person__last_name="Private"
    )
    PersonAvailabilityFactory(referee=co)
    MatchRefereeFactory(match=world["match"], referee=me)
    MatchRefereeFactory(match=world["match"], referee=co, role="assistant")
    MatchRefereeFactory(match=world["unrelated"], referee=co)
    cancelled = MatchFactory(
        stage=world["stage"], scheduled_start=world["start"], status=Match.Status.CANCELLED
    )
    draft = MatchFactory(
        stage=StageFactory(league=world["league"]),
        scheduled_start=world["start"],
        visibility="internal",
    )
    for match in (cancelled, draft):
        MatchRefereeFactory(match=match, referee=me)
    link = links.get_or_create_link(world["t"], "referee", referee=me)[0]
    response, events = feed(link)
    # Their own assignments, without co-referees; cancelled and internal matches skipped.
    assert len(events) == 1
    assert str(events[0]["SUMMARY"]) == "Referee (Main): Mine v Rival (SIR)"
    text = response.content.decode()
    assert "Colleague" not in text and "Private" not in text and "STAFF NOTE" not in text
    # No event blocks, but the calendar events they staff.
    _block(world, "Lunch", "lunch")
    jury = _team_event(world, "Jury", True, teams=[world["mine"]], referees=[me])
    _team_event(world, "Not mine", True, teams=[world["mine"]])
    _team_event(world, "Draft jury", False, referees=[me])
    _team_event(world, "Cancelled jury", True, referees=[me], status="cancelled")
    _, events = fresh_feed(link)
    assert sorted(str(e["SUMMARY"]) for e in events) == [
        "Jury",
        "Referee (Main): Mine v Rival (SIR)",
    ]
    [jury_event] = [e for e in events if str(e["SUMMARY"]) == "Jury"]
    assert f"teamevent-{jury.pk}@" in str(jury_event["UID"])


# --- who may create, rotate and see ------------------------------------------------------


def test_a_team_contact_creates_the_team_link_and_only_a_host_rotates_or_revokes_it(
    world, host_client, client_for
):
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    tournament = world["t"]
    client, user = contact_client(world["mine"])
    url = calendar_url(world["mine"])
    page = overview(client, world["mine"])
    assert "Add your schedule to your calendar" in page and "Create calendar link" in page
    assert client.post(url, {"action": "create"}).status_code == 302
    link = CalendarExportLink.objects.get(scope="team")
    assert link.created_by == user and link.team == world["mine"]
    page = overview(client, world["mine"])
    assert (link.token in page and "don&#x27;t post it" in page) or "don't post it" in page
    # D-V3-8: no rotate or revoke control for the contact, and the server says no as well.
    assert "Make a new link" not in page and "Turn off" not in page
    assert "only the organizers can replace it" in page
    old = link.token
    for action in ("rotate", "revoke"):
        assert client.post(url, {"action": action}).status_code == 302
    link.refresh_from_db()
    assert link.token == old and link.revoked_at is None and link.rotated_at is None
    assert Client().get(reverse("core:ical_feed", args=[old])).status_code == 200
    # A second contact of the team shares the link.
    second, _ = contact_client(world["mine"], "dad@example.org")
    second.post(url, {"action": "create"})
    assert CalendarExportLink.objects.filter(scope="team").count() == 1
    assert old in overview(second, world["mine"])
    # A contact cannot touch another team.
    response = client.post(calendar_url(world["other"]), {"action": "create"})
    assert response.status_code == 404
    assert not CalendarExportLink.objects.filter(team=world["other"]).exists()
    foreign = team_link(world, world["other"])
    assert foreign.token not in overview(client, world["mine"])
    # An archived tournament refuses changes but still serves the feed.
    tournament.is_archived = True
    tournament.save()
    assert client.post(url, {"action": "create"}).status_code == 423
    link.refresh_from_db()
    assert link.rotated_at is None
    assert feed(link)[0].status_code == 200
    assert "Make a new link" not in overview(client, world["mine"])
    tournament.is_archived = False
    tournament.save()
    # The host sees the team links for printing (the committee does not), and replaces one from
    # the links page, after the in-page warning.
    links_url = reverse("tournament:ical_links", kwargs={"slug": tournament.slug})
    links_page = host_client.get(links_url).content.decode()
    assert "Team links" in links_page and old in links_page
    assert "Replace the link; subscribers lose the old one" in links_page
    committee = client_for("soccer.committee").get(links_url).content.decode()
    assert old not in committee and "Team links" not in committee
    rotate = reverse("tournament:ical_link_rotate", kwargs={"slug": tournament.slug, "pk": link.pk})
    assert host_client.post(rotate).status_code == 302
    link.refresh_from_db()
    assert link.token != old
    assert Client().get(reverse("core:ical_feed", args=[old])).status_code == 404
    # No mail is sent and the log has no tokens.
    assert mail.outbox == []
    text = " ".join(f"{e.changes} {e.object_repr}" for e in LogEntry.objects.all())
    assert old not in text and link.token not in text
    revoke = reverse("tournament:ical_link_revoke", kwargs={"slug": tournament.slug, "pk": link.pk})
    assert host_client.post(revoke).status_code == 302
    link.refresh_from_db()
    assert link.revoked_at is not None
    assert feed(link)[0].status_code == 404
    # Removing the contact revokes page access.
    rotated = link.rotated_at
    TeamContact.objects.all().delete()
    assert client.post(url, {"action": "rotate"}).status_code == 404
    link.refresh_from_db()
    assert link.rotated_at == rotated  # no longer a contact: nothing changed
    assert client.get(portal_url(world["mine"])).status_code == 404


def test_a_referee_subscribes_from_my_matches_and_others_never_see_the_link(world, client_for):
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    user = UserFactory()
    me = RefereeFactory(tournament=world["t"], person__user=user)
    MatchRefereeFactory(match=world["match"], referee=me)
    client = Client()
    client.force_login(user)
    url = reverse("tournament:my_matches", kwargs={"slug": world["t"].slug})
    action = reverse("tournament:my_matches_calendar", kwargs={"slug": world["t"].slug})
    assert "Subscribe" in client.get(url).content.decode()
    assert client.post(action, {"action": "create"}).status_code == 302
    link = CalendarExportLink.objects.get(scope="referee")
    assert link.referee == me
    html = client.get(url).content.decode()
    assert link.token in html
    # A personal link asks before it is replaced or turned off.
    assert html.count("<strong>Replaces:</strong>") == 2
    assert "your calendar link (the one above). It stops working at once" in html
    assert "a new link, shown here once it is made" in html
    assert "nothing: there is no link until someone creates one again" in html
    client.post(action, {"action": "rotate"})
    link.refresh_from_db()
    assert link.rotated_at is not None
    # A non-referee gets a 404, and other people never see the link.
    host = client_for("host")
    assert host.post(action, {"action": "create"}).status_code == 404
    host_page = host.get(reverse("tournament:ical_links", kwargs={"slug": world["t"].slug}))
    assert link.token not in host_page.content.decode()
