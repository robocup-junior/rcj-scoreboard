"""Live scores on public pages: what they may show, and which matches count as being played."""

import asyncio
import datetime as dt
import json
import threading
from dataclasses import replace

import pytest
from django.db import connection
from django.urls import reverse
from django.utils import timezone

from core.calendar import screen
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
    UserFactory,
)
from soccer.models import LiveState, Match
from soccer.publish.matches import PUBLISH, UNPUBLISH, set_visibility
from soccer.services import live_push, live_socket
from soccer.services.match_reopen import reopen_match
from soccer.services.match_teams import change_teams
from soccer.services.match_writes import commit_match_result_cas, completion_payload
from soccer.tests.factories import MatchFactory, report_match
from soccer.tests.live_page import Page, live

pytestmark = pytest.mark.django_db
MIN = dt.timedelta(minutes=1)


def live_json(client, tournament):
    resp = client.get(reverse("soccer:live_scores", args=[tournament.slug]))
    assert resp.status_code == 200
    assert "no-store" in resp["Cache-Control"]
    return {state["id"]: state for state in resp.json()["states"]}


def test_only_what_the_public_may_see_is_sent(client, public_tournament, stage, monkeypatch):
    shown = MatchFactory(stage=stage)
    internal = MatchFactory(stage=stage, visibility="internal")
    cancelled = MatchFactory(stage=stage, status=Match.Status.CANCELLED)
    forgotten = MatchFactory(stage=stage)
    for match in (shown, internal, cancelled):
        live(match)
    live(forgotten, silent=dt.timedelta(hours=13))

    states = live_json(client, public_tournament)
    assert set(states) == {shown.pk}
    assert (states[shown.pk]["home"], states[shown.pk]["away"]) == (2, 1)
    assert states[shown.pk]["final"] is None

    # The referee's result replaces the live score, also where it differs.
    report_match(shown, 3, 1)
    assert live_json(client, public_tournament)[shown.pk]["final"] == "3\N{EN DASH}1"

    # A cancellation, and taking one back, waits for Publish.
    Match.objects.filter(pk=shown.pk).update(
        status=Match.Status.CANCELLED, published_snapshot={"cancelled": False}
    )
    assert shown.pk in live_json(client, public_tournament)
    Match.objects.filter(pk=shown.pk).update(
        status=Match.Status.COMPLETED, published_snapshot={"cancelled": True}
    )
    assert live_json(client, public_tournament) == {}

    # The answer brings a new pass for the WebSocket, where the server has one.
    url = reverse("soccer:live_scores", args=[public_tournament.slug])
    monkeypatch.setattr(live_socket, "served", True)
    new_pass = client.get(url).json()["pass"]
    assert live_push.tournament_of_pass(new_pass) == public_tournament.pk

    # The public still sees the old teams in it: the score belongs to others.
    shown.published_snapshot = {
        "home_team": TeamFactory(league=stage.league).pk,
        "away_team": shown.away_team_id,
    }
    shown.save()
    assert live_json(client, public_tournament) == {}


@pytest.mark.sweep
def test_a_page_hears_only_of_a_clock_that_it_does_not_show_yet():
    old = {"home": 1, "away": 0, "stage": "first_half", "running": True, "final": None}
    old |= {"down": False, "teams": None}
    old |= {"ms": 60_000, "left": 540_000, "as_of": 0}
    later = {"as_of": 2000, "ms": 62_000, "left": 538_000}
    same = live_socket._same_reading
    assert same(old, old | later | {"ms": 62_049, "left": 537_951})
    assert not same(old, old | later | {"ms": 62_051, "left": 537_949})
    assert not same(old, old | later | {"home": 2})
    # No page shows the clock of the break.
    half_time = old | {"stage": "half_time"}
    assert same(half_time, half_time | {"as_of": 2000, "left": 500_000})


@pytest.mark.sweep
def test_a_forfeit_without_goals_is_final(client, public_tournament, stage):
    match = MatchFactory(stage=stage)
    live(match)
    match.status = Match.Status.FORFEITED
    match.home_points, match.away_points = 3, 0
    match.reported_by, match.reported_at = UserFactory(), timezone.now()
    match.save()
    assert live_json(client, public_tournament)[match.pk]["final"] == "Forfeited"


