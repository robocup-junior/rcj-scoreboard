"""The tournament calendar page: its data, the chip filters, the list view, the old URLs."""

import datetime
import json
import re
import urllib.parse

import pytest
from django.urls import reverse
from django.utils import timezone

from core.tests.factories import LeagueFactory
from soccer.models import Match
from soccer.tests.factories import MatchFactory, report_match
from soccer.tests.scheduling_helpers import at
from tests.helpers import calendar_world, data_of, event, page

pytestmark = pytest.mark.django_db

MIN25 = datetime.timedelta(minutes=25)


def league_pick(html):
    """``(ticked league ids, "Hide the other leagues" ticked)`` of the page's Leagues pick list."""
    tags = re.findall(r'<input[^>]*name="leagues"[^>]*>', html)
    picked = {int(re.search(r'value="(\d+)"', t).group(1)) for t in tags if " checked" in t}
    others = re.search(r"<input[^>]*data-league-others[^>]*>", html).group(0)
    return picked, " checked" in others


@pytest.fixture
def w(tournament, league, stage):
    return calendar_world(tournament, league, stage)


def _states(client, t, rows, **query):
    """``(html, {name: data-state})`` of the list view's rows for this query."""
    html = client.get(page(t, view="list", **query)).content.decode()
    found = {
        name: re.search(rf'data-item="{item}" data-state="(\w+)"', html).group(1)
        for name, item in rows.items()
    }
    return html, found


# --- the data and the page ------------------------------------------------------------------


def test_the_calendar_data_and_its_event_bands(host_client, w):
    """The page's dataset: matches, tables, slot lengths, disciplines, event scopes and bands."""
    from soccer.models import LeagueScheduleOverrides as LeagueScheduleOverride

    LeagueScheduleOverride.objects.update_or_create(
        league=w.rescue, defaults={"match_duration": datetime.timedelta(minutes=14)}
    )
    LeagueFactory(tournament=w.t, abbrev="ONS", league_type="onstage")
    held = event(w.t, name="Cabling", kind="blocked", grid_after="restart", field=w.f2, hour=10)
    event(w.t, name="Lunch", kind="lunch", hour=12)
    event(w.t, name="Soccer briefing", disciplines="soccer", hour=13)
    event(w.t, name="IR briefing", leagues=[w.ir], hour=15)
    event(w.t, name="Interview", teams=[w.alpha], hour=16)
    event(w.t, name="Jury", teams=[w.alpha, w.beta], hour=17)
    event(w.t, name="IR any table", leagues=[w.ir], hour=10)
    response = host_client.get(page(w.t))
    html = response.content.decode()
    assert 'id="cal-app"' in html and "js/calendar_app.js" in html
    data = data_of(response)
    assert data["days"][0]["date"] == w.t.start_date.isoformat()
    assert {t["name"] for t in data["tables"]} == {"Table 1", "Table 2"}
    assert {m["code"] for m in data["matches"]} == {w.m1.code, w.m2.code}
    mine = next(m for m in data["matches"] if m["id"] == w.m1.pk)
    assert (mine["start"], mine["dur"], mine["table"], mine["edit"]) == (540, 25, w.f1.pk, True)
    assert mine["url"] is None  # scheduled on the calendar (its match panel), no page of its own
    # Grid lines follow each league's slot length; the anchor is the earliest table opening.
    slots = {lg["abbrev"]: lg["slot"] for lg in data["leagues"]}
    assert slots["RMZ"] == 14 and slots["IR"] == 25 and slots["VIS"] == 25
    ir = next(lg for lg in data["leagues"] if lg["abbrev"] == "IR")
    assert ir["anchors"][w.t.start_date.isoformat()] == 540
    # Disciplines in order, and the Leagues pick list groups by them in the same order.
    disciplines = data["disciplines"]
    assert [d["key"] for d in disciplines] == ["rescue", "onstage", "soccer"]
    box = html.split('id="cal2-leagues"')[1]
    headings = re.findall(r'class="pl-title">([^<]+)</label>', box)
    assert headings[: len(disciplines)] == [d["label"] for d in disciplines]
    # Test tables and blocked ranges.
    table = next(t for t in data["tables"] if t["id"] == w.f2.pk)
    assert table["test"] is False and table["windows"]
    blocked = next(e for e in data["events"] if e["id"] == held.pk)
    assert blocked["table"] == w.f2.pk and blocked["segments"][0]["start"] == 600
    # Scope kinds.
    kinds = {e["name"]: e["scope"]["kind"] for e in data["events"]}
    expected = {
        "Lunch": "competition",
        "Soccer briefing": "discipline",
        "IR briefing": "league",
        "Interview": "team",
        "Jury": "group",
    }
    assert {name: kinds[name] for name in expected} == expected
    # A table serving no league is under every league's band.
    free = next(e for e in data["events"] if e["name"] == "IR any table")
    assert set(free["tables"]) == {w.f1.pk, w.f2.pk}

    # Bands: an event is drawn across the tables of its scope.
    w.f1.leagues.set([w.ir])
    w.f2.leagues.set([w.vis])
    event(w.t, name="Band lunch", kind="lunch", hour=12)
    event(w.t, name="Band soccer", disciplines="soccer", hour=13)
    event(w.t, name="Band IR", leagues=[w.ir], hour=14)
    event(w.t, name="Band team", teams=[w.gamma], hour=15)
    event(w.t, name="Band rescue", leagues=[w.rescue], hour=16)
    tables = {e["name"]: e["tables"] for e in data_of(host_client.get(page(w.t)))["events"]}
    assert set(tables["Band lunch"]) == {w.f1.pk, w.f2.pk}  # the whole competition: every table
    assert set(tables["Band soccer"]) == {w.f1.pk, w.f2.pk}
    assert tables["Band IR"] == [w.f1.pk]  # a league: its tables
    assert tables["Band team"] == [w.f2.pk]  # a team: its league's tables
    assert tables["Band rescue"] == []  # no table serves it: the Events lane only

    # An archived tournament shows the calendar without edit rights.
    w.t.is_archived = True
    w.t.save()
    archived = data_of(host_client.get(page(w.t)))
    assert archived["archived"] and not archived["canAdd"]
    assert all(not m["edit"] for m in archived["matches"])


