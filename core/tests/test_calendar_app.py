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


# --- the data and the page ------------------------------------------------------------------


def test_the_new_page_renders_with_its_data(host_client, w):
    response = host_client.get(page(w.t))
    assert response.status_code == 200
    html = response.content.decode()
    assert 'id="cal-app"' in html and "js/calendar_app.js" in html and "cal-page" not in html
    for name in ("event_categories", "ical_links"):
        href = reverse(f"tournament:{name}", kwargs={"slug": w.t.slug})
        assert html.count(f'href="{href}"') == 1  # one button, no second one in the header
    data = data_of(response)
    assert data["days"][0]["date"] == w.t.start_date.isoformat()
    assert {t["name"] for t in data["tables"]} == {"Table 1", "Table 2"}
    assert {m["code"] for m in data["matches"]} == {w.m1.code, w.m2.code}
    mine = next(m for m in data["matches"] if m["id"] == w.m1.pk)
    assert (mine["start"], mine["dur"], mine["table"], mine["edit"]) == (540, 25, w.f1.pk, True)
    assert mine["url"] is None  # scheduled on the calendar (its match panel), no page of its own
    # Every event day is in the data for a long tournament.
    w.t.end_date = w.t.start_date + datetime.timedelta(days=5)
    w.t.save()
    assert len(data_of(host_client.get(page(w.t)))["days"]) == 6


def test_grid_lines_follow_each_leagues_slot_length(host_client, w):
    from soccer.models import LeagueScheduleOverrides as LeagueScheduleOverride

    LeagueScheduleOverride.objects.update_or_create(
        league=w.rescue, defaults={"match_duration": datetime.timedelta(minutes=14)}
    )
    data = data_of(host_client.get(page(w.t)))
    slots = {lg["abbrev"]: lg["slot"] for lg in data["leagues"]}
    assert slots["RMZ"] == 14 and slots["IR"] == 25 and slots["VIS"] == 25
    # The anchor is the earliest table opening of the day (09:00).
    ir = next(lg for lg in data["leagues"] if lg["abbrev"] == "IR")
    assert ir["anchors"][w.t.start_date.isoformat()] == 540


def test_disciplines_are_listed_rescue_onstage_soccer(host_client, w):
    LeagueFactory(tournament=w.t, abbrev="ONS", league_type="onstage")
    html = host_client.get(page(w.t)).content.decode()
    disciplines = data_of(host_client.get(page(w.t)))["disciplines"]
    assert [d["key"] for d in disciplines] == ["rescue", "onstage", "soccer"]
    # The Leagues pick list groups the leagues by discipline, in the same order.
    box = html.split('id="cal2-leagues"')[1]
    headings = re.findall(r'class="pl-title">([^<]+)</label>', box)
    assert headings[: len(disciplines)] == [d["label"] for d in disciplines]


def test_test_tables_and_blocked_ranges_are_in_the_data(host_client, w):
    held = event(w.t, name="Cabling", kind="blocked", grid_after="restart", field=w.f2, hour=10)
    data = data_of(host_client.get(page(w.t)))
    table = next(t for t in data["tables"] if t["id"] == w.f2.pk)
    assert table["test"] is False and table["windows"]  # test flag arrives with step 5
    blocked = next(e for e in data["events"] if e["id"] == held.pk)
    assert blocked["table"] == w.f2.pk and blocked["segments"][0]["start"] == 600


def test_event_scope_kinds_and_wide_bands_are_in_the_data(host_client, w):
    event(w.t, name="Lunch", kind="lunch", hour=12)
    event(w.t, name="Soccer briefing", disciplines="soccer", hour=13)
    event(w.t, name="IR briefing", leagues=[w.ir], hour=15)
    event(w.t, name="Interview", teams=[w.alpha], hour=16)
    event(w.t, name="Jury", teams=[w.alpha, w.beta], hour=17)
    data = data_of(host_client.get(page(w.t)))
    kinds = {e["name"]: e["scope"]["kind"] for e in data["events"]}
    assert kinds == {
        "Lunch": "competition",
        "Soccer briefing": "discipline",
        "IR briefing": "league",
        "Interview": "team",
        "Jury": "group",
    }