def test_a_match_running_late_stays_on_the_field_display(client, public_tournament, stage):
    field = FieldFactory(tournament=public_tournament)

    def at(minutes, **kwargs):
        return MatchFactory(
            stage=stage,
            scheduled_start=timezone.now() + minutes * MIN,
            duration=25 * MIN,
            field=field,
            **kwargs,
        )

    late, next_up = at(-40), at(-5)
    url = reverse("soccer:next_matches", args=[public_tournament.slug])
    other = StageFactory(league=LeagueFactory(tournament=public_tournament, abbrev="ZZ"))
    waiting = MatchFactory(
        stage=other, scheduled_start=next_up.scheduled_start, duration=25 * MIN, field=field
    )
    other_url = reverse(
        "soccer:league_next_matches", args=[public_tournament.slug, other.league.abbrev]
    )

    def shown(url=url):
        ctx = client.get(url).context
        return ctx["now_playing"], [m for _, group in ctx["field_groups"] for m in group]

    assert shown(other_url) == ([waiting], [])
    live(late)
    assert shown() == ([late], [next_up, waiting])  # its field is still taken
    assert shown(other_url) == ([], [waiting])  # also for another league
    live(late, silent=11 * MIN)
    assert shown() == ([next_up, waiting], [])
    # A phone that opened the match but has not started it holds no field.
    live(late, game_ms=0, running=False)
    assert shown() == ([next_up, waiting], [])
    live(late)
    report_match(late, 2, 1)
    assert shown() == ([next_up, waiting], [])


def test_a_match_running_late_stays_on_the_venue_screen(client, public_tournament, stage):
    t = public_tournament
    t.timezone = "UTC"
    t.save()
    start = dt.datetime.combine(t.start_date, dt.time(10), tzinfo=dt.UTC)
    field = FieldFactory(tournament=t)
    late, second, _ = (
        MatchFactory(
            stage=stage, scheduled_start=start + n * 30 * MIN, duration=25 * MIN, field=field
        )
        for n in range(3)
    )
    ctx = client.get(reverse("tournament:venue_screen", args=[t.slug])).context
    setting = ctx["setting"]

    def shown():
        (page,) = screen.pages(t, setting, ctx["shape"], now=start + 40 * MIN)
        return [(row["live"], row["now"]) for row in page.sections[0]["rows"]]

    before = shown()
    assert before[0] == (second.pk, True) and late.pk not in dict(before)
    live(late)
    # The next one is not being played yet, whatever its time says.
    assert shown() == [(late.pk, True), (second.pk, False)][: len(before)]
    # Also on another league's page.
    other = StageFactory(league=LeagueFactory(tournament=t, abbrev="ZZ"))
    waiting = MatchFactory(
        stage=other, scheduled_start=second.scheduled_start, duration=25 * MIN, field=field
    )
    setting = client.get(reverse("tournament:venue_screen", args=[t.slug])).context["setting"]
    alone = replace(setting, leagues=(other.league,))
    for chosen in (setting, alone):
        theirs = screen.pages(t, chosen, ctx["shape"], now=start + 40 * MIN)[-1]
        assert [(r["live"], r["now"]) for r in theirs.sections[0]["rows"]] == [(waiting.pk, False)]


def test_pages_offer_a_place_for_the_score_until_there_is_a_result(
    client, public_tournament, stage
):
    match = MatchFactory(stage=stage, scheduled_start=timezone.now() + 10 * MIN)
    place = f'data-live="{match.pk}"'
    schedule = reverse("soccer:schedule", args=[public_tournament.slug])
    display = reverse("soccer:next_matches", args=[public_tournament.slug])
    for url in (schedule, display):
        html = client.get(url).content.decode()
        assert place in html and html.count("data-live-feed") == 1
    report_match(match, 1, 0)
    assert place not in client.get(schedule).content.decode()


