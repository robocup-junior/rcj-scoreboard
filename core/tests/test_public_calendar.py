"""The read-only calendar (#178): what the public, a league page and a team's portal fetch.

Read through the real endpoints and pages, as a visitor and as team contacts see them."""

import datetime
import zoneinfo

import pytest
from django.test import Client
from django.urls import reverse

from core.models import TeamEvent
from core.publish.state import set_published
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    UserFactory,
)
from documents.tests.factories import team_contact
from rescue.models import RescueRun
from rescue.tests.factories import RescueRunFactory
from soccer.models import Match
from soccer.publish import matches as publishing
from soccer.tests.factories import MatchFactory, report_match
from tests.world import module_world

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


def build():
    t = TournamentFactory(is_public=True)
    tz = zoneinfo.ZoneInfo(t.timezone)

    def at(hour):
        return datetime.datetime.combine(t.start_date, datetime.time(hour), tzinfo=tz)

    so = LeagueFactory(tournament=t, abbrev="SO", name="Soccer Open")
    ir = LeagueFactory(tournament=t, abbrev="IR", name="Infrared")
    lions, tigers = TeamFactory(league=so, name="Lions"), TeamFactory(league=so, name="Tigers")
    bears = TeamFactory(league=ir, name="Bears")
    field = FieldFactory(tournament=t, name="Field A")
    room = FieldFactory(tournament=t, name="Room 1", group="room")
    so_stage, ir_stage = StageFactory(league=so), StageFactory(league=ir)

    def match(stage, home, away, hour, **kw):
        return MatchFactory(
            stage=stage, home_team=home, away_team=away, field=field, scheduled_start=at(hour), **kw
        )

    def item(name, hour, *, teams=(), leagues=(), publish=True, public=True, **kw):
        event = TeamEvent.objects.create(
            tournament=t,
            name=name,
            kind="interview",
            starts_at=at(hour),
            ends_at=at(hour) + datetime.timedelta(minutes=30),
            public=public,
            **kw,
        )
        event.teams.set(teams)
        event.leagues.set(leagues)
        event.fields.set([room])
        if publish:
            set_published([event], "publish")
        return event

    w = type("W", (), {})()
    w.t, w.so, w.ir, w.lions, w.tigers, w.bears = t, so, ir, lions, tigers, bears
    w.final = match(so_stage, lions, tigers, 10)
    w.internal = match(so_stage, tigers, lions, 11, visibility="internal")
    w.ir_match = match(ir_stage, bears, TeamFactory(league=ir, name="Wolves"), 12)
    w.lions_talk = item("Lions interview", 13, teams=[lions])
    w.bears_talk = item("Bears interview", 14, teams=[bears])
    w.opening = item("Opening", 9)
    w.draft = item("Draft plan", 15, publish=False)
    w.hidden = item("Teams only", 16, public=False)
    w.called_off = item("Called off", 17, status=TeamEvent.Status.CANCELLED)
    w.item, w.match, w.so_stage = item, match, so_stage
    return w


world = module_world(build)


def public(w, league=None):
    url = reverse("tournament:public_calendar", kwargs={"slug": w.t.slug})
    response = Client().get(url, {"league": league} if league else {})
    assert response.status_code == 200
    return response.json()


def portal(w, team, client):
    url = reverse("portal:calendar_data", kwargs={"slug": w.t.slug, "team_pk": team.pk})
    return client.get(url)


def names(data):
    return sorted([e["name"] for e in data["events"]] + [m["code"] for m in data["matches"]])