def test_the_data_endpoint_is_the_page_load_with_the_same_query(host_client, w):
    """Filters and Show by change in place through the data endpoint: with the page's query it
    answers what the page opened with that query has (dataset, list, Show by bar, Day list)."""
    queries = [
        {"by": "people", "mode": "count"},
        {"hide": "l:{ir}", "grey": "d:rescue", "view": "list"},
        {"day": "tour", "detail": "blocks"},
    ]
    url = reverse("tournament:calendar_data", kwargs={"slug": w.t.slug})
    for query in queries:
        query = {k: v.format(alpha=w.alpha.pk, ir=w.ir.pk) for k, v in query.items()}
        r = host_client.get(url, query)
        assert r.status_code == 200
        data = r.json()
        markup = data.pop("list_html")
        bar = data.pop("by_html")
        days = data.pop("day_html")
        loaded = host_client.get(page(w.t, **query))
        html = loaded.content.decode()
        assert data == data_of(loaded), query
        # The page's list rows (and their filter states) are the endpoint's.
        rows = re.findall(r'data-item="([^"]+)" data-state="(\w+)"', html)
        assert rows and rows == re.findall(r'data-item="([^"]+)" data-state="(\w+)"', markup)
        assert ("data-people-form" in bar) == (query.get("by") == "people")
        assert ("data-people-form" in html) == (query.get("by") == "people")
        assert 'id="cal2-day"' in days and days in html


# --- the filters and the list view ----------------------------------------------------------