def test_the_page_is_cut_to_the_leagues_the_caller_may_see(client_for, w):
    event(w.t, name="Rescue only", leagues=[w.rescue])
    event(w.t, name="Everyone")
    data = data_of(client_for("rescue.committee").get(page(w.t)))
    assert {lg["abbrev"] for lg in data["leagues"]} == {"RMZ"}
    assert data["matches"] == []
    assert {e["name"] for e in data["events"]} == {"Rescue only", "Everyone"}
    # Nobody sees the staff text; the list view carries no soccer match row for this caller.
    event(w.t, name="Jury", staff="Jury 2: private")
    committee = client_for("rescue.committee")
    assert "Jury 2: private" not in committee.get(page(w.t)).content.decode()
    assert f"match:{w.m1.pk}" not in committee.get(page(w.t, view="list")).content.decode()


def test_an_archived_tournament_shows_the_calendar_without_edit_rights(host_client, w):
    w.t.is_archived = True
    w.t.save()
    data = data_of(host_client.get(page(w.t)))
    assert data["archived"] and not data["canAdd"]
    assert all(not m["edit"] for m in data["matches"])


def test_the_data_endpoint_is_the_page_load_with_the_same_query(host_client, w):
    """Filters and Show by change in place through the data endpoint: with the page's query it
    answers what the page opened with that query has (dataset, list, Show by bar, Day list)."""
    queries = [
        {},
        {"by": "team", "team": "{alpha}"},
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


# --- the filters ----------------------------------------------------------------------------


def test_chip_states_come_from_the_query_and_hide_list_rows(host_client, w):
    html = host_client.get(
        page(w.t, view="list", hide=f"l:{w.ir.pk}", grey="d:rescue")
    ).content.decode()
    # The Leagues pick list: only the leagues still shown are ticked; one is hidden, so the
    # others are hidden ("Hide the other leagues").
    assert league_pick(html) == ({w.vis.pk}, True)
    row = html.split(f'data-item="match:{w.m1.pk}"')[1].split(">")[0]
    assert "hidden" in row
    other = html.split(f'data-item="match:{w.m2.pk}"')[1].split(">")[0]
    assert "hidden" not in other


def test_the_team_filter_keeps_the_teams_matches_and_the_events_tied_to_it(host_client, w):
    mine = event(w.t, name="Alpha interview", teams=[w.alpha], hour=10)
    league_wide = event(w.t, name="IR briefing", leagues=[w.ir], hour=11)
    soccer_wide = event(w.t, name="Soccer briefing", disciplines="soccer", hour=12)
    everyone = event(w.t, name="Lunch", kind="lunch", hour=13)
    theirs = event(w.t, name="Gamma interview", teams=[w.gamma], hour=14)
    rescue_only = event(w.t, name="Rescue briefing", disciplines="rescue", hour=15)
    html = host_client.get(page(w.t, view="list", team=w.alpha.pk)).content.decode()

    def state(item):
        return re.search(rf'data-item="{item}" data-state="(\w+)"', html).group(1)

    assert state(f"match:{w.m1.pk}") == "show"  # the team's own match
    assert state(f"match:{w.m2.pk}") == "grey"  # other teams' matches are greyed
    for kept in (mine, league_wide, soccer_wide, everyone):
        assert state(f"event:{kept.pk}") == "show", kept.name
    for dimmed in (theirs, rescue_only):
        assert state(f"event:{dimmed.pk}") == "grey", dimmed.name
    hidden = host_client.get(
        page(w.t, view="list", team=w.alpha.pk, others="hide")
    ).content.decode()
    assert re.search(rf'data-item="match:{w.m2.pk}" data-state="hide"', hidden)


def test_hide_and_grey_chips_set_the_state_of_each_list_row(host_client, w):
    rows = {
        "m1": f"match:{w.m1.pk}",
        "m2": f"match:{w.m2.pk}",
        "both": f"event:{event(w.t, name='Both', disciplines='soccer,rescue', hour=10).pk}",
        "rescue": f"event:{event(w.t, name='Maze', disciplines='rescue', hour=11).pk}",
        "lunch": f"event:{event(w.t, name='Lunch', kind='lunch', hour=12).pk}",
    }
    cases = [
        # Grey one league: the other soccer league and an event its teams share stay shown.
        ("l:{ir}", {"m1": "grey", "m2": "show", "both": "show", "rescue": "hide", "lunch": "show"}),
        # Grey all of soccer: an event is the best of its teams' states, so soccer+rescue is grey.
        (
            "d:soccer",
            {"m1": "grey", "m2": "grey", "both": "grey", "rescue": "hide", "lunch": "show"},
        ),
    ]
    for grey, expected in cases:
        html = host_client.get(
            page(w.t, view="list", hide="d:rescue", grey=grey.format(ir=w.ir.pk))
        ).content.decode()
        shown = {
            name: re.search(rf'data-item="{item}" data-state="(\w+)"', html).group(1)
            for name, item in rows.items()
        }
        assert shown == expected, grey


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
    rows = {
        "changed": f"match:{w.m1.pk}",
        "published": f"match:{w.m2.pk}",
        "internal": f"match:{internal.pk}",
        "draft": f"event:{event(w.t, name='Draft', hour=11, published_at=None).pk}",
        "live": f"event:{event(w.t, name='Live', hour=12).pk}",
    }

    def states(**query):
        html = host_client.get(page(w.t, view="list", **query)).content.decode()
        found = {
            name: re.search(rf'data-item="{item}" data-state="(\w+)"', html).group(1)
            for name, item in rows.items()
        }
        on = set(re.findall(r'data-pub-chip="(\w+)" aria-pressed="true"', html))
        return found, on

    assert states() == (dict.fromkeys(rows, "show"), set())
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


def test_a_return_from_an_item_keeps_the_review_chips_but_does_not_review_again(host_client, w):
    """The list's item links send people back to the calendar: ``?review=1&focus=…`` selects
    and jumps once, so the way back carries the chips Review switched on, not Review itself."""
    draft = event(w.t, name="Draft", hour=11, published_at=None)
    html = host_client.get(
        page(w.t, view="list", review=1, focus=f"event:{draft.pk}")
    ).content.decode()
    nexts = re.findall(r'\?next=([^"]+)"', html)
    assert nexts  # the item's link and "+ Add item"
    calendar = reverse("tournament:calendar", kwargs={"slug": w.t.slug})
    for back in nexts:
        assert urllib.parse.unquote(back) == f"{calendar}?view=list&pub=not,changed"


def test_an_old_league_link_hides_the_other_leagues(host_client, w):
    html = host_client.get(
        page(w.t, view="day", date=w.t.start_date.isoformat(), league=w.ir.pk)
    ).content.decode()
    assert league_pick(html) == ({w.ir.pk}, True)
    assert f'data-day="{w.t.start_date.isoformat()}"' in html


# --- the list view --------------------------------------------------------------------------


def test_the_list_is_chronological_per_day_with_a_checkbox_per_row(host_client, w):
    event(w.t, name="Opening", kind="ceremony", hour=8)
    html = host_client.get(page(w.t, view="list")).content.decode()
    assert 'data-view="list"' in html
    order = [m.group(1) for m in re.finditer(r'data-item="(\w+:\d+)"', html)]
    first_event = next(i for i, k in enumerate(order) if k.startswith("event:"))
    assert first_event < order.index(f"match:{w.m1.pk}") < order.index(f"match:{w.m2.pk}")
    assert html.count("data-row-select") >= 3  # events and matches can be selected
    assert "Select all" in html and "Select area" in html
    assert "Clear selection" not in html and "data-sel-clear" not in html  # one Select all toggle
    assert "Open &amp; closed times&hellip;" in html and "Hours&hellip;" not in html
    # The Ctrl/Cmd note sits by the tools, not behind the help button.
    hint = html.index("Hold Ctrl or Cmd and click to select or unselect calendar items.")
    assert hint < html.index('aria-label="Help and legend"')
    assert "Publish drafts" not in html  # retired: Publish sits beside Select all
    tools = html.split('aria-label="Calendar tools"')[1].split("data-selbar")[0]
    assert tools.index("data-select-all") < tools.index("data-calendar-publish")
    assert tools.index("data-calendar-publish") < tools.index("data-select-area")
    assert "data-calendar-publish" not in html.split("data-selbar")[1]  # one Publish button


# --- the old URLs ---------------------------------------------------------------------------


def test_the_old_paint_link_opens_the_app(host_client, w):
    gone = host_client.get(page(w.t, paint=f"field:{w.f1.pk}")).content.decode()
    assert "cal-app" in gone and "cal-paintform" not in gone


def test_old_view_links_still_work(host_client, w):
    for query in ({"view": "week"}, {"view": "day", "date": "2000-01-01"}, {"view": "list"}):
        assert host_client.get(page(w.t, **query)).status_code == 200


def test_the_events_page_redirects_to_the_list(host_client, w):
    r = host_client.get(reverse("tournament:team_event_list", kwargs={"slug": w.t.slug}))
    assert r.status_code == 302 and r["Location"] == page(w.t, view="list")


def test_v3_6_a_match_with_a_start_but_no_table_waits_in_the_tray(host_client, w, stage):
    loose = MatchFactory(
        stage=stage,
        home_team=w.alpha,
        away_team=w.beta,
        field=None,
        scheduled_start=at(w.t, 11),
        duration=MIN25,
    )
    data = data_of(host_client.get(page(w.t)))
    assert loose.pk not in {m["id"] for m in data["matches"]}
    tray = next(m for m in data["unplaced"] if m["id"] == loose.pk)
    assert (tray["table"], tray["start"], tray["day"]) == (None, None, None) and tray["edit"]
    assert w.m1.pk in {m["id"] for m in data["matches"]}


def test_a_played_match_without_a_time_waits_in_the_tray_under_its_own_heading(
    host_client, w, stage
):
    played = report_match(MatchFactory(stage=stage, home_team=w.alpha, away_team=w.beta), 2, 1)
    forfeited = report_match(
        MatchFactory(stage=stage, home_team=w.beta, away_team=w.alpha),
        status=Match.Status.FORFEITED,
        home_points=3,
        away_points=0,
    )
    response = host_client.get(page(w.t))
    data = data_of(response)
    tray = next(m for m in data["unplaced"] if m["id"] == played.pk)
    # Done (the tray's played section) and still draggable back onto the calendar.
    assert tray["done"] and tray["edit"] and (tray["day"], tray["table"]) == (None, None)
    assert forfeited.pk not in {m["id"] for m in data["unplaced"] + data["matches"]}
    html = response.content.decode()
    assert "data-tray-played" in html and "Played matches without a time or field" in html


def test_a_day_outside_the_tournament_dates_with_a_match_is_shown_and_marked(host_client, w):
    late = at(w.t, 10) + datetime.timedelta(days=(w.t.end_date - w.t.start_date).days + 2)
    # Saved there after a confirmed warning; the factory writes it directly.
    stray = MatchFactory(
        stage=w.m1.stage, home_team=w.alpha, away_team=w.beta, field=w.f1, scheduled_start=late
    )
    data = data_of(host_client.get(page(w.t)))
    day = late.date().isoformat()
    shown = {d["date"]: d for d in data["days"]}
    assert shown[day]["outside"] and "outside the tournament dates" in shown[day]["full"]
    assert not shown[w.t.start_date.isoformat()].get("outside")
    assert [d["date"] for d in data["days"]] == sorted(shown)  # in date order
    card = next(m for m in data["matches"] if m["id"] == stray.pk)
    assert card["day"] == day and card["outside"]
    assert not next(m for m in data["matches"] if m["id"] == w.m1.pk).get("outside")

    # The calendar still opens on a tournament day, and the outside day can be picked.
    def state(response):
        html = response.content.decode()
        raw = re.search(
            r'<script id="cal-state" type="application/json">(.*?)</script>', html, re.S
        )
        return json.loads(raw.group(1))

    assert state(host_client.get(page(w.t)))["day"] != day
    assert state(host_client.get(page(w.t, day=day)))["day"] == day


def test_a_calendar_item_outside_the_tournament_dates_puts_its_days_on_the_calendar(host_client, w):
    # A setup evening the day before, saved after a confirmed warning, one across the last night
    # into the day after, and one ending at midnight: each keeps its time on its own days.
    before = datetime.timedelta(days=-1)
    after = datetime.timedelta(days=(w.t.end_date - w.t.start_date).days)
    setup = event(w.t, starts_at=at(w.t, 18) + before, ends_at=at(w.t, 20) + before)
    late = at(w.t, 22) + after
    night = event(w.t, starts_at=late, ends_at=late + datetime.timedelta(hours=4))
    to_midnight = event(w.t, starts_at=at(w.t, 22), ends_at=at(w.t, 0) + datetime.timedelta(days=1))
    data = data_of(host_client.get(page(w.t)))
    last = w.t.end_date
    eve = (w.t.start_date + before).isoformat()
    next_day = (last + datetime.timedelta(days=1)).isoformat()
    shown = {d["date"]: d for d in data["days"]}
    assert shown[eve]["outside"] and shown[next_day]["outside"]
    segments = {e["id"]: e["segments"] for e in data["events"]}
    assert segments[setup.pk] == [{"day": eve, "start": 18 * 60, "end": 20 * 60}]
    assert segments[night.pk] == [
        {"day": last.isoformat(), "start": 22 * 60, "end": 1440},
        {"day": next_day, "start": 0, "end": 2 * 60},
    ]
    first = w.t.start_date.isoformat()
    assert segments[to_midnight.pk] == [{"day": first, "start": 22 * 60, "end": 1440}]


def test_a_played_match_with_a_time_but_no_field_waits_in_the_tray_to_get_one(
    host_client, w, stage
):
    played = report_match(
        MatchFactory(stage=stage, home_team=w.alpha, away_team=w.beta, field=None),
        2,
        1,
        scheduled_start=at(w.t, 11),
    )
    data = data_of(host_client.get(page(w.t)))
    assert played.pk not in {m["id"] for m in data["matches"]}
    tray = next(m for m in data["unplaced"] if m["id"] == played.pk)
    assert tray["done"] and tray["edit"] and (tray["day"], tray["table"]) == (None, None)


def test_a_played_match_without_a_time_stays_in_the_results_list(host_client, w, stage):
    played = report_match(MatchFactory(stage=stage, home_team=w.alpha, away_team=w.beta), 2, 1)
    html = host_client.get(
        reverse("soccer:results_entry", kwargs={"slug": w.t.slug})
    ).content.decode()
    assert played.code in html


def test_v3_23_the_grid_range_follows_the_playing_times_not_where_the_matches_are(
    host_client, w, stage
):
    before = data_of(host_client.get(page(w.t)))
    assert (before["from"], before["to"]) == (8 * 60, 13 * 60)  # tables 09:00-12:00 + 1 hour
    MatchFactory(
        stage=stage,
        home_team=w.alpha,
        away_team=w.beta,
        field=w.f1,
        scheduled_start=at(w.t, 11, 30),
        duration=MIN25,
    )
    inside = data_of(host_client.get(page(w.t)))
    assert (inside["from"], inside["to"]) == (before["from"], before["to"])
    # A match beyond the margin still widens it: nothing is cut off.
    MatchFactory(
        stage=stage,
        home_team=w.alpha,
        away_team=w.beta,
        field=w.f1,
        scheduled_start=at(w.t, 14, 10),
        duration=MIN25,
    )
    beyond = data_of(host_client.get(page(w.t)))
    assert beyond["from"] == 8 * 60 and beyond["to"] == 15 * 60


def test_v3_7_the_dataset_names_the_whole_round_and_the_ripple_preview_takes_all_of_it(
    host_client, w, stage
):
    """The block drag moves every editable match of the group key, hidden or not: the data carries
    the key and the edit flag of each, and the preview the page posts to names them all."""
    later = MatchFactory(
        stage=stage,
        home_team=w.alpha,
        away_team=w.beta,
        field=w.f2,
        scheduled_start=at(w.t, 11),
        duration=MIN25,
    )
    data = data_of(host_client.get(page(w.t)))
    ours = [m for m in data["matches"] if m["stage"] == stage.pk]
    assert {m["id"] for m in ours} == {w.m1.pk, later.pk}
    assert len({m["groupKey"] for m in ours}) == 1 and all(m["edit"] for m in ours)
    ripple = reverse(
        "soccer:stage_ripple",
        kwargs={"slug": w.t.slug, "abbrev": w.ir.abbrev, "pk": stage.pk},
    )
    body = {"minutes": "25", "action": "preview", "matches": [w.m1.pk, later.pk]}
    for m in (w.m1, later):
        body[f"version_{m.pk}"] = m.version
    response = host_client.post(ripple, body)
    assert response.status_code == 200
    html = response.content.decode()
    assert w.m1.code in html and later.code in html


def test_the_calendar_data_tells_the_page_which_tables_can_be_painted(host_client, tournament):
    """W-11: painting playing times lives on the new calendar; the data carries the digest."""
    from core.tests.factories import FieldFactory

    table = FieldFactory(tournament=tournament)
    data = host_client.get(
        reverse("tournament:calendar_data", kwargs={"slug": tournament.slug})
    ).json()
    row = next(t for t in data["tables"] if t["id"] == table.pk)
    assert row["paintable"] is True and row["digest"]
    assert data["canPaint"] is True and data["urls"]["paint"]


# --- Q6: drafts are for people who can edit the schedule ------------------------------------


def test_q6_viewers_see_published_events_only_and_editors_see_drafts(
    client_for, schedule_viewer_for, host_client, w
):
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
    assert "Secret room" not in response.content.decode()
    # The refresh endpoint and the list view say the same.
    refreshed = {
        e["name"]
        for e in viewer.get(reverse("tournament:calendar_data", kwargs={"slug": w.t.slug})).json()[
            "events"
        ]
    }
    assert "Staff briefing" not in refreshed
    assert "Staff briefing" not in viewer.get(page(w.t, view="list")).content.decode()


def test_q6_internal_matches_are_for_schedule_editors_in_the_calendar(
    client_for, schedule_viewer_for, host_client, w
):
    w.m1.visibility = "internal"
    w.m1.save(update_fields=["visibility"])
    editor = client_for("soccer.committee")
    for client in (host_client, editor):
        assert w.m1.code in {m["code"] for m in data_of(client.get(page(w.t)))["matches"]}
    viewer = schedule_viewer_for(w.t)  # schedule.view only
    response = viewer.get(page(w.t))
    assert {m["code"] for m in data_of(response)["matches"]} == {w.m2.code}
    assert w.m1.code not in response.content.decode()
    refreshed = viewer.get(reverse("tournament:calendar_data", kwargs={"slug": w.t.slug})).json()
    assert w.m1.code not in {m["code"] for m in refreshed["matches"]}
    assert w.m1.code not in viewer.get(page(w.t, view="list")).content.decode()
    # The unplaced tray does not count an internal match either.
    w.m2.visibility = "internal"
    w.m2.scheduled_start = None
    w.m2.save(update_fields=["visibility", "scheduled_start"])
    assert w.m2.code not in viewer.get(page(w.t)).content.decode()


def test_q6_internal_matches_are_hidden_from_viewers_on_the_fixtures_pages(
    client_for, schedule_viewer_for, host_client, w, stage
):
    w.m1.visibility = "internal"
    w.m1.save(update_fields=["visibility"])
    url = reverse(
        "soccer:stage_progress",
        kwargs={"slug": w.t.slug, "abbrev": stage.league.abbrev, "pk": stage.pk},
    )
    assert w.m1.code in host_client.get(url).content.decode()
    assert w.m1.code in client_for("soccer.committee").get(url).content.decode()
    assert w.m1.code not in schedule_viewer_for(w.t).get(url).content.decode()


# --- bands (P-C4): an event is drawn across the tables of its scope ---------------------------


def test_an_event_band_covers_the_tables_of_its_scope(host_client, w):
    # A table serving no league is under every league's band.
    event(w.t, name="IR any table", leagues=[w.ir], hour=10)
    free = next(
        e for e in data_of(host_client.get(page(w.t)))["events"] if e["name"] == "IR any table"
    )
    assert set(free["tables"]) == {w.f1.pk, w.f2.pk}
    w.f1.leagues.set([w.ir])
    w.f2.leagues.set([w.vis])
    everyone = event(w.t, name="Lunch", kind="lunch", hour=12)
    soccer = event(w.t, name="Soccer briefing", disciplines="soccer", hour=13)
    one = event(w.t, name="IR meeting", leagues=[w.ir], hour=14)
    teamish = event(w.t, name="Interview", teams=[w.gamma], hour=15)
    rescue = event(w.t, name="Rescue talk", leagues=[w.rescue], hour=16)
    tables = {e["name"]: e["tables"] for e in data_of(host_client.get(page(w.t)))["events"]}
    assert set(tables["Lunch"]) == {w.f1.pk, w.f2.pk}  # the whole competition: every table
    assert set(tables["Soccer briefing"]) == {w.f1.pk, w.f2.pk}
    assert tables["IR meeting"] == [w.f1.pk]  # a league: its tables
    assert tables["Interview"] == [w.f2.pk]  # a team: its league's tables
    assert tables["Rescue talk"] == []  # no table serves it: the Events lane only
    assert everyone and soccer and one and teamish and rescue


# --- round 2: the page's toolbar, the grid's size, the hours tint ---------------------------


def test_the_grid_size_is_kept_for_the_user(host_client, w):
    url = reverse("tournament:calendar_grid_size", kwargs={"slug": w.t.slug})

    def grid():
        html = host_client.get(page(w.t)).content.decode()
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
        html = host_client.get(reverse("tournament:locations", kwargs={"slug": w.t.slug})).content
        return html.decode().split("data-calendar-host")[1].split(">")[0]

    r = host_client.post(url + "?page=venue", {"h": 400}, content_type="application/json")
    assert r.status_code == 200
    assert 'style="height:400px;"' in venue()
    assert "style=" not in grid()  # the calendar keeps its own size
    bad = host_client.post(url + "?page=nope", {"h": 400}, content_type="application/json")
    assert bad.status_code == 400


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
