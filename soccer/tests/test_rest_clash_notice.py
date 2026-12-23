"""The shared clash notice (SSC-024, SSC-025): one notice with the same words, look and Resolve
above the Calendar, a stage's Fixtures page and the referee planner, and as the Dashboard's
to-do, while a team's matches clash in the stored schedule."""

import datetime

import pytest
from django.template.loader import render_to_string
from django.urls import reverse

from core.models import TodoDismissal
from core.scopes import StaffSnapshot
from core.setup.todo import TodoContext, league_todo
from core.tests.factories import StageFactory, make_event_block
from soccer.importance import ImportanceContext
from soccer.models import Match
from soccer.schedule import ripple
from soccer.schedule import warnings as registry
from soccer.schedule.autoplace import predict_autoplace
from soccer.schedule.clash_notices import clash_notices
from soccer.tests.calendar_moves_helpers import Group, run_variants
from soccer.tests.factories import SoccerStageConfigFactory
from soccer.tests.scheduling_helpers import at, open_field, pending_match, scheduled_match, slot_25
from soccer.views.autoplace import _AutoplaceReport, _proposed_row
from tests.audit_guard import unlogged_writes

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]

TEXT = "1 match is dangerously close to a team's other schedule items: IR Round 1."


def clash(tournament, stage):
    """A team plays 09:00-09:25 and again at 09:35: 10 minutes, under the 30-minute rest."""
    slot_25(tournament)
    template = tournament.schedule_template
    template.rest_threshold_minutes = 30
    template.save()
    field = open_field(tournament)
    first = scheduled_match(stage, start=at(tournament, 9), field=field)
    second = scheduled_match(
        stage, start=at(tournament, 9, 35), field=field, home_team=first.home_team
    )
    return first, second


def _rest_url(stage):
    return reverse(
        "soccer:stage_rest_clashes",
        kwargs={
            "slug": stage.league.tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
        },
    )


def _todo(stage):
    ctx = TodoContext.load(
        stage.league.tournament, staff=StaffSnapshot(everything=True), leagues=[stage.league]
    )
    return [i for i in league_todo(stage.league, ctx=ctx) if i.step == registry.TEAM_REST]


def _notice_html(notice, actionable=True):
    return render_to_string(
        "components/clash_notice.html", {"notice": notice, "actionable": actionable}
    )


def _page(client, name, **kwargs):
    return client.get(reverse(name, kwargs=kwargs)).content.decode()


def _a_rest_clash_is_a_to_do_with_resolve_until_the_match_moves(clash, stage):
    _first, second = clash
    (item,) = _todo(stage)
    assert item.title == (
        "Resolve 1 match of IR Round 1 that is dangerously close to a team's other schedule items"
    )
    assert item.required and not item.done and item.stage == stage
    assert item.notice.text == TEXT and item.url == _rest_url(stage) + "#schedule-problems"

    second.scheduled_start = at(stage.league.tournament, 10)
    second.save()
    assert _todo(stage) == []


def _the_notice_counts_matches_and_names_the_stage(clash, stage):
    first, _second = clash
    tournament = stage.league.tournament
    scheduled_match(stage, start=at(tournament, 10, 10), home_team=first.home_team)
    (notice,) = clash_notices(tournament)
    assert notice.count == 2
    assert notice.text == (
        "2 matches are dangerously close to a team's other schedule items: IR Round 1."
    )


def _the_same_notice_stands_above_the_calendar_fixtures_and_referee_planner(
    host_client, clash, tournament, stage
):
    SoccerStageConfigFactory(stage=stage, rr_legs=1)
    other = StageFactory(league=stage.league, name="Round 2", stage_type="round_robin")
    SoccerStageConfigFactory(stage=other, rr_legs=1)
    (notice,) = clash_notices(tournament)
    component = _notice_html(notice)
    slug = tournament.slug
    calendar = _page(host_client, "tournament:calendar", slug=slug)
    plan = _page(host_client, "soccer:referee_plan", slug=slug)
    kw = {"slug": slug, "abbrev": stage.league.abbrev}
    fixtures = _page(host_client, "tournament:entry_list", pk=stage.pk, **kw)
    for page in (calendar, plan, fixtures):
        assert component in page
        assert 'data-clash-notice="team_rest"' in page and "Resolve…" in page
    assert _rest_url(stage) + "#schedule-problems" in calendar
    # A stage's Fixtures page shows its own clashes only.
    assert "data-clash-notice" not in _page(host_client, "tournament:entry_list", pk=other.pk, **kw)


def _the_dashboard_to_do_is_the_same_component(host_client, clash, tournament):
    (notice,) = clash_notices(tournament)
    dashboard = _page(host_client, "tournament:dashboard", slug=tournament.slug)
    assert _notice_html(notice) in dashboard


