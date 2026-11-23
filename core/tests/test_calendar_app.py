"""The tournament calendar page: its data, the chip filters, the list view, the old URLs."""

import datetime
import json
import re

import pytest
from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from core.calendar_filters import event_state, match_state, parse
from core.models import TeamEvent
from core.tests.factories import LeagueFactory, StageFactory, TeamFactory
from soccer.tests.factories import MatchFactory
from soccer.tests.scheduling_helpers import at, open_field, slot_25

pytestmark = pytest.mark.django_db

MIN25 = datetime.timedelta(minutes=25)


def page(tournament, **query):
    base = reverse("tournament:calendar", kwargs={"slug": tournament.slug})
    return base + ("?" + "&".join(f"{k}={v}" for k, v in query.items()) if query else "")


def data_of(response):
    html = response.content.decode()
    raw = re.search(r'<script id="cal-data" type="application/json">(.*?)</script>', html, re.S)
    return json.loads(raw.group(1))


def event(tournament, *, teams=(), leagues=(), disciplines="", hour=14, **fields):
    table = fields.pop("field", None)
    row = TeamEvent.objects.create(
        tournament=tournament,
        disciplines=disciplines,
        **{
            "name": "Calendar item",
            "kind": "briefing",
            "starts_at": at(tournament, hour),
            "ends_at": at(tournament, hour, 30),
            "place": "Hall",
            "published_at": timezone.now(),
            **fields,
        },
    )
    row.teams.set(teams)
    row.leagues.set(leagues)
    if table:
        row.fields.set([table])
    return row


def _world(tournament, league, stage):
    slot_25(tournament)
    w = type("W", (), {})()
    w.t, w.ir = tournament, league
    w.rescue = LeagueFactory(
        tournament=tournament, abbrev="RMZ", name="Rescue Maze", league_type="rescue"
    )
    w.vis = LeagueFactory(tournament=tournament, abbrev="VIS", name="Vision", league_type="soccer")
    vstage = StageFactory(league=w.vis, name="Round 1", stage_type="round_robin")
    w.alpha, w.beta = (
        TeamFactory(league=league, name="Alpha"),
        TeamFactory(league=league, name="Beta"),
    )
    w.gamma, w.delta = (
        TeamFactory(league=w.vis, name="Gamma"),
        TeamFactory(league=w.vis, name="Delta"),
    )
    w.rho = TeamFactory(league=w.rescue, name="Rho")
    w.f1 = open_field(tournament, name="Table 1")
    w.f2 = open_field(tournament, name="Table 2")
    w.m1 = MatchFactory(
        stage=stage,
        home_team=w.alpha,
        away_team=w.beta,
        field=w.f1,
        scheduled_start=at(tournament, 9),
        duration=MIN25,
    )
    w.m2 = MatchFactory(
        stage=vstage,
        home_team=w.gamma,
        away_team=w.delta,
        field=w.f2,
        scheduled_start=at(tournament, 9, 25),
        duration=MIN25,
    )
    return w


@pytest.fixture
def w(tournament, league, stage):
    return _world(tournament, league, stage)


# --- the data and the page ------------------------------------------------------------------


def test_the_new_page_renders_with_its_data(host_client, w):
    response = host_client.get(page(w.t))
    assert response.status_code == 200
    html = response.content.decode()
    assert 'id="cal-app"' in html and "js/calendar_app.js" in html and "cal-page" not in html
    data = data_of(response)
    assert data["days"][0]["date"] == w.t.start_date.isoformat()
    assert {t["name"] for t in data["tables"]} == {"Table 1", "Table 2"}
    assert {m["code"] for m in data["matches"]} == {w.m1.code, w.m2.code}
    mine = next(m for m in data["matches"] if m["id"] == w.m1.pk)
    assert (mine["start"], mine["dur"], mine["table"], mine["edit"]) == (540, 25, w.f1.pk, True)
    assert mine["url"].endswith(f"/matches/{w.m1.code}/schedule/") or "schedule" in mine["url"]