def test_the_public_calendar_shows_only_published_public_items_and_never_an_unpublished_change(
    world,
):
    """One world, read as a visitor: what is public, per league, per day, and that staff edits
    stay out until published."""
    data = public(world)
    assert names(data) == sorted(
        ["Opening", "Lions interview", "Bears interview", world.final.code, world.ir_match.code]
    )
    assert {t["name"] for t in data["tables"]} == {"Field A", "Room 1"}
    for item in data["events"] + data["matches"]:
        assert (item["edit"], item["url"], item["people"]) == (False, None, [])
    assert "Draft plan" not in data["list_html"] and "Opening" in data["list_html"]

    # A league calendar has only that league's items.
    assert names(public(world, "SO")) == sorted(["Opening", "Lions interview", world.final.code])
    assert names(public(world, "IR")) == sorted(["Opening", "Bears interview", world.ir_match.code])
    assert names(public(world, "so")) == names(public(world, "SO"))
    response = Client().get(
        reverse("tournament:public_calendar", kwargs={"slug": world.t.slug}), {"league": "XX"}
    )
    assert response.status_code == 404

    # An unpublished rename and an unpublished re-pairing never reach the public.
    world.opening.name = "Secret new name"
    world.opening.save()
    publishing.set_visibility(world.t, [world.final.pk], publishing.PUBLISH)
    world.final.refresh_from_db()
    world.final.home_team, world.final.away_team = world.tigers, world.lions
    world.final.save()
    data = public(world)
    assert "Secret new name" not in str(data) and "Opening" in names(data)
    (final,) = [m for m in data["matches"] if m["id"] == world.final.pk]
    assert (final["home"], final["away"]) == ("Lions", "Tigers")

    # An unpublished move does not reorder the public items.
    world.bears_talk.starts_at -= datetime.timedelta(hours=7)  # 14:00 -> 07:00
    world.bears_talk.ends_at -= datetime.timedelta(hours=7)
    world.bears_talk.save()
    events = public(world)["events"]
    assert [e["name"] for e in events] == ["Opening", "Lions interview", "Bears interview"]
    assert not {"scheduling", "info"} & {key for e in events for key in e}

    # The staff calendar shows an item's days outside the tournament dates; the public one does not.
    t, day = world.t, datetime.timedelta(days=1)
    late = datetime.datetime.combine(
        t.end_date, datetime.time(22), tzinfo=zoneinfo.ZoneInfo(t.timezone)
    )
    eve = world.item("Setup", 18, publish=False)
    night = world.item("Night watch", 9, publish=False)
    eve.starts_at, eve.ends_at = eve.starts_at - day, eve.ends_at - day
    night.starts_at, night.ends_at = late, late + datetime.timedelta(hours=4)
    for event in (eve, night):
        event.save()
    set_published([eve, night], "publish")
    segments = {e["name"]: e["segments"] for e in public(world)["events"]}
    assert "Setup" not in segments
    assert segments["Night watch"] == [
        {"day": t.end_date.isoformat(), "start": 22 * 60, "end": 1440}
    ]


@pytest.mark.sweep
def test_the_pages_embed_the_calendar_and_a_private_tournament_hides_it(world):
    client = Client()
    base = reverse("tournament:public_calendar", kwargs={"slug": world.t.slug})
    dashboard = reverse("tournament:dashboard", kwargs={"slug": world.t.slug})
    html = client.get(dashboard).content.decode()
    assert 'id="tournament-calendar"' in html and f'"data": "{base}"' in html
    assert "Full schedule" not in html and "Other calendar items" not in html
    league = client.get(
        reverse("tournament:league_detail", kwargs={"slug": world.t.slug, "abbrev": "SO"})
    ).content.decode()
    assert f'"data": "{base}?league=SO"' in league
    assert "Draft plan" not in html + league

    # A signed-out visitor to a private tournament is sent to sign in, a signed-in stranger gets a
    # 404 (#570).
    world.t.is_public = False
    world.t.save()
    for url in (base, dashboard):
        response = client.get(url)
        assert response.status_code == 302, url
        assert response["Location"] == f"/accounts/login/?next={url}", url
    client.force_login(UserFactory())
    for url in (base, dashboard):
        assert client.get(url).status_code == 404, url