def _a_team_in_two_places_at_once_is_a_red_line_of_the_same_notice(
    host_client, clash, tournament, stage
):
    first, _second = clash
    scheduled_match(stage, start=at(tournament, 9, 10), home_team=first.home_team)
    notices = clash_notices(tournament)
    assert [n.kind for n in notices] == [registry.TEAM_OVERLAP, registry.TEAM_REST]
    assert "alert-danger" in _notice_html(notices[0])
    assert notices[0].text == "1 match puts a team in two places at once: IR Round 1."
    calendar = _page(host_client, "tournament:calendar", slug=tournament.slug)
    assert 'data-clash-notice="team_overlap"' in calendar


def _no_notice_without_a_clash_and_no_menu_entry_for_rest_clashes(host_client, tournament, stage):
    slot_25(tournament)
    field = open_field(tournament)
    first = scheduled_match(stage, start=at(tournament, 9), field=field)
    scheduled_match(stage, start=at(tournament, 11), field=field, home_team=first.home_team)
    for name in ("tournament:calendar", "tournament:dashboard"):
        page = _page(host_client, name, slug=tournament.slug)
        assert "data-clash-notice" not in page
        assert _rest_url(stage) not in page


def _only_people_who_may_schedule_see_the_notice(schedule_viewer_for, clash, tournament):
    viewer = schedule_viewer_for(tournament)
    page = _page(viewer, "tournament:calendar", slug=tournament.slug)
    assert "data-clash-notice" not in page


def _dismissing_the_to_do_quiets_the_notice_until_a_new_clash(
    host_client, clash, tournament, stage
):
    first, _second = clash
    (notice,) = clash_notices(tournament)
    for key in notice.pair_keys:
        TodoDismissal.objects.create(tournament=tournament, key=key)
    assert "data-clash-notice" not in _page(
        host_client, "tournament:calendar", slug=tournament.slug
    )

    scheduled_match(stage, start=at(tournament, 10, 10), home_team=first.home_team)
    assert "data-clash-notice" in _page(host_client, "tournament:calendar", slug=tournament.slug)


def _a_new_earlier_clash_on_a_dismissed_later_match_comes_back(
    host_client, clash, tournament, stage
):
    _first, second = clash
    (notice,) = clash_notices(tournament)
    for key in notice.pair_keys:
        TodoDismissal.objects.create(tournament=tournament, key=key)

    # The same later match now also comes 10 minutes after another match of its away team.
    scheduled_match(
        stage, start=at(tournament, 9), field=open_field(tournament), home_team=second.away_team
    )

    (again,) = clash_notices(tournament)
    assert again.matches == (second,)
    assert "data-clash-notice" in _page(host_client, "tournament:calendar", slug=tournament.slug)


def _a_dismissed_notice_stays_quiet_when_one_of_its_clashes_is_played(
    host_client, clash, tournament, stage
):
    first, second = clash
    third = scheduled_match(stage, start=at(tournament, 11), field=open_field(tournament))
    fourth = scheduled_match(
        stage, start=at(tournament, 11, 35), field=open_field(tournament), home_team=third.home_team
    )
    (notice,) = clash_notices(tournament)
    assert notice.matches == (second, fourth)

    def todo_post(name):
        url = reverse(f"tournament:{name}", kwargs={"slug": tournament.slug})
        return host_client.post(url, {"key": notice.key})

    todo_post("todo_dismiss")
    with unlogged_writes("test setup: only the status matters, as if its result were in"):
        Match.objects.filter(pk=first.pk).update(status=Match.Status.COMPLETED)

    (left,) = clash_notices(tournament)
    assert left.matches == (fourth,) and left.key != notice.key
    assert "data-clash-notice" not in _page(
        host_client, "tournament:calendar", slug=tournament.slug
    )
    assert [i.state for i in _todo(stage)] == ["dismissed"]

    # Putting the old notice back is no longer possible by its key, so the host puts back the one
    # that is left; it stays back when the played clash returns (the result is withdrawn).
    notice = left
    todo_post("todo_restore")
    assert [i.state for i in _todo(stage)] == ["open"]
    assert "data-clash-notice" in _page(host_client, "tournament:calendar", slug=tournament.slug)
    with unlogged_writes("test setup: the result is withdrawn"):
        Match.objects.filter(pk=first.pk).update(status=first.status)
    assert [n.matches for n in clash_notices(tournament)] == [(second, fourth)]
    assert [i.state for i in _todo(stage)] == ["open"]


