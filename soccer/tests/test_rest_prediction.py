"""REQ-SSC-027: rest problems predicted for matches without a time show as a to-do."""

import pytest
from django.urls import reverse

from core.scopes import StaffSnapshot
from core.setup.todo import TodoContext, league_todo
from core.tests.factories import StageFactory, TeamFactory
from soccer.schedule import autoplace as scheduling
from soccer.schedule.report import UnplacedReason
from soccer.tests.calendar_moves_helpers import run_variants
from soccer.tests.scheduling_helpers import at, open_field, pending_match, scheduled_match, slot_25

pytestmark = pytest.mark.django_db


def _bracket(tournament, league, *, final_at):
    """Two quarter-finals 09:00-09:25 and the final at ``final_at``; the semi-final between
    them has no time yet. Rest is 25 minutes, a match 25 minutes."""
    slot_25(tournament)
    template = tournament.schedule_template
    template.rest_threshold_minutes = 25
    template.referees_per_match = 0
    template.save()
    fields = [open_field(tournament) for _ in range(2)]
    stage = StageFactory(league=league, stage_type="single_elim")
    quarters = [scheduled_match(stage, sequence=n, field=fields[n - 1]) for n in (1, 2)]
    semi = pending_match(
        stage,
        sequence=3,
        home_team=None,
        away_team=None,
        home_placeholder=f"Winner of {quarters[0].code}",
        away_placeholder=f"Winner of {quarters[1].code}",
    )
    final = scheduled_match(
        stage,
        sequence=4,
        start=final_at,
        field=fields[0],
        home_team=None,
        home_placeholder=f"Winner of {semi.code}",
        away_team=TeamFactory(league=league),
    )
    return stage, semi, final


def _items(stage):
    ctx = TodoContext.load(
        stage.league.tournament, staff=StaffSnapshot(everything=True), leagues=[stage.league]
    )
    return [i for i in league_todo(stage.league, ctx=ctx) if i.step == "rest_prediction"]


def _predicts_what_auto_place_would_leave_for_rest(tournament, league, final_minute, predicted):
    # The semi fits between 09:25 and 10:00 only without rest; with the final at 10:50 there
    # is room for 25 minutes on both sides.
    final_at = at(tournament, 10, final_minute)
    stage, semi, _final = _bracket(tournament, league, final_at=final_at)

    items = _items(stage)

    report = scheduling.predict_autoplace(stage)
    if predicted:
        (item,) = items
        assert (
            item.title == f"{semi.code} only fits if a team is dangerously close to its other match"
        )
        assert "25 minutes of rest" in item.hint
        assert [u.reason for u in report.unplaced] == [UnplacedReason.TEAM_REST]
    else:
        assert items == []
        assert report.unplaced == []


def _the_to_do_links_to_the_rest_clashes_and_goes_once_the_match_has_a_time(tournament, league):
    stage, semi, _final = _bracket(tournament, league, final_at=at(tournament, 10))

    (item,) = _items(stage)

    assert item.url == reverse(
        "soccer:stage_rest_clashes",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )
    # Low priority: optional and undated, never the next step; a host may dismiss it.
    assert not item.required and item.due is None and not item.done
    semi.scheduled_start = at(tournament, 9, 30)
    semi.save(update_fields=["scheduled_start"])
    assert _items(stage) == []


def _without_auto_place_the_to_do_links_to_the_match_on_the_calendar(tournament, league):
    stage, semi, _final = _bracket(tournament, league, final_at=at(tournament, 10))
    template = tournament.schedule_template
    template.autoplace_enabled = False
    template.save()

    (item,) = _items(stage)

    calendar = reverse("tournament:calendar", kwargs={"slug": tournament.slug})
    assert item.url == f"{calendar}?select=match:{semi.pk}"


def _league_page_and_dashboard_show_it_without_running_auto_place(
    host_client, tournament, league, monkeypatch
):
    _stage, semi, _final = _bracket(tournament, league, final_at=at(tournament, 10))

    def no_auto_place(*args, **kwargs):
        raise AssertionError("auto-place ran on a page load")

    monkeypatch.setattr(scheduling, "_run", no_auto_place)
    title = f"{semi.code} only fits if a team is dangerously close to its other match"
    for url in (
        reverse(
            "tournament:league_detail", kwargs={"slug": tournament.slug, "abbrev": league.abbrev}
        ),
        reverse("tournament:dashboard", kwargs={"slug": tournament.slug}),
    ):
        response = host_client.get(url)
        assert response.status_code == 200
        assert title in response.content.decode()


def _no_rest_rule_or_a_round_robin_predicts_nothing(tournament, league):
    stage, _semi, _final = _bracket(tournament, league, final_at=at(tournament, 10))
    template = tournament.schedule_template
    template.rest_threshold_minutes = 0
    template.save()
    assert _items(stage) == []

    template.rest_threshold_minutes = 25
    template.save()
    # Round-robin matches do not wait for each other: auto-place may put this one anywhere.
    group = StageFactory(league=league, stage_type="round_robin")
    team = TeamFactory(league=league)
    scheduled_match(group, sequence=1, home_team=team)
    pending_match(group, sequence=2, home_team=team)
    scheduled_match(group, sequence=3, home_team=team, start=at(tournament, 9, 50))
    assert [item.stage for item in _items(stage)] == [stage]


def test_rest_prediction(tournament, league, host_client, monkeypatch, host):
    """One world, each case a variant rolled back afterwards: building the world per test costs more than
    most cases spend checking."""
    run_variants(
        [
            (
                _predicts_what_auto_place_would_leave_for_rest,
                {"final_minute": 0, "predicted": True},
            ),
            (
                _predicts_what_auto_place_would_leave_for_rest,
                {"final_minute": 50, "predicted": False},
            ),
            _the_to_do_links_to_the_rest_clashes_and_goes_once_the_match_has_a_time,
            _without_auto_place_the_to_do_links_to_the_match_on_the_calendar,
            _league_page_and_dashboard_show_it_without_running_auto_place,
            _no_rest_rule_or_a_round_robin_predicts_nothing,
        ],
        tournament=tournament,
        league=league,
        host_client=host_client,
        host=host,
        monkeypatch=monkeypatch,
    )