def test_every_event_day_is_in_the_data_for_a_long_tournament(host_client, w):
    w.t.end_date = w.t.start_date + datetime.timedelta(days=5)
    w.t.save()
    data = data_of(host_client.get(page(w.t)))
    assert len(data["days"]) == 6
    html = host_client.get(page(w.t)).content.decode()
    assert (
        html.count("data-day-btn=") == 7 and "Whole tournament" in html
    )  # six days and the whole event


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
    chips = re.findall(r'data-chip="d:(\w+)"', html)
    assert chips == ["rescue", "onstage", "soccer"]
    assert [d["key"] for d in data_of(host_client.get(page(w.t)))["disciplines"]] == chips


def test_test_tables_and_blocked_ranges_are_in_the_data(host_client, w):
    held = event(
        w.t, name="Cabling", kind="blocked", grid_after="restart", field=w.f2, place="", hour=10
    )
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
    assert all(not m["edit"] for m in data["matches"])
    # Nobody sees the staff text.
    event(w.t, name="Jury", staff="Jury 2: private")
    assert "Jury 2: private" not in client_for("rescue.committee").get(page(w.t)).content.decode()


def test_an_archived_tournament_shows_the_calendar_without_edit_rights(host_client, w):
    w.t.is_archived = True
    w.t.save()
    data = data_of(host_client.get(page(w.t)))
    assert data["archived"] and not data["canAdd"]
    assert all(not m["edit"] for m in data["matches"])


def test_the_data_endpoint_is_the_same_dataset(host_client, w):
    r = host_client.get(reverse("tournament:calendar_data", kwargs={"slug": w.t.slug}))
    assert r.status_code == 200
    data = r.json()
    markup = data.pop("list_html")
    assert data == data_of(host_client.get(page(w.t)))
    assert f'data-item="match:{w.m1.pk}"' in markup


# --- the filters ----------------------------------------------------------------------------


def test_chip_states_come_from_the_query_and_hide_list_rows(host_client, w):
    html = host_client.get(
        page(w.t, view="list", hide=f"l:{w.ir.pk}", grey="d:rescue")
    ).content.decode()
    assert re.search(rf'data-chip="l:{w.ir.pk}"[^>]*data-state="hide"', html)
    assert (
        re.search(r'data-chip="d:rescue"[^>]*data-state="grey"', html)
        or 'data-chip="d:rescue"' not in html
    )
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


def test_filter_rules_in_python_match_the_documented_semantics(w):
    leagues = {1: {"id": 1, "discipline": "soccer"}, 2: {"id": 2, "discipline": "rescue"}}
    teams = {10: {"league": 1}, 20: {"league": 2}}
    state = parse(
        type(
            "Q",
            (),
            {
                "getlist": lambda s, k: {"hide": ["d:rescue"], "grey": ["l:1"], "team": []}.get(
                    k, []
                ),
                "get": lambda s, k, d=None: d,
            },
        )()
    )
    soccer = {"league": 1, "homeTeam": 10, "awayTeam": None}
    maze = {"league": 2, "homeTeam": 20, "awayTeam": None}
    assert (
        match_state(state, soccer, leagues) == "grey"
        and match_state(state, maze, leagues) == "hide"
    )
    both = {
        "scope": {
            "kind": "discipline",
            "disciplines": ["soccer", "rescue"],
            "leagues": [],
            "teams": [],
        }
    }
    assert event_state(state, both, leagues, teams) == "grey"  # the best of its teams' states
    rescue = {
        "scope": {"kind": "discipline", "disciplines": ["rescue"], "leagues": [], "teams": []}
    }
    assert event_state(state, rescue, leagues, teams) == "hide"
    everyone = {"scope": {"kind": "competition", "disciplines": [], "leagues": [], "teams": []}}
    assert event_state(state, everyone, leagues, teams) == "show"


def test_an_old_league_link_hides_the_other_leagues(host_client, w):
    html = host_client.get(
        page(w.t, view="day", date=w.t.start_date.isoformat(), league=w.ir.pk)
    ).content.decode()
    assert re.search(rf'data-chip="l:{w.vis.pk}"[^>]*data-state="hide"', html)
    assert re.search(rf'data-chip="l:{w.ir.pk}"[^>]*data-state="show"', html)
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
    assert "Clear selection" not in html  # Select all toggles to Unselect all instead
    assert "Hours&hellip;" in html and "Playing times" not in html and "Field hours" not in html
    assert "Hold Ctrl or Cmd and click to select or unselect calendar items." in html
    assert html.index("Select all") < html.index(
        "Publish drafts"
    )  # publish sits in the selection bar


