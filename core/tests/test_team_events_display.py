"""Team events on the team schedule, the public calendar and a linked referee's page (#435 E2)."""

import datetime
import re
import zoneinfo

import pytest
from django.urls import reverse
from django.utils import timezone

from core.fields.locations import room
from core.models import TeamEvent
from core.team_events.writes import publish_events
from core.teams.schedule import team_schedule
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory, UserFactory
from soccer.tests.factories import RefereeFactory
from tests.helpers import make_caller
from tests.world import module_world

pytestmark = pytest.mark.django_db

SECRET = "Jury 2: private note"


def without_publish_bar(html):
    """The page without the publish bar, which names the most urgent draft to those who may
    publish it (``core.publish.bar``) on every tournament page."""
    return re.sub(r"<div[^>]*data-publish-bar>.*?</div>", "", html, flags=re.S)


def make(tournament, *, teams=(), leagues=(), hour=10, **fields):
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    day = tournament.start_date
    defaults = {
        "name": "Interview",
        "starts_at": datetime.datetime.combine(day, datetime.time(hour), tzinfo=tz),
        "ends_at": datetime.datetime.combine(day, datetime.time(hour, 15), tzinfo=tz),
        "published_at": timezone.now(),
        "public": True,
        "staff": SECRET,
    }
    row = TeamEvent.objects.create(tournament=tournament, **{**defaults, **fields})
    row.fields.set([room(tournament, "Room B")])
    row.teams.set(teams)
    row.leagues.set(leagues)
    return row


def build_world():
    tournament = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=tournament, abbrev="IR", name="Infrared")
    team = TeamFactory(league=league, name="Alpha")
    return {"tournament": tournament, "league": league, "team": team}


world = module_world(build_world)


def titles(schedule):
    return [r.title for r in schedule["upcoming"] + schedule["unscheduled"] + schedule["past"]]


def test_team_schedules_and_the_referees_and_accounts_who_run_events(client, world):
    tournament, league, team = world["tournament"], world["league"], world["team"]
    # The team schedule shows the team's and its league's events in time order; a draft and
    # another team's event are not there; the public sees only public ones.
    make(tournament, teams=[team], name="Late", hour=14, public=False)
    make(tournament, leagues=[league], name="Early", hour=9)
    make(tournament, teams=[team], name="Hidden", published_at=None)
    other = TeamFactory(league=LeagueFactory(tournament=tournament))
    make(tournament, teams=[other], name="Someone else")
    rows = [
        r
        for r in team_schedule(team)["upcoming"] + team_schedule(team)["past"]
        if r.kind == "event"
    ]
    assert sorted(r.title for r in rows) == ["Early", "Late"]
    assert all(r.venue == "Room B" and r.stage == "Interview" for r in rows)
    public = titles(team_schedule(team, public=True))
    assert "Early" in public and "Late" not in public and "Hidden" not in public

    # A cancelled event is marked for teams and absent publicly.
    make(tournament, teams=[team], name="Gone", status="cancelled")
    (row,) = [r for r in team_schedule(team)["past"] if r.title == "Gone"]
    assert row.status == "Cancelled" and row.finished
    assert "Gone" not in titles(team_schedule(team, public=True))

    # Staff text and linked staff never reach a team or public page.
    referee_hidden = RefereeFactory(
        tournament=tournament, person__first_name="Hidden", person__last_name="Referee"
    )
    presentation = make(tournament, teams=[team], name="Presentation")
    presentation.staff_referees.add(referee_hidden)
    pages = [
        reverse(
            "tournament:team_schedule",
            kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "team_pk": team.pk},
        ),
        reverse("tournament:public_calendar", kwargs={"slug": tournament.slug}),
    ]
    for page in pages:
        html = client.get(page).content.decode()
        assert "Presentation" in html
        assert SECRET not in html and "Hidden Referee" not in html

    # A linked referee sees the event on their own schedule, a draft too.
    user = UserFactory()
    referee = RefereeFactory(tournament=tournament, person__user=user)
    jury = make(tournament, teams=[team], name="Jury slot", published_at=None)
    jury.staff_referees.add(referee)
    unrelated = RefereeFactory(tournament=tournament)
    client.force_login(user)
    mine = reverse("tournament:my_matches", kwargs={"slug": tournament.slug})
    html = client.get(mine).content.decode()
    assert "Jury slot" in html and "Not published" in html
    # Others (here the tournament host) opening the referee's page do not see a draft, and never
    # the staff note.
    client.force_login(make_caller("host", tournament))
    listing = reverse(
        "tournament:referee_matches", kwargs={"slug": tournament.slug, "pk": referee.pk}
    )
    assert "Jury slot" not in without_publish_bar(client.get(listing).content.decode())
    publish_events(tournament, [jury])
    html = client.get(listing).content.decode()
    assert "Jury slot" in html and SECRET not in html
    other_page = reverse(
        "tournament:referee_matches", kwargs={"slug": tournament.slug, "pk": unrelated.pk}
    )
    assert "Jury slot" not in without_publish_bar(client.get(other_page).content.decode())

    # A linked account sees the events it runs.
    desk = make(tournament, teams=[team], name="Award desk", public=False)
    desk.staff_users.add(user)
    client.force_login(user)
    assert "Award desk" in client.get(mine).content.decode()

    # The referee schedule orders events by published time for other viewers, and by the working
    # time for the referee.
    early = make(tournament, teams=[team], name="Opening briefing", hour=9)
    late = make(tournament, teams=[team], name="Closing briefing", hour=11)
    for event in (early, late):
        event.staff_referees.add(referee)
    publish_events(tournament, [early, late])
    early.starts_at += datetime.timedelta(hours=3)
    early.ends_at += datetime.timedelta(hours=3)
    early.save(update_fields=["starts_at", "ends_at"])
    client.force_login(make_caller("host", tournament))
    published = client.get(listing).content.decode()
    assert published.index("Opening briefing") < published.index("Closing briefing")
    client.force_login(user)
    working = client.get(mine).content.decode()
    assert working.index("Closing briefing") < working.index("Opening briefing")


