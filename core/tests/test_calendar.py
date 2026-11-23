"""The event calendar: the row and source layer, the soccer and rescue providers, the page (#370)."""

import datetime
import pathlib
import zoneinfo

import pytest
from django.conf import settings
from django.urls import reverse

from core.calendar import (
    ALL_LANES,
    CalendarContext,
    CalItem,
    Lane,
    build_calendar,
    providers,
    register,
)
from core.roles import Cap
from core.tests.factories import LeagueFactory, StageFactory, TournamentFactory, make_event_block
from soccer.tests.scheduling_helpers import at, open_field, pending_match, scheduled_match

pytestmark = pytest.mark.django_db

D = datetime.date
T = datetime.time


class FakeStaff:
    def caps(self, league=None, sport=None):
        return frozenset(Cap)


def ctx_for(tz="Europe/London", dates=None, view="day", leagues=()):
    dates = dates or [D(2027, 4, 9)]
    return CalendarContext(
        tournament=None,
        tz=zoneinfo.ZoneInfo(tz),
        view=view,
        dates=list(dates),
        staff=FakeStaff(),
        leagues=list(leagues),
    )


class Fixed:
    """A provider that returns what it was given."""

    key = "fixed"

    def __init__(self, lanes, items):
        self._lanes, self._items = lanes, items

    def lanes(self, ctx):
        return self._lanes

    def items(self, ctx):
        return self._items


def item(ctx, lane, day, start, end, **kwargs):
    kwargs.setdefault("kind", "match")
    kwargs.setdefault("label", "M")
    return CalItem(lane=lane, start=ctx.at(day, start), end=ctx.at(day, end), **kwargs)


# --- the builder: rows ---------------------------------------------------------------------


def test_rows_count_five_minutes_from_the_first_whole_hour():
    ctx = ctx_for()
    grid = build_calendar(
        ctx,
        only=[Fixed([Lane("t1", "Table 1")], [item(ctx, "t1", D(2027, 4, 9), T(9, 20), T(10))])],
    )
    assert grid.first == T(9)
    assert grid.rows == 12  # 09:00 to 10:00
    (placed,) = grid.placed
    assert (placed.row, placed.row_span) == (5, 8)  # 09:20, 40 minutes
    assert (placed.start_label, placed.end_label) == ("09:20", "10:00")


def test_an_empty_calendar_gets_a_default_working_day():
    grid = build_calendar(ctx_for(), only=[Fixed([], [])])
    assert grid.first == T(9)
    assert grid.rows == 8 * 12
    assert grid.empty


def test_the_range_pads_to_whole_hours_over_all_days():
    ctx = ctx_for(dates=[D(2027, 4, 9), D(2027, 4, 10)])
    items = [
        item(ctx, "t1", D(2027, 4, 9), T(9, 40), T(10, 20)),
        item(ctx, "t1", D(2027, 4, 10), T(14, 5), T(14, 45)),
    ]
    grid = build_calendar(ctx, only=[Fixed([Lane("t1", "Table 1")], items)])
    assert grid.first == T(9)
    assert grid.rows == 6 * 12  # 09:00 to 15:00


def test_an_item_crossing_midnight_is_clipped_to_each_day():
    ctx = ctx_for(dates=[D(2027, 4, 9), D(2027, 4, 10)])
    night = CalItem(
        kind="info",
        lane=ALL_LANES,
        start=ctx.at(D(2027, 4, 9), T(23)),
        end=ctx.at(D(2027, 4, 10), T(1)),
        label="Night",
    )
    grid = build_calendar(ctx, only=[Fixed([Lane("t1", "Table 1", always=True)], [night])])
    assert len(grid.placed) == 2
    assert grid.placed[0].end_label == "24:00"
    assert grid.placed[1].start_label == "00:00"