def test_the_chips_and_filters_set_the_state_of_each_list_row(host_client, w):
    mine = event(w.t, name="Alpha interview", teams=[w.alpha], hour=10)
    league_wide = event(w.t, name="IR briefing", leagues=[w.ir], hour=11)
    soccer_wide = event(w.t, name="Soccer briefing", disciplines="soccer", hour=12)
    everyone = event(w.t, name="Lunch", kind="lunch", hour=13)
    theirs = event(w.t, name="Gamma interview", teams=[w.gamma], hour=14)
    rescue_only = event(w.t, name="Maze", disciplines="rescue", hour=15)
    both = event(w.t, name="Both", disciplines="soccer,rescue", hour=16)
    opening = event(w.t, name="Opening", kind="ceremony", hour=8)

    # The Leagues pick list: only the leagues still shown are ticked; one is hidden, so the
    # others are hidden ("Hide the other leagues").
    html = host_client.get(
        page(w.t, view="list", hide=f"l:{w.ir.pk}", grey="d:rescue")
    ).content.decode()
    assert league_pick(html) == ({w.vis.pk}, True)
    row = html.split(f'data-item="match:{w.m1.pk}"')[1].split(">")[0]
    assert "hidden" in row
    other = html.split(f'data-item="match:{w.m2.pk}"')[1].split(">")[0]
    assert "hidden" not in other
    # The list is chronological per day, with a checkbox per row.
    order = [m.group(1) for m in re.finditer(r'data-item="(\w+:\d+)"', html)]
    assert order.index(f"event:{opening.pk}") < order.index(f"match:{w.m1.pk}")
    assert order.index(f"match:{w.m1.pk}") < order.index(f"match:{w.m2.pk}")
    assert html.count("data-row-select") >= 3  # events and matches can be selected

    # The team filter keeps the team's matches and the events tied to it.
    rows = {
        "m1": f"match:{w.m1.pk}",
        "m2": f"match:{w.m2.pk}",
        **{e.name: f"event:{e.pk}" for e in (mine, league_wide, soccer_wide, everyone)},
        **{e.name: f"event:{e.pk}" for e in (theirs, rescue_only, both)},
    }
    _, found = _states(host_client, w.t, rows, team=w.alpha.pk)
    assert found["m1"] == "show"  # the team's own match
    assert found["m2"] == "grey"  # other teams' matches are greyed
    for kept in (mine, league_wide, soccer_wide, everyone):
        assert found[kept.name] == "show", kept.name
    for dimmed in (theirs, rescue_only):
        assert found[dimmed.name] == "grey", dimmed.name
    _, hidden = _states(host_client, w.t, rows, team=w.alpha.pk, others="hide")
    assert hidden["m2"] == "hide"

    # Hide and grey chips: grey one league (the other soccer league and an event its teams
    # share stay shown), then all of soccer (an event is the best of its teams' states).
    names = {"m1": "m1", "m2": "m2", "both": "Both", "rescue": "Maze", "lunch": "Lunch"}
    chips = {key: rows[name] for key, name in names.items()}
    cases = [
        ("l:{ir}", {"m1": "grey", "m2": "show", "both": "show", "rescue": "hide", "lunch": "show"}),
        (
            "d:soccer",
            {"m1": "grey", "m2": "grey", "both": "grey", "rescue": "hide", "lunch": "show"},
        ),
    ]
    for grey, expected in cases:
        _, shown = _states(host_client, w.t, chips, hide="d:rescue", grey=grey.format(ir=w.ir.pk))
        assert shown == expected, grey

    # An old league link hides the other leagues.
    html = host_client.get(
        page(w.t, view="day", date=w.t.start_date.isoformat(), league=w.ir.pk)
    ).content.decode()
    assert league_pick(html) == ({w.ir.pk}, True)
    assert f'data-day="{w.t.start_date.isoformat()}"' in html


def test_the_published_chips_grey_what_is_in_none_of_the_states_switched_on(host_client, w):
    # m1: published, changed since (its snapshot differs); m2: published as it is.
    w.m1.published_snapshot = {"start": None}
    w.m1.save()
    internal = MatchFactory(
        stage=w.m1.stage,
        home_team=w.alpha,
        away_team=w.beta,
        field=w.f1,
        scheduled_start=at(w.t, 10),
        duration=MIN25,
        visibility="internal",
    )
    draft = event(w.t, name="Draft", hour=11, published_at=None)
    rows = {
        "changed": f"match:{w.m1.pk}",
        "published": f"match:{w.m2.pk}",
        "internal": f"match:{internal.pk}",
        "draft": f"event:{draft.pk}",
        "live": f"event:{event(w.t, name='Live', hour=12).pk}",
    }

    def states(**query):
        html, found = _states(host_client, w.t, rows, **query)
        return found, set(re.findall(r'data-pub-chip="(\w+)" aria-pressed="true"', html))

    assert states(pub="not") == (
        {
            "changed": "grey",
            "published": "grey",
            "internal": "show",
            "draft": "show",
            "live": "grey",
        },
        {"not"},
    )
    assert states(pub="published,changed") == (
        {
            "changed": "show",
            "published": "show",
            "internal": "grey",
            "draft": "grey",
            "live": "show",
        },
        {"published", "changed"},
    )
    # "Review on the calendar" switches on what waits for Publish.
    assert states(review=1) == (
        {
            "changed": "show",
            "published": "grey",
            "internal": "show",
            "draft": "show",
            "live": "grey",
        },
        {"not", "changed"},
    )
    # The list's item links send people back to the calendar: ``?review=1&focus=...`` selects
    # and jumps once, so the way back carries the chips Review switched on, not Review itself.
    html = host_client.get(
        page(w.t, view="list", review=1, focus=f"event:{draft.pk}")
    ).content.decode()
    nexts = re.findall(r'\?next=([^"]+)"', html)
    assert nexts  # the item's link and "+ Add item"
    calendar = reverse("tournament:calendar", kwargs={"slug": w.t.slug})
    for back in nexts:
        assert urllib.parse.unquote(back) == f"{calendar}?view=list&pub=not,changed"