def test_the_public_calendar_lists_only_public_scheduled_events_with_a_flat_query_count(
    client, world, django_assert_max_num_queries
):
    tournament, league, team = world["tournament"], world["league"], world["team"]
    make(tournament, leagues=[league], name="Ceremony", kind="award")
    make(tournament, teams=[team], name="Teams only", public=False)
    make(tournament, teams=[team], name="Cancelled", status="cancelled")
    page = reverse("tournament:public_calendar", kwargs={"slug": tournament.slug})
    client.get(page)
    with django_assert_max_num_queries(25):
        data = client.get(page).json()
    assert [e["name"] for e in data["events"]] == ["Ceremony"]
    for index in range(15):
        make(tournament, teams=[team], name=f"More {index}")
    with django_assert_max_num_queries(25):
        client.get(page)


def test_a_mixed_league_and_sport_event_shows_on_every_audience_team_once(client, world):
    tournament, league, team = world["tournament"], world["league"], world["team"]
    rescue_league = LeagueFactory(tournament=tournament, league_type="rescue", abbrev="RES")
    rescue_team = TeamFactory(league=rescue_league, name="Rescuers")
    third = LeagueFactory(tournament=tournament, abbrev="EV")
    single = TeamFactory(league=third, name="Single")
    bystander = TeamFactory(league=third, name="Bystander")
    make(
        tournament,
        leagues=[league, rescue_league],
        teams=[single],
        name="Joint recap",
        kind="recap",
    )
    for member in (team, rescue_team, single):
        found = [
            r
            for r in team_schedule(member)["upcoming"] + team_schedule(member)["past"]
            if r.kind == "event"
        ]
        assert [r.title for r in found] == ["Joint recap"], member
        page = reverse(
            "tournament:team_schedule",
            kwargs={"slug": tournament.slug, "abbrev": member.league.abbrev, "team_pk": member.pk},
        )
        assert b"Joint recap" in client.get(page).content
    assert "Joint recap" not in titles(team_schedule(bystander))
    calendar = client.get(reverse("tournament:public_calendar", kwargs={"slug": tournament.slug}))
    assert [e["name"] for e in calendar.json()["events"]] == ["Joint recap"]

    # The scope: whole competition, discipline, league, team; venue kinds stay off the schedule.
    make(tournament, name="Opening", hour=8)  # nothing selected: the whole competition
    make(tournament, name="Soccer talk", hour=9, disciplines="soccer")
    make(tournament, name="Rescue talk", hour=9, disciplines="rescue")
    make(tournament, name="League talk", hour=11, leagues=[league])
    make(tournament, name="Other league", hour=11, leagues=[rescue_league])
    make(tournament, name="Group", hour=12, teams=[team, TeamFactory(league=rescue_league)])
    make(tournament, name="Lunch", hour=13, kind="lunch")
    shown = sorted(r.title for r in team_schedule(team)["upcoming"] + team_schedule(team)["past"])
    assert shown == [
        "Group",
        "Joint recap",
        "League talk",
        "Opening",
        "Soccer talk",
    ]