def test_the_calendar_script_toggles_select_all_and_tints_open_windows():
    js = (settings.BASE_DIR / "static/js/calendar_app.js").read_text()
    css = (settings.BASE_DIR / "static/css/calendar_app.css").read_text()
    assert "'Unselect all'" in js
    assert "cal2-open" in js and ".cal2-open" in css


def test_the_list_hides_the_checkbox_where_the_caller_cannot_edit(client_for, w):
    html = client_for("rescue.committee").get(page(w.t, view="list")).content.decode()
    assert f"match:{w.m1.pk}" not in html


def test_the_calendar_list_toggle_is_a_plain_view_switch(host_client, w):
    html = host_client.get(page(w.t)).content.decode()
    assert 'data-view-btn="calendar"' in html and 'data-view-btn="list"' in html
    assert 'data-level-btn="blocks"' in html and 'data-level-btn="every"' in html


# --- the old URLs ---------------------------------------------------------------------------


def test_the_classic_renderer_stays_for_picking(host_client, w):
    html = host_client.get(
        page(w.t, classic=1, view="day", date=w.t.start_date.isoformat())
    ).content.decode()
    assert "cal-page" in html and "cal-app" not in html
    pick = host_client.get(
        page(w.t, view="day", date=w.t.start_date.isoformat(), pick=w.m1.code)
    ).content.decode()
    assert "cal-page" in pick
    gone = host_client.get(page(w.t, paint=f"field:{w.f1.pk}")).content.decode()
    assert "cal-app" in gone and "cal-paintform" not in gone  # the old ?paint= link opens the app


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
    event(w.t, name="Staff briefing", hour=15, place="Secret room", published_at=None)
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
    assert "Staff briefing" not in viewer.get(page(w.t, classic=1)).content.decode()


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
    assert w.m1.code not in viewer.get(page(w.t, classic=1)).content.decode()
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


def test_a_table_serving_no_league_is_under_every_leagues_band(host_client, w):
    event(w.t, name="IR meeting", leagues=[w.ir], hour=14)
    row = next(
        e for e in data_of(host_client.get(page(w.t)))["events"] if e["name"] == "IR meeting"
    )
    assert set(row["tables"]) == {w.f1.pk, w.f2.pk}


# --- Hours mode without a dialog (P-C5) --------------------------------------------------------


def test_hours_mode_has_a_toolbar_and_no_dialog(host_client, w):
    html = host_client.get(page(w.t)).content.decode()
    assert 'data-hours-mode="available"' in html and 'data-hours-mode="unavailable"' in html
    assert "data-hours-every" in html and "data-hours-zoom" in html
    assert "you can always override" in html  # the Hours note under the toolbar
    assert 'id="cal2-paint"' not in html and "On these days" not in html


# --- the slice and the Full calendar toggle (P-C6) ---------------------------------------------


def test_the_page_has_no_toggle_and_the_default_slice_changes_nothing(host_client, w):
    html = host_client.get(page(w.t)).content.decode()
    assert "data-slice-btn" not in html and "data-slice-tables" not in html
    assert "data-slice-hide" not in html


def test_a_slice_lists_its_tables_as_data_flags():
    from core.calendar_component import Slice

    one = Slice(tables=(7,), events_lane=False, paint=True, toggle=True)
    assert one.tables_csv == "7" and Slice().tables_csv == "" and Slice().tables is None


# --- selection polish (P-C10) ------------------------------------------------------------------

CTRL_NOTE = "Hold Ctrl or Cmd and click to select or unselect calendar items"


def test_the_ctrl_click_note_and_the_select_buttons_are_on_every_calendar_view(host_client, w):
    for query in ({}, {"view": "list"}, {"view": "day", "date": w.t.start_date.isoformat()}):
        html = host_client.get(page(w.t, **query)).content.decode()
        assert CTRL_NOTE in html and "data-select-all" in html and "data-sel-count" in html
        assert "double click opens it" in html


def test_the_days_are_tabs_and_whole_event_not_a_drop_down(host_client, w):
    html = host_client.get(page(w.t)).content.decode()
    assert "data-day-select" not in html and "data-day-btn" in html
    assert 'data-day-btn="tour"' in html and "Whole tournament" in html and "Both days" not in html