# --- the old URLs ---------------------------------------------------------------------------


def test_the_old_urls_open_the_calendar(host_client, tournament):
    from core.tests.factories import FieldFactory

    table = FieldFactory(tournament=tournament)
    gone = host_client.get(page(tournament, paint=f"field:{table.pk}")).content.decode()
    assert "cal-app" in gone and "cal-paintform" not in gone
    r = host_client.get(reverse("tournament:team_event_list", kwargs={"slug": tournament.slug}))
    assert r.status_code == 302 and r["Location"] == page(tournament, view="list")


# --- matches that are not on the grid --------------------------------------------------------


def test_matches_off_the_grid_wait_in_the_tray_and_the_grid_range_follows_the_playing_times(
    host_client, w, stage
):
    def match(**kwargs):
        return MatchFactory(stage=stage, home_team=w.alpha, away_team=w.beta, **kwargs)

    before = data_of(host_client.get(page(w.t)))
    assert (before["from"], before["to"]) == (8 * 60, 13 * 60)  # tables 09:00-12:00 + 1 hour
    later = match(field=w.f2, scheduled_start=at(w.t, 11), duration=MIN25)
    inside = match(field=w.f1, scheduled_start=at(w.t, 11, 30), duration=MIN25)
    loose = match(field=None, scheduled_start=at(w.t, 11), duration=MIN25)
    played = report_match(match(), 2, 1)
    forfeited = report_match(match(), status=Match.Status.FORFEITED, home_points=3, away_points=0)
    no_field = report_match(match(field=None), 2, 1, scheduled_start=at(w.t, 11))
    response = host_client.get(page(w.t))
    data = data_of(response)
    assert (data["from"], data["to"]) == (before["from"], before["to"])
    placed = {m["id"] for m in data["matches"]}
    assert {w.m1.pk, later.pk, inside.pk} <= placed
    # A match with a start but no table waits in the tray.
    assert loose.pk not in placed
    tray = next(m for m in data["unplaced"] if m["id"] == loose.pk)
    assert (tray["table"], tray["start"], tray["day"]) == (None, None, None) and tray["edit"]
    # A played match without a time, or with a time but no field, waits in the played section
    # and is still draggable back onto the calendar; a forfeited one is in neither list.
    for done in (played, no_field):
        assert done.pk not in placed
        tray = next(m for m in data["unplaced"] if m["id"] == done.pk)
        assert tray["done"] and tray["edit"] and (tray["day"], tray["table"]) == (None, None)
    assert forfeited.pk not in {m["id"] for m in data["unplaced"] + data["matches"]}
    assert "data-tray-played" in response.content.decode()
    # The block drag moves every editable match of the group key, hidden or not: the data
    # carries the key and the edit flag of each, and the preview names them all.
    ours = [m for m in data["matches"] if m["stage"] == stage.pk]
    assert {w.m1.pk, later.pk} <= {m["id"] for m in ours}
    assert len({m["groupKey"] for m in ours}) == 1 and all(m["edit"] for m in ours)
    ripple = reverse(
        "soccer:stage_ripple", kwargs={"slug": w.t.slug, "abbrev": w.ir.abbrev, "pk": stage.pk}
    )
    body = {"minutes": "25", "action": "preview", "matches": [w.m1.pk, later.pk]}
    for m in (w.m1, later):
        body[f"version_{m.pk}"] = m.version
    html = host_client.post(ripple, body).content.decode()
    assert w.m1.code in html and later.code in html
    # A played match without a time stays in the results list.
    results = host_client.get(reverse("soccer:results_entry", kwargs={"slug": w.t.slug}))
    assert played.code in results.content.decode()

    # A match beyond the margin still widens the grid: nothing is cut off.
    match(field=w.f1, scheduled_start=at(w.t, 14, 10), duration=MIN25)
    beyond = data_of(host_client.get(page(w.t)))
    assert beyond["from"] == 8 * 60 and beyond["to"] == 15 * 60


