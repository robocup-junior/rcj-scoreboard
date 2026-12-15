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
    UserFactory,
)
from documents.tests.factories import team_contact
from soccer.models import Match
from soccer.publish import matches as publishing
from soccer.tests.factories import MatchFactory, report_match

pytestmark = pytest.mark.django_db


@pytest.fixture
def world(public_tournament):
    t = public_tournament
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


def test_the_public_sees_only_published_public_items(world):
    data = public(world)
    assert names(data) == sorted(
        ["Opening", "Lions interview", "Bears interview", world.final.code, world.ir_match.code]
    )
    assert {t["name"] for t in data["tables"]} == {"Field A", "Room 1"}
    for item in data["events"] + data["matches"]:
        assert (item["edit"], item["url"], item["people"]) == (False, None, [])
    assert "Draft plan" not in data["list_html"] and "Opening" in data["list_html"]


def test_an_unpublished_change_never_reaches_the_public(world):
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


def test_an_unpublished_move_does_not_reorder_the_public_items(world):
    # Staff move "Bears interview" from 14:00 to 07:00 and do not publish it.
    world.bears_talk.starts_at -= datetime.timedelta(hours=7)
    world.bears_talk.ends_at -= datetime.timedelta(hours=7)
    world.bears_talk.save()
    events = public(world)["events"]
    assert [e["name"] for e in events] == ["Opening", "Lions interview", "Bears interview"]
    assert not {"scheduling", "info"} & {key for e in events for key in e}


def test_a_cancelled_match_leaves_the_public_calendar_but_stays_on_the_team_s(world):
    report_match(world.final, status=Match.Status.CANCELLED)
    assert {m["kind"] for m in public(world)["matches"]} == {"match"}
    assert world.final.code not in names(public(world))
    lions = Client()
    lions.force_login(team_contact(world.lions))
    (final,) = [
        m for m in portal(world, world.lions, lions).json()["matches"] if m["kind"] == "match"
    ]
    assert (final["id"], final["cancelled"]) == (world.final.pk, True)


def test_a_reported_match_shows_its_result(world):
    report_match(world.final, 2, 1)
    client = Client()
    client.force_login(team_contact(world.lions))
    lions = portal(world, world.lions, client).json()
    shown = {m["id"]: m["result"] for m in public(world)["matches"]}
    assert (shown[world.final.pk], shown[world.ir_match.pk]) == ("2 : 1", "")
    assert [m["result"] for m in lions["matches"]] == ["2 : 1"]


def test_a_result_played_by_an_unpublished_pairing_is_not_shown(world):
    # Lions v Tigers is published; Pumas take the Lions' place unpublished and play. The
    # published pairing did not play that match, so neither the public nor the Lions see a score.
    pumas = TeamFactory(league=world.so, name="Pumas")
    publishing.set_visibility(world.t, [world.final.pk], publishing.PUBLISH)
    world.final.refresh_from_db()
    world.final.home_team = pumas
    world.final.save()
    report_match(world.final, 3, 0)
    client = Client()
    client.force_login(team_contact(world.lions))
    (final,) = [m for m in public(world)["matches"] if m["id"] == world.final.pk]
    assert (final["home"], final["away"], final["result"]) == ("Lions", "Tigers", "")
    assert [m["result"] for m in portal(world, world.lions, client).json()["matches"]] == [""]


def test_a_team_sees_neither_another_team_s_match_nor_an_unpublished_reassignment(world):
    pumas, sharks = (
        TeamFactory(league=world.so, name="Pumas"),
        TeamFactory(league=world.so, name="Sharks"),
    )
    other = world.match(world.so_stage, world.tigers, sharks, 14)
    publishing.set_visibility(world.t, [world.final.pk], publishing.PUBLISH)
    world.final.refresh_from_db()
    world.final.home_team = pumas
    world.final.save()
    client = Client()
    client.force_login(team_contact(world.lions))
    lions = {m["id"] for m in portal(world, world.lions, client).json()["matches"]}
    client.force_login(team_contact(pumas))
    pumas_ids = {m["id"] for m in portal(world, pumas, client).json()["matches"]}
    assert (lions, pumas_ids) == ({world.final.pk}, set())
    assert other.pk in {m["id"] for m in public(world)["matches"]}


def test_the_public_calendar_keeps_to_the_tournament_s_days(world):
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
    data = public(world)
    segments = {e["name"]: e["segments"] for e in data["events"]}
    assert "Setup" not in segments
    assert segments["Night watch"] == [
        {"day": t.end_date.isoformat(), "start": 22 * 60, "end": 1440}
    ]


def test_a_league_calendar_has_only_that_league_s_items(world):
    assert names(public(world, "SO")) == sorted(["Opening", "Lions interview", world.final.code])
    assert names(public(world, "IR")) == sorted(["Opening", "Bears interview", world.ir_match.code])
    assert names(public(world, "so")) == names(public(world, "SO"))
    response = Client().get(
        reverse("tournament:public_calendar", kwargs={"slug": world.t.slug}), {"league": "XX"}
    )
    assert response.status_code == 404