@pytest.mark.sweep
def test_a_match_s_cancellation_result_and_pairing_reach_the_public_and_the_team_right(world):
    # A cancelled match leaves the public calendar but stays on the team's.
    report_match(world.final, status=Match.Status.CANCELLED)
    assert {m["kind"] for m in public(world)["matches"]} == {"match"}
    assert world.final.code not in names(public(world))
    lions = Client()
    lions.force_login(team_contact(world.lions))
    (final,) = [
        m for m in portal(world, world.lions, lions).json()["matches"] if m["kind"] == "match"
    ]
    assert (final["id"], final["cancelled"]) == (world.final.pk, True)

    # A reported match shows its result to the public and to the team.
    report_match(world.ir_match, 2, 1)
    bears = Client()
    bears.force_login(team_contact(world.bears))
    shown = {m["id"]: m["result"] for m in public(world)["matches"]}
    assert shown[world.ir_match.pk] == "2 : 1"
    assert [m["result"] for m in portal(world, world.bears, bears).json()["matches"]] == ["2 : 1"]

    # Tigers v Sharks is published; Pumas take the Tigers' place unpublished and play. The
    # published pairing did not play, so nobody sees a score; Pumas see nothing of it, and the
    # Lions see only their own match.
    pumas, sharks = (
        TeamFactory(league=world.so, name="Pumas"),
        TeamFactory(league=world.so, name="Sharks"),
    )
    other = world.match(world.so_stage, world.tigers, sharks, 14)
    publishing.set_visibility(world.t, [other.pk], publishing.PUBLISH)
    other.refresh_from_db()
    other.home_team = pumas
    other.save()
    report_match(other, 3, 0)
    (shown_other,) = [m for m in public(world)["matches"] if m["id"] == other.pk]
    assert (shown_other["home"], shown_other["away"], shown_other["result"]) == (
        "Tigers",
        "Sharks",
        "",
    )
    assert {m["id"] for m in portal(world, world.lions, lions).json()["matches"]} == {
        world.final.pk
    }
    pumas_client = Client()
    pumas_client.force_login(team_contact(pumas))
    assert {m["id"] for m in portal(world, pumas, pumas_client).json()["matches"]} == set()


@pytest.mark.sweep
def test_a_team_s_portal_calendar_its_runs_and_coming_up(world):
    # A team sees its own items and the cancelled one, plus the published items for everyone.
    world.called_off.teams.set([world.lions])
    set_published([world.called_off], "publish")
    client = Client()
    client.force_login(team_contact(world.lions))
    data = portal(world, world.lions, client).json()
    expected = ["Opening", "Teams only", "Lions interview", "Called off", world.final.code]
    assert names(data) == sorted(expected)
    (called_off,) = [e for e in data["events"] if e["name"] == "Called off"]
    assert called_off["cancelled"] is True
    # Another team's contact, and a visitor, cannot fetch a team's items.
    assert portal(world, world.tigers, client).status_code == 404
    other = Client()
    other.force_login(team_contact(world.bears))
    assert portal(world, world.lions, other).status_code == 404
    assert portal(world, world.lions, Client()).status_code == 302

    # A signed run's score never reaches the calendar.
    stage = StageFactory(league=world.ir, league_app="rescue", stage_type="line", status="open")
    start = datetime.datetime.combine(
        world.t.start_date, datetime.time(15), tzinfo=zoneinfo.ZoneInfo(world.t.timezone)
    )
    RescueRunFactory(
        stage=stage, team=world.bears, start_time=start, status=RescueRun.Status.SIGNED, score=987
    )
    for data in (public(world), portal(world, world.bears, other).json()):
        (run,) = [m for m in data["matches"] if m["kind"] == "run"]
        assert run["result"] == "" and "987" not in str(data)

    # Coming up lists the team's calendar items.
    home = reverse("portal:home", kwargs={"slug": world.t.slug, "team_pk": world.lions.pk})
    world.lions_talk.starts_at = datetime.datetime.now(datetime.UTC) + datetime.timedelta(hours=1)
    world.lions_talk.ends_at = world.lions_talk.starts_at + datetime.timedelta(minutes=30)
    world.lions_talk.save()
    set_published([world.lions_talk], "publish")
    assert "Lions interview" in client.get(home).content.decode()

    # A draft stage's run is in neither coming up nor the calendar until published.
    foxes = TeamFactory(league=world.ir, name="Foxes")
    draft = StageFactory(league=world.ir, league_app="rescue", stage_type="line", status="draft")
    soon = datetime.datetime.now(datetime.UTC) + datetime.timedelta(hours=1)
    world.t.start_date = world.t.end_date = soon.astimezone(
        zoneinfo.ZoneInfo(world.t.timezone)
    ).date()
    world.t.save()
    RescueRunFactory(stage=draft, team=foxes, start_time=soon)
    foxes_client = Client()
    foxes_client.force_login(team_contact(foxes))
    foxes_home = reverse("portal:home", kwargs={"slug": world.t.slug, "team_pk": foxes.pk})

    def shown():
        runs = [
            m for m in portal(world, foxes, foxes_client).json()["matches"] if m["kind"] == "run"
        ]
        return len(runs), "Rescue run" in foxes_client.get(foxes_home).content.decode()

    assert shown() == (0, False)
    draft.status = "open"
    draft.save()
    assert shown() == (1, True)