def test_days_outside_the_tournament_dates_are_shown_and_marked(host_client, w):
    late = at(w.t, 10) + datetime.timedelta(days=(w.t.end_date - w.t.start_date).days + 2)
    # Saved there after a confirmed warning; the factory writes it directly.
    stray = MatchFactory(
        stage=w.m1.stage, home_team=w.alpha, away_team=w.beta, field=w.f1, scheduled_start=late
    )
    # A setup evening the day before, one across the last night into the day after, and one
    # ending at midnight: each keeps its time on its own days.
    before = datetime.timedelta(days=-1)
    after = datetime.timedelta(days=(w.t.end_date - w.t.start_date).days)
    setup = event(w.t, starts_at=at(w.t, 18) + before, ends_at=at(w.t, 20) + before)
    over = at(w.t, 22) + after
    night = event(w.t, starts_at=over, ends_at=over + datetime.timedelta(hours=4))
    to_midnight = event(w.t, starts_at=at(w.t, 22), ends_at=at(w.t, 0) + datetime.timedelta(days=1))
    data = data_of(host_client.get(page(w.t)))
    day = late.date().isoformat()
    shown = {d["date"]: d for d in data["days"]}
    assert shown[day]["outside"] and "outside the tournament dates" in shown[day]["full"]
    assert not shown[w.t.start_date.isoformat()].get("outside")
    assert [d["date"] for d in data["days"]] == sorted(shown)  # in date order
    card = next(m for m in data["matches"] if m["id"] == stray.pk)
    assert card["day"] == day and card["outside"]
    assert not next(m for m in data["matches"] if m["id"] == w.m1.pk).get("outside")
    last = w.t.end_date
    eve = (w.t.start_date + before).isoformat()
    next_day = (last + datetime.timedelta(days=1)).isoformat()
    assert shown[eve]["outside"] and shown[next_day]["outside"]
    segments = {e["id"]: e["segments"] for e in data["events"]}
    assert segments[setup.pk] == [{"day": eve, "start": 18 * 60, "end": 20 * 60}]
    assert segments[night.pk] == [
        {"day": last.isoformat(), "start": 22 * 60, "end": 1440},
        {"day": next_day, "start": 0, "end": 2 * 60},
    ]
    first = w.t.start_date.isoformat()
    assert segments[to_midnight.pk] == [{"day": first, "start": 22 * 60, "end": 1440}]

    # The calendar still opens on a tournament day, and the outside day can be picked.
    def state(response):
        html = response.content.decode()
        raw = re.search(
            r'<script id="cal-state" type="application/json">(.*?)</script>', html, re.S
        )
        return json.loads(raw.group(1))

    assert state(host_client.get(page(w.t)))["day"] != day
    assert state(host_client.get(page(w.t, day=day)))["day"] == day


# --- Q6: drafts are for people who can edit the schedule ------------------------------------


def test_q6_viewers_see_published_matches_and_events_only(
    client_for, schedule_viewer_for, host_client, w, stage
):
    event(w.t, name="Rescue only", leagues=[w.rescue])
    event(w.t, name="Everyone")
    committee = client_for("rescue.committee")
    data = data_of(committee.get(page(w.t)))
    assert {lg["abbrev"] for lg in data["leagues"]} == {"RMZ"}
    assert data["matches"] == []
    assert {"Rescue only", "Everyone"} <= {e["name"] for e in data["events"]}
    # Nobody sees the staff text; the list view carries no soccer match row for this caller.
    event(w.t, name="Jury", staff="Jury 2: private")
    assert "Jury 2: private" not in committee.get(page(w.t)).content.decode()
    assert f"match:{w.m1.pk}" not in committee.get(page(w.t, view="list")).content.decode()

    # Drafts: editors see them, a schedule.view-only caller does not.
    event(w.t, name="Staff briefing", hour=15, published_at=None)
    event(w.t, name="Teams briefing", published_at=timezone.now(), hour=16)
    for role in ("host", "soccer.committee"):
        client = host_client if role == "host" else client_for(role)
        names = {e["name"] for e in data_of(client.get(page(w.t)))["events"]}
        assert {"Staff briefing", "Teams briefing"} <= names, role
    viewer = schedule_viewer_for(w.t)  # schedule.view only
    response = viewer.get(page(w.t))
    names = {e["name"] for e in data_of(response)["events"]}
    assert "Teams briefing" in names and "Staff briefing" not in names
    assert "Staff briefing" not in response.content.decode()
    data_url = reverse("tournament:calendar_data", kwargs={"slug": w.t.slug})
    refreshed = {e["name"] for e in viewer.get(data_url).json()["events"]}
    assert "Staff briefing" not in refreshed
    assert "Staff briefing" not in viewer.get(page(w.t, view="list")).content.decode()

    # Internal matches are for schedule editors.
    w.m1.visibility = "internal"
    w.m1.save(update_fields=["visibility"])
    committee_soccer = client_for("soccer.committee")
    for client in (host_client, committee_soccer):
        assert w.m1.code in {m["code"] for m in data_of(client.get(page(w.t)))["matches"]}
    response = viewer.get(page(w.t))
    assert {m["code"] for m in data_of(response)["matches"]} == {w.m2.code}
    assert w.m1.code not in response.content.decode()
    assert w.m1.code not in {m["code"] for m in viewer.get(data_url).json()["matches"]}
    assert w.m1.code not in viewer.get(page(w.t, view="list")).content.decode()
    # The unplaced tray does not count an internal match either.
    w.m2.visibility = "internal"
    w.m2.scheduled_start = None
    w.m2.save(update_fields=["visibility", "scheduled_start"])
    assert w.m2.code not in viewer.get(page(w.t)).content.decode()
    # ... and the fixtures pages hide it from viewers.
    url = reverse(
        "soccer:stage_progress",
        kwargs={"slug": w.t.slug, "abbrev": stage.league.abbrev, "pk": stage.pk},
    )
    assert w.m1.code in host_client.get(url).content.decode()
    assert w.m1.code in committee_soccer.get(url).content.decode()
    assert w.m1.code not in viewer.get(url).content.decode()