def test_dst_change_day_keeps_wall_clock_rows():
    # Europe/Berlin springs forward at 02:00 on 2027-03-28; 03:30 sits at its wall-clock row.
    day = D(2027, 3, 28)
    ctx = ctx_for("Europe/Berlin", [day])
    grid = build_calendar(
        ctx, only=[Fixed([Lane("t1", "T")], [item(ctx, "t1", day, T(3, 30), T(4, 10))])]
    )
    (placed,) = grid.placed
    assert grid.first == T(3)
    assert (placed.row, placed.row_span) == (7, 8)


def test_half_hour_zones_keep_their_minutes():
    day = D(2027, 4, 9)
    ctx = ctx_for("Asia/Kolkata", [day])
    start = datetime.datetime(2027, 4, 9, 9, 15, tzinfo=zoneinfo.ZoneInfo("Asia/Kolkata"))
    one = CalItem("match", "t1", start, start + datetime.timedelta(minutes=40), "M")
    grid = build_calendar(ctx, only=[Fixed([Lane("t1", "T")], [one])])
    assert grid.placed[0].start_label == "09:15"
    assert (grid.placed[0].row, grid.placed[0].row_span) == (4, 8)


def test_a_lane_shows_only_on_the_days_it_has_items_unless_always():
    ctx = ctx_for(dates=[D(2027, 4, 9), D(2027, 4, 10)])
    lanes = [Lane("a", "A"), Lane("b", "B", always=True)]
    grid = build_calendar(ctx, only=[Fixed(lanes, [item(ctx, "a", D(2027, 4, 9), T(9), T(10))])])
    by_day = {(c.day, c.lane.key) for c in grid.columns}
    assert by_day == {(D(2027, 4, 9), "a"), (D(2027, 4, 9), "b"), (D(2027, 4, 10), "b")}


def test_an_all_lanes_row_spans_the_day_and_an_unknown_lane_is_dropped():
    ctx = ctx_for()
    lanes = [Lane("a", "A", always=True), Lane("b", "B", always=True)]
    rows = [
        item(ctx, ALL_LANES, D(2027, 4, 9), T(12), T(13), kind="lunch", label="Lunch"),
        item(ctx, "nope", D(2027, 4, 9), T(9), T(10)),
    ]
    grid = build_calendar(ctx, only=[Fixed(lanes, rows)])
    (placed,) = grid.placed
    assert (placed.col, placed.col_span) == (2, 2)


def test_a_day_with_no_lanes_keeps_a_placeholder_column():
    ctx = ctx_for(dates=[D(2027, 4, 9), D(2027, 4, 10)])
    grid = build_calendar(
        ctx, only=[Fixed([Lane("a", "A")], [item(ctx, "a", D(2027, 4, 9), T(9), T(10))])]
    )
    assert [c.lane.label for c in grid.columns if c.day == D(2027, 4, 10)] == ["Nothing planned"]


def test_providers_register_by_key():
    before = len(providers())

    class Mine(Fixed):
        key = "mine-for-this-test"

    register(Mine([], []))
    register(Mine([], []))
    assert len(providers()) == before + 1


# --- the page ------------------------------------------------------------------------------


def url(tournament, **query):
    base = reverse("tournament:calendar", kwargs={"slug": tournament.slug})
    # These tests are about the classic renderer (the new page is tested in test_calendar_app.py).
    query = {"classic": 1, **query}
    return base + "?" + "&".join(f"{k}={v}" for k, v in query.items())


@pytest.fixture
def soccer_day(tournament, league, stage):
    """Two matches on day one, on two tables, plus a lunch block."""
    first_field = open_field(tournament, name="Table 1")
    second_field = open_field(tournament, name="Table 2")
    one = scheduled_match(stage, start=at(tournament, 9), field=first_field)
    two = scheduled_match(stage, start=at(tournament, 9, 30), field=second_field)
    make_event_block(
        tournament=tournament,
        name="Lunch break",
        date=tournament.start_date,
        starts_at=T(11),
        ends_at=T(11, 30),
        kind="lunch",
    )
    return one, two


def test_the_day_view_shows_tables_matches_and_blocks(host_client, tournament, soccer_day):
    one, two = soccer_day
    html = host_client.get(url(tournament, view="day", date=tournament.start_date)).content.decode()
    assert "Table 1" in html and "Table 2" in html
    assert one.code in html and two.code in html
    assert "Lunch break" in html
    assert "cal-window" in html