def in_thread(call):
    """``call`` as another web process would do it: on its own database connection."""

    def run():
        try:
            call()
        finally:
            connection.close()

    thread = threading.Thread(target=run)
    thread.start()
    thread.join()


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(connection.vendor != "postgresql", reason="NOTIFY is PostgreSQL's")
def test_the_websocket_passes_on_each_change_once(public_tournament, stage, monkeypatch):
    """Slow: real threads and NOTIFY, and a phone has to cross the 12-hour line meanwhile."""
    match, foreign = MatchFactory(stage=stage), MatchFactory()
    live(match, home=0, away=0)
    live(foreign)
    monkeypatch.setattr(live_socket, "served", True)  # importing the entry point sets it
    from rcj_scoreboard.asgi import application

    monkeypatch.setattr(live_socket, "hub", live_socket.Hub())
    monkeypatch.setattr(live_socket, "TICK", 0.05)
    good_pass = live_push.live_pass(public_tournament)

    def change(target, **over):
        live(target, **over)
        live_push.push(target.pk)

    names = [match.home_team.name, match.away_team.name]

    async def scenario():
        page = Page(application)
        await page.say(good_pass)
        first = await page.news()
        assert first["all"] and [s["id"] for s in first["states"]] == [match.pk]

        await asyncio.to_thread(in_thread, lambda: change(foreign, home=5))
        await asyncio.to_thread(in_thread, lambda: change(match, home=1, away=0))
        (state,) = (await page.news())["states"]
        assert (state["id"], state["home"]) == (match.pk, 1)

        # A push without news of the phone says nothing; a heartbeat, that the phone is there.
        await asyncio.to_thread(in_thread, lambda: live_push.push(match.pk))
        await asyncio.sleep(0.2)
        while not page.sent.empty():
            assert "heard" not in json.loads((await page.message())["text"])

        def heartbeat():
            LiveState.objects.filter(match=match).update(last_seen=timezone.now())
            live_push.push(match.pk)

        await asyncio.to_thread(in_thread, heartbeat)
        assert (await page.news())["heard"] == [match.pk]

        def reopen():
            match.refresh_from_db()
            assert reopen_match(
                match=match, actor=UserFactory(), submitted_version=match.version
            ).ok

        def report():
            match.refresh_from_db()
            referee = UserFactory()
            assert commit_match_result_cas(
                match=match,
                payload=completion_payload(match, 1, 0, "", referee),
                submitted_version=match.version,
                actor=referee,
            )

        await asyncio.to_thread(in_thread, report)
        assert (await page.news())["states"][0]["final"]
        await asyncio.to_thread(in_thread, reopen)
        assert (await page.news())["states"][0]["final"] is None

        # A phone silent for too long is no longer followed, as in a fresh load.
        nearly = live_push.FOLLOWED_FOR - dt.timedelta(seconds=1)
        await asyncio.to_thread(in_thread, lambda: change(match, home=2, silent=nearly))
        assert (await page.news())["states"][0]["home"] == 2
        assert (await page.news())["gone"] == [match.pk]
        await asyncio.to_thread(in_thread, lambda: change(match, home=1, away=0))
        assert (await page.news())["states"]
        silent = live_push.FOLLOWED_FOR + MIN
        await asyncio.to_thread(in_thread, lambda: change(match, home=2, silent=silent))
        assert (await page.news())["gone"] == [match.pk]
        await asyncio.to_thread(in_thread, lambda: change(match, home=1, away=0))
        assert (await page.news())["states"]

        def hide():
            set_visibility(public_tournament, [match.pk], UNPUBLISH)

        await asyncio.to_thread(in_thread, hide)
        assert (await page.news())["gone"] == [match.pk]

        def show():
            set_visibility(public_tournament, [match.pk], PUBLISH)

        def swap():
            match.refresh_from_db()
            team = TeamFactory(league=stage.league)
            for entered in (team, match.away_team):
                StageEntryFactory(stage=stage, team=entered)
            change_teams(match, team, match.away_team, version=match.version, confirmed=True)
            set_visibility(public_tournament, [match.pk], PUBLISH)

        await asyncio.to_thread(in_thread, show)
        assert (await page.news())["states"]
        await asyncio.to_thread(in_thread, swap)
        (state,) = (await page.news())["states"]
        assert state["teams"] == names
        await page.leave()

        stranger = Page(application)
        await stranger.say("no pass")
        assert (await stranger.message()) == live_socket.PASS_EXPIRED

        # One address gets only some of the places, and each comes back when its page leaves.
        monkeypatch.setattr(live_socket, "MAX_PAGES_PER_ADDRESS", 1)
        first = Page(application)
        await first.say(good_pass)
        refused = Page(application)
        assert (await refused.message()) == {"type": "websocket.close"}
        elsewhere = Page(application, client="192.0.2.8")
        await elsewhere.say(good_pass)
        for page in (first, elsewhere):
            await page.leave()

        # A page that stays open has to show again that it may see the scores.
        monkeypatch.setattr(live_socket, "_lifetime", lambda: 0.2)
        stays = Page(application)
        await stays.say(good_pass)
        while (last := await stays.message())["type"] != "websocket.close":
            pass
        assert last == live_socket.PASS_EXPIRED
        await stays.task
        assert live_socket.hub.pages == {} and live_socket.hub.places.count == 0
        live_socket.hub._task.cancel()
        await asyncio.gather(live_socket.hub._task, return_exceptions=True)

    asyncio.run(scenario())


@pytest.mark.sweep
@pytest.mark.parametrize(("old", "new", "same"), [(None, None, True), (None, 5, False)])
def test_a_missing_time_left_is_compared_too(old, new, same):
    state = dict.fromkeys(("home", "away", "ms", "as_of"), 0) | {
        "down": False,
        "teams": None,
        "stage": "first_half",
        "running": True,
        "final": False,
    }
    assert live_socket._same_reading(state | {"left": old}, state | {"left": new}) is same


@pytest.mark.sweep
@pytest.mark.parametrize(("left", "same"), [(290_000, True), (280_000, False)])
def test_a_clock_that_counts_down_needs_no_new_message(left, same):
    """The controller never sends the time played (SSL)."""
    old = dict.fromkeys(("home", "away", "ms", "as_of"), 0) | {
        "down": True,
        "teams": None,
        "left": 300_000,
        "stage": "first_half",
        "running": True,
        "final": None,
    }
    assert live_socket._same_reading(old, old | {"as_of": 10_000, "left": left}) is same