# --- the page's toolbar: the grid's size and the paintable tables ----------------------------


def test_the_grid_size_is_kept_for_the_user(host_client, tournament):
    from core.tests.factories import FieldFactory

    url = reverse("tournament:calendar_grid_size", kwargs={"slug": tournament.slug})

    def grid():
        html = host_client.get(page(tournament)).content.decode()
        return html.split("data-calendar-host")[1].split(">")[0]

    assert "style=" not in grid()
    r = host_client.post(url, {"w": 900, "h": 520}, content_type="application/json")
    assert r.status_code == 200
    assert 'style="width:900px;height:520px;"' in grid()
    # Back to the default size: nothing is kept.
    host_client.post(url, {"w": None, "h": None}, content_type="application/json")
    assert "style=" not in grid()
    # Not a number of pixels (JSON's Infinity / NaN): refused, nothing kept.
    for raw in ('{"w": Infinity}', '{"h": NaN}'):
        assert host_client.post(url, raw, content_type="application/json").status_code == 400
    assert "style=" not in grid()

    # The Fields & rooms page keeps its own size.
    def venue():
        html = host_client.get(reverse("tournament:locations", kwargs={"slug": tournament.slug}))
        return html.content.decode().split("data-calendar-host")[1].split(">")[0]

    r = host_client.post(url + "?page=venue", {"h": 400}, content_type="application/json")
    assert r.status_code == 200
    assert 'style="height:400px;"' in venue()
    assert "style=" not in grid()  # the calendar keeps its own size
    bad = host_client.post(url + "?page=nope", {"h": 400}, content_type="application/json")
    assert bad.status_code == 400

    # The data tells the page which tables can be painted (W-11).
    table = FieldFactory(tournament=tournament)
    data = host_client.get(
        reverse("tournament:calendar_data", kwargs={"slug": tournament.slug})
    ).json()
    row = next(t for t in data["tables"] if t["id"] == table.pk)
    assert row["paintable"] is True and row["digest"]
    assert data["canPaint"] is True and data["urls"]["paint"]


def test_every_location_column_is_tinted_with_its_effective_hours(host_client, w):
    """A room and a rescue field with no hours of their own show the tournament's hours (the
    rescue field through its league's default), as the soccer fields show theirs."""
    from core.models import Field
    from core.tests.factories import FieldFactory

    w.t.day_starts_at, w.t.day_ends_at = datetime.time(8), datetime.time(18)
    w.t.save(update_fields=["day_starts_at", "day_ends_at"])
    room = FieldFactory(tournament=w.t, name="Interview room", group=Field.Group.ROOM)
    line = FieldFactory(tournament=w.t, name="Line A", group=Field.Group.RESCUE)
    tables = {t["id"]: t for t in data_of(host_client.get(page(w.t)))["tables"]}
    day = w.t.start_date.isoformat()
    for field in (room, line):
        assert tables[field.pk]["windows"][day] == [[480, 1080]], field.name
    assert tables[w.f1.pk]["windows"][day] == [[540, 720]]  # its own hours