def test_a_private_tournament_shows_visitors_nothing(world):
    # A signed-out visitor is sent to sign in, a signed-in stranger gets a 404 (#570).
    world.t.is_public = False
    world.t.save()
    urls = [
        reverse("tournament:public_calendar", kwargs={"slug": world.t.slug}),
        reverse("tournament:dashboard", kwargs={"slug": world.t.slug}),
    ]
    client = Client()
    for url in urls:
        response = client.get(url)
        assert response.status_code == 302, url
        assert response["Location"] == f"/accounts/login/?next={url}", url
    client.force_login(UserFactory())
    for url in urls:
        assert client.get(url).status_code == 404, url


def test_a_signed_run_s_score_never_reaches_the_calendar(world):
    from rescue.models import RescueRun
    from rescue.tests.factories import RescueRunFactory

    stage = StageFactory(league=world.ir, league_app="rescue", stage_type="line", status="open")
    start = datetime.datetime.combine(
        world.t.start_date, datetime.time(15), tzinfo=zoneinfo.ZoneInfo(world.t.timezone)
    )
    RescueRunFactory(
        stage=stage, team=world.bears, start_time=start, status=RescueRun.Status.SIGNED, score=987
    )
    client = Client()
    client.force_login(team_contact(world.bears))
    for data in (public(world), portal(world, world.bears, client).json()):
        (run,) = [m for m in data["matches"] if m["kind"] == "run"]
        assert run["result"] == "" and "987" not in str(data)


def test_a_draft_stage_s_run_is_in_neither_coming_up_nor_the_calendar_until_published(world):
    from rescue.tests.factories import RescueRunFactory

    stage = StageFactory(league=world.ir, league_app="rescue", stage_type="line", status="draft")
    start = datetime.datetime.now(datetime.UTC) + datetime.timedelta(hours=1)
    world.t.start_date = world.t.end_date = start.astimezone(
        zoneinfo.ZoneInfo(world.t.timezone)
    ).date()
    world.t.save()
    RescueRunFactory(stage=stage, team=world.bears, start_time=start)
    client = Client()
    client.force_login(team_contact(world.bears))
    home = reverse("portal:home", kwargs={"slug": world.t.slug, "team_pk": world.bears.pk})

    def shown():
        runs = [
            m for m in portal(world, world.bears, client).json()["matches"] if m["kind"] == "run"
        ]
        return len(runs), "Rescue run" in client.get(home).content.decode()

    assert shown() == (0, False)
    stage.status = "open"
    stage.save()
    assert shown() == (1, True)


def test_a_team_sees_its_own_items_and_the_cancelled_one(world):
    world.called_off.teams.set([world.lions])
    set_published([world.called_off], "publish")
    client = Client()
    client.force_login(team_contact(world.lions))
    data = portal(world, world.lions, client).json()
    # Published items for the whole tournament reach the team even when they are not public.
    expected = ["Opening", "Teams only", "Lions interview", "Called off", world.final.code]
    assert names(data) == sorted(expected)
    (called_off,) = [e for e in data["events"] if e["name"] == "Called off"]
    assert called_off["cancelled"] is True
    assert portal(world, world.tigers, client).status_code == 404


def test_another_team_s_contact_and_a_visitor_cannot_fetch_a_team_s_items(world):
    client = Client()
    client.force_login(team_contact(world.bears))
    assert portal(world, world.lions, client).status_code == 404
    assert portal(world, world.lions, Client()).status_code == 302


def test_the_pages_embed_the_calendar_and_drop_the_old_links(world):
    client = Client()
    base = reverse("tournament:public_calendar", kwargs={"slug": world.t.slug})
    dashboard = client.get(reverse("tournament:dashboard", kwargs={"slug": world.t.slug}))
    html = dashboard.content.decode()
    assert 'id="tournament-calendar"' in html and f'"data": "{base}"' in html
    assert "Full schedule" not in html and "Other calendar items" not in html
    league = client.get(
        reverse("tournament:league_detail", kwargs={"slug": world.t.slug, "abbrev": "SO"})
    ).content.decode()
    assert f'"data": "{base}?league=SO"' in league
    assert "Draft plan" not in html + league


def test_coming_up_lists_the_team_s_calendar_items(world):
    world.lions_talk.starts_at = datetime.datetime.now(datetime.UTC) + datetime.timedelta(hours=1)
    world.lions_talk.ends_at = world.lions_talk.starts_at + datetime.timedelta(minutes=30)
    world.lions_talk.save()
    set_published([world.lions_talk], "publish")
    client = Client()
    client.force_login(team_contact(world.lions))
    home = client.get(
        reverse("portal:home", kwargs={"slug": world.t.slug, "team_pk": world.lions.pk})
    )
    assert "Lions interview" in home.content.decode()