def test_the_week_view_shows_league_bands(host_client, tournament, soccer_day):
    html = host_client.get(url(tournament, view="week")).content.decode()
    assert "IR · 2 matches" in html
    assert "09:00" in html


def test_a_pending_match_reads_as_to_be_decided(host_client, tournament, stage):
    field = open_field(tournament)
    scheduled_match(
        stage,
        start=at(tournament, 10),
        field=field,
        home_team=None,
        away_team=None,
        home_placeholder="Round 3 pairing",
        away_placeholder="Round 3 pairing",
    )
    html = host_client.get(url(tournament, view="day", date=tournament.start_date)).content.decode()
    assert "cal-pending" in html
    assert "Round 3 pairing v Round 3 pairing" in html


def test_a_clash_is_flagged_with_its_reason(host_client, tournament, stage):
    field = open_field(tournament)
    scheduled_match(stage, start=at(tournament, 9), field=field)
    scheduled_match(stage, start=at(tournament, 9, 10), field=field)
    html = host_client.get(url(tournament, view="day", date=tournament.start_date)).content.decode()
    assert "is-flagged" in html
    assert "Field used by two matches at once" in html


def test_matches_without_a_time_are_counted_in_a_note(host_client, tournament, stage):
    pending_match(stage)
    html = host_client.get(url(tournament, view="day", date=tournament.start_date)).content.decode()
    assert "1 soccer match has no time yet" in html


def test_the_league_filter_cuts_matches_and_scoped_blocks(host_client, tournament, league, stage):
    other = LeagueFactory(tournament=tournament, abbrev="OTH")
    other_stage = StageFactory(league=other)
    field = open_field(tournament)
    scheduled_match(stage, start=at(tournament, 9), field=field)
    scheduled_match(other_stage, start=at(tournament, 10), field=field)
    make_event_block(
        tournament=tournament,
        name="Only OTH",
        date=tournament.start_date,
        starts_at=T(12),
        ends_at=T(12, 30),
        kind="info",
        league=other,
    )
    make_event_block(
        tournament=tournament,
        name="Everyone",
        date=tournament.start_date,
        starts_at=T(13),
        ends_at=T(13, 30),
        kind="info",
    )
    html = host_client.get(
        url(tournament, view="day", date=tournament.start_date, league=league.pk)
    ).content.decode()
    assert "Everyone" in html
    assert "Only OTH" not in html
    assert "OTH-" not in html


def test_the_list_view_is_an_agenda(host_client, tournament, soccer_day):
    html = host_client.get(
        url(tournament, view="list", date=tournament.start_date)
    ).content.decode()
    assert "cal-agenda" in html
    assert soccer_day[0].code in html


def test_the_list_view_runs_in_time_order_then_by_field(host_client, tournament, league, stage):
    """#R44: one chronological list per day, not one block per field."""
    first = open_field(tournament, name="Table 1")
    second = open_field(tournament, name="Table 2")
    late = scheduled_match(stage, start=at(tournament, 10), field=first)
    nine_second = scheduled_match(stage, start=at(tournament, 9), field=second)
    nine_first = scheduled_match(stage, start=at(tournament, 9), field=first)
    make_event_block(
        tournament=tournament,
        name="Early break",
        date=tournament.start_date,
        starts_at=T(9),
        ends_at=T(9, 15),
        kind="lunch",
    )
    html = host_client.get(
        url(tournament, view="list", date=tournament.start_date)
    ).content.decode()
    order = [
        html.index(text) for text in ("Early break", nine_first.code, nine_second.code, late.code)
    ]
    assert order == sorted(order)


def test_the_lunch_window_is_drawn_as_an_inset_block_with_its_time(
    host_client, tournament, soccer_day
):
    """#R42: the lunch block is not a full-bleed band with its label at the bottom."""
    html = host_client.get(url(tournament, view="day", date=tournament.start_date)).content.decode()
    assert "cal-lunch cal-overlay" in html
    css = pathlib.Path(settings.BASE_DIR, "static/css/calendar.css").read_text(encoding="utf-8")
    assert ".cal-lunch.cal-overlay .cal-item-time { display: block; }" in css