def _ripple_and_auto_place_name_an_event_overlap_the_same_way(host_client, tournament, stage):
    """Both flag a lunch overlap with the same amber pill and the registry's sentence."""
    flag = render_to_string(
        "soccer/_warning_confirm.html", {"part": "flag", "kind": registry.TEAM_EVENT_OVERLAP}
    )
    assert registry.name(registry.TEAM_EVENT_OVERLAP) in flag and "pill warn" in flag
    slot_25(tournament)
    template = tournament.schedule_template
    template.grid_anchor = datetime.time(9)
    template.rest_threshold_minutes = 0
    template.save()
    open_field(tournament, start=datetime.time(9), end=datetime.time(13))
    make_event_block(
        tournament=tournament,
        date=tournament.start_date,
        kind="lunch",
        name="Lunch",
        starts_at=datetime.time(9),
        ends_at=datetime.time(13),
    )
    pending_match(stage)
    result = predict_autoplace(stage, n_referees_per_match=0)
    report = _AutoplaceReport(
        placed_count=result.placed_count,
        placed=[
            _proposed_row(p, tournament.timezone, ImportanceContext())._asdict()
            for p in result.placed
        ],
        event_overlaps=list(result.event_overlaps),
    )
    autoplace = render_to_string("stage/autoplace_report.html", {"report": report, "caps": []})
    assert flag in autoplace and "this overlaps a calendar item: Lunch" in autoplace

    moved = scheduled_match(
        stage, start=at(tournament, 9), field=open_field(tournament, end=datetime.time(13))
    )
    url = reverse(
        "soccer:stage_ripple",
        kwargs={"slug": tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk},
    )
    assert any(
        c.kind == registry.TEAM_EVENT_OVERLAP
        for c in ripple.preview(stage, {moved.pk: moved.version}, 25).collisions
    )
    page = host_client.post(
        url,
        {
            "action": "preview",
            "minutes": 25,
            "matches": [moved.pk],
            f"version_{moved.pk}": moved.version,
        },
    ).content.decode()
    assert flag in page and "this overlaps a calendar item: Lunch" in page


def _json(client, name, query, **kwargs):
    return client.get(reverse(name, kwargs=kwargs) + query).json()


def _the_calendar_refresh_brings_the_notices_as_they_are_now(host_client, clash, tournament, stage):
    """The box above the Calendar is filled again after each write, so a resolved clash
    loses its notice and a new one gets it without a reload."""
    _first, second = clash
    (notice,) = clash_notices(tournament)
    slug = tournament.slug
    assert "notices_html" not in _json(host_client, "tournament:calendar_data", "", slug=slug)
    fresh = _json(host_client, "tournament:calendar_data", "?notices=1", slug=slug)
    assert fresh["notices_html"] == _notice_html(notice)

    second.scheduled_start = at(tournament, 10)
    second.save()
    again = _json(host_client, "tournament:calendar_data", "?notices=1", slug=slug)
    assert again["notices_html"] == ""
    # Without a clash the empty box still stands, for the next refresh to fill.
    assert "data-clash-host" in _page(host_client, "tournament:calendar", slug=slug)


def _the_fixtures_page_refresh_brings_its_stage_notices_to_schedulers_only(
    host_client, schedule_viewer_for, clash, tournament, stage
):
    (notice,) = clash_notices(tournament)
    kw = {"slug": tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk}
    checks = _json(host_client, "tournament:stage_continue_checks", "?notices=1", **kw)
    assert checks["notices_html"] == _notice_html(notice)
    assert "notices_html" not in _json(host_client, "tournament:stage_continue_checks", "", **kw)
    viewer = schedule_viewer_for(tournament)
    assert (
        _json(viewer, "tournament:stage_continue_checks", "?notices=1", **kw)["notices_html"] == ""
    )


def test_rest_clash_notice(stage, host_client, tournament, schedule_viewer_for, host):
    """One world, each case a variant rolled back afterwards: building the world per test costs more than
    most cases spend checking."""
    run_variants(
        [
            _no_notice_without_a_clash_and_no_menu_entry_for_rest_clashes,
            _ripple_and_auto_place_name_an_event_overlap_the_same_way,
            Group(
                "clash",
                [
                    _a_rest_clash_is_a_to_do_with_resolve_until_the_match_moves,
                    _the_notice_counts_matches_and_names_the_stage,
                    _the_same_notice_stands_above_the_calendar_fixtures_and_referee_planner,
                    _the_dashboard_to_do_is_the_same_component,
                    _a_team_in_two_places_at_once_is_a_red_line_of_the_same_notice,
                    _only_people_who_may_schedule_see_the_notice,
                    _dismissing_the_to_do_quiets_the_notice_until_a_new_clash,
                    _a_new_earlier_clash_on_a_dismissed_later_match_comes_back,
                    _a_dismissed_notice_stays_quiet_when_one_of_its_clashes_is_played,
                    _the_calendar_refresh_brings_the_notices_as_they_are_now,
                    _the_fixtures_page_refresh_brings_its_stage_notices_to_schedulers_only,
                ],
            ),
        ],
        stage=stage,
        host_client=host_client,
        host=host,
        tournament=tournament,
        schedule_viewer_for=schedule_viewer_for,
        lazy={"clash": clash},
    )