def test_rescue_runs_are_read_only_cards_linking_to_the_run_overview(host_client, tournament):
    from rescue.tests.factories import RescueFieldFactory, RescueRunFactory

    rescue = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    stage = StageFactory(league=rescue, league_app="rescue", stage_type="line")
    field = RescueFieldFactory(tournament=tournament, name="Arena A")
    RescueRunFactory(stage=stage, field=field, start_time=at(tournament, 10), map=None)
    html = host_client.get(url(tournament, view="day", date=tournament.start_date)).content.decode()
    assert "Arena A" in html and "cal-run" in html
    assert "/rescue/runs/" in html


# --- who sees what -------------------------------------------------------------------------


def test_access(client_for, tournament, soccer_day):
    target = url(tournament, view="day", date=tournament.start_date)
    assert client_for("host").get(target).status_code == 200
    assert client_for("soccer.committee").get(target).status_code == 200
    assert client_for("viewer").get(target).status_code in (403, 404)
    assert client_for("anon").get(target).status_code in (302, 403, 404)


def test_a_rescue_committee_sees_blocks_but_no_soccer_matches(client_for, tournament, soccer_day):
    html = (
        client_for("rescue.committee")
        .get(url(tournament, view="day", date=tournament.start_date))
        .content.decode()
    )
    assert "Lunch break" in html
    assert soccer_day[0].code not in html
    assert "Table 1" not in html


def test_edit_links_need_the_edit_capability(
    client_for, schedule_viewer_for, tournament, soccer_day
):
    target = url(tournament, view="day", date=tournament.start_date)
    edit = reverse(
        "soccer:match_schedule", kwargs={"slug": tournament.slug, "number": soccer_day[0].number}
    )
    assert edit in client_for("host").get(target).content.decode()
    assert edit not in schedule_viewer_for(tournament).get(target).content.decode()


def test_the_query_count_does_not_grow_with_leagues_and_tables(
    host_client, tournament, django_assert_max_num_queries
):
    def add(n):
        for index in range(n):
            lg = LeagueFactory(tournament=tournament)
            st = StageFactory(league=lg)
            field = open_field(tournament)
            scheduled_match(st, start=at(tournament, 9, index * 5 % 60), field=field)

    target = url(tournament, view="day", date=tournament.start_date)
    add(2)
    host_client.get(target)  # warm caches that live across requests
    with django_assert_max_num_queries(60) as small:
        host_client.get(target)
    add(8)
    with django_assert_max_num_queries(len(small.captured_queries) + 2):
        host_client.get(target)


def test_the_view_and_league_are_remembered_per_user(host_client, tournament, league):
    host_client.get(url(tournament, view="day", league=league.pk))
    page = host_client.get(url(tournament))
    assert page.context["view_name"] == "day"
    assert page.context["league_filter"] == league
    cleared = host_client.get(url(tournament, clear=1))
    assert cleared.context["view_name"] == "week"


def test_an_archived_tournament_still_shows_the_calendar(host_client, tournament, soccer_day):

    tournament.is_archived = True
    tournament.save()
    response = host_client.get(url(tournament, view="day", date=tournament.start_date))
    assert response.status_code == 200


def test_the_sidebar_links_the_calendar_to_staff_only(client_for, tournament):
    other = TournamentFactory()
    assert other.pk != tournament.pk
    link = reverse("tournament:calendar", kwargs={"slug": tournament.slug})
    dash = reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
    assert link in client_for("host").get(dash).content.decode()


def test_the_tournament_view_shows_every_event_day(host_client, tournament):
    tournament.end_date = tournament.start_date + datetime.timedelta(days=9)
    tournament.save(update_fields=["end_date"])
    response = host_client.get(url(tournament, view="week"))
    assert len(response.context["shown_days"]) == 10
    html = response.content.decode()
    assert ">Tournament</a>" in html
    assert ">Week</a>" not in html
