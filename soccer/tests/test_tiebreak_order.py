"""Configurable tiebreak order (#432): the league's list, shared places, the cut's reason."""

from urllib.parse import urlencode

import pytest
from django.core.exceptions import ValidationError
from django.http import QueryDict

from core.forms.league import LeagueForm, TiebreakOrderField
from core.models import StageEntry, validate_tiebreak_order
from core.tests.factories import StageEntryFactory, StageFactory, TeamFactory
from soccer.models import Match
from soccer.results import stage_ranking as ranking
from soccer.results.standings import compute
from soccer.stages.run_state import cut_at
from soccer.tests.factories import MatchFactory, report_match
from tests.facets import run_facets

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


def _stage(order=None, names="ABCD"):
    stage = StageFactory()
    if order is not None:
        stage.league.tiebreak_order = order
        stage.league.save()
    teams = {}
    for i, name in enumerate(names, start=1):
        teams[name] = TeamFactory(league=stage.league, name=name, start_number=i)
        StageEntryFactory(stage=stage, team=teams[name])
    return stage, teams


def _play(stage, teams, *results):
    for home, away, hg, ag in results:
        report_match(
            MatchFactory(stage=stage, home_team=teams[home], away_team=teams[away]), hg, ag
        )


def _never_met(order):
    """A and B are level on points and goal difference and never met; A scored more."""
    stage, teams = _stage(order)
    _play(stage, teams, ("A", "C", 4, 1), ("B", "D", 3, 0))
    return stage, {r.team.name: r for r in compute(stage)}


def facet_default_order_shares_the_place_when_nothing_separates_them():
    stage, rows = _never_met(None)
    assert [rows[n].place for n in "AB"] == [1, 1]
    assert rows["A"].shared and rows["B"].shared
    assert rows["A"].rank == 1 and rows["B"].rank == 2  # forced order only lists them
    assert rows["A"].separated_by == "seed"
    assert [(r.place, r.shared) for r in ranking.stage_ranking(stage)[:2]] == [(1, True)] * 2


def facet_goals_scored_in_the_order_separates_them():
    _stage, rows = _never_met(["goal_difference", "goals_scored", "head_to_head"])
    assert (rows["A"].place, rows["B"].place) == (1, 2)
    assert not rows["A"].shared
    assert rows["A"].separated_by == "goals_scored"


def facet_goals_scored_before_goal_difference():
    stage, teams = _stage(["goals_scored", "goal_difference"], names="ABCD")
    _play(stage, teams, ("A", "C", 5, 4), ("B", "D", 3, 0))
    rows = {r.team.name: r for r in compute(stage)}
    # B has the better goal difference, A the more goals: the list decides.
    assert rows["A"].rank < rows["B"].rank


def _h2h_case(order):
    stage, teams = _stage(order, names="ABCD")
    # A, B and D finish on 3 points: B beat A, D beat B, A beat C by a lot.
    _play(stage, teams, ("B", "A", 1, 0), ("A", "C", 5, 0), ("D", "B", 3, 0))
    return {r.team.name: r for r in compute(stage)}


def facet_order_decides_between_goal_difference_and_head_to_head():
    gd_first = _h2h_case(["goal_difference", "head_to_head"])
    assert [gd_first[n].place for n in "ADBC"] == [1, 2, 3, 4]
    h2h_first = _h2h_case(["head_to_head", "goal_difference"])
    # Among A, B and D alone A took no points (it lost to B), so it drops below both.
    assert [h2h_first[n].place for n in "DBAC"] == [1, 2, 3, 4]


def facet_points_only_leaves_everyone_level_on_points_sharing_a_place():
    _s, rows = _never_met([])
    assert rows["A"].place == rows["B"].place


def facet_a_changed_order_recounts_the_same_games():
    stage, _rows = _never_met(None)
    stage.league.tiebreak_order = ["goal_difference", "goals_scored"]
    stage.league.save()
    rows = {r.team.name: r for r in compute(stage)}
    assert (rows["A"].place, rows["B"].place) == (1, 2)


def facet_cut_names_the_criterion_that_decided_it():
    stage, _rows = _never_met(["goal_difference", "goals_scored", "head_to_head"])
    info = cut_at(compute(stage), 1)
    assert info.decided_by == "goals scored"
    assert not info.tie_at_cut
    default_stage, _ = _never_met(None)
    tied = cut_at(compute(default_stage), 1)
    assert tied.tie_at_cut
    assert "start number" in tied.decided_by


def facet_cut_after_offset_names_the_criterion_at_its_own_boundary():
    # A and B are level on points and goal difference; A scored more. The cut for places
    # 2 only (offset 1) falls between B and the teams below, which points alone separate.
    stage, _rows = _never_met(["goal_difference", "goals_scored", "head_to_head"])
    info = cut_at(compute(stage), 1, offset=1)
    assert info.qualifying_team_ids == (compute(stage)[1].team.id,)
    assert info.decided_by == ""
    assert not info.tie_at_cut


def facet_cut_decided_by_points_needs_no_note():
    stage, teams = _stage(names="AB")
    _play(stage, teams, ("A", "B", 2, 0))
    assert cut_at(compute(stage), 1).decided_by == ""


def facet_bye_value_is_a_league_setting():
    stage, teams = _stage(names="A")
    stage.league.bye_home_goals = 0
    stage.league.save()
    Match.objects.create(stage=stage, sequence=1, home_team=teams["A"], is_bye=True)
    (row,) = compute(stage)
    assert (row.goals_for, row.points) == (0, 3)
    assert StageEntry.objects.filter(stage=stage).count() == 1


def facet_validation_and_form_field():
    validate_tiebreak_order(["goals_scored", "head_to_head"])
    for bad in (["luck"], ["goals_scored", "goals_scored"], "goals_scored"):
        with pytest.raises(ValidationError):
            validate_tiebreak_order(bad)
    field = TiebreakOrderField(required=False)
    assert field.clean("goals scored, Head-to-head") == ["goals_scored", "head_to_head"]
    assert field.clean("") == []  # points only
    with pytest.raises(ValidationError):
        field.clean("coin_toss")


def facet_goals_scored_tiebreak_uses_the_counted_goals():
    """Decided (#432/#433): "goals scored" reads the goals as counted (capped), not actual."""
    from core.models import League

    if "goal_diff_cap" not in {f.name for f in League._meta.fields}:
        pytest.skip("needs the goal difference cap (#433)")
    stage, teams = _stage(["goal_difference", "goals_scored"])
    stage.league.goal_diff_cap = 10
    stage.league.save()
    # A won 13:2 (counts 12:2), B won 12:2: level on counted goal difference AND goals
    # scored, although A scored more in fact.
    _play(stage, teams, ("A", "C", 13, 2), ("B", "D", 12, 2))
    rows = {r.team.name: r for r in compute(stage)}
    assert rows["A"].goals_for == rows["B"].goals_for == 12
    assert rows["A"].place == rows["B"].place


def _form_data(**extra):
    return QueryDict(urlencode(extra, doseq=True))


def facet_widget_reads_the_no_js_fallback_in_numbered_order():
    widget = TiebreakOrderField().widget
    data = _form_data(
        tiebreak_order=["goal_difference", "head_to_head", "goals_scored"],
        tiebreak_order__sent="1",
        tiebreak_order__pos_goal_difference="3",
        tiebreak_order__pos_head_to_head="1",
        tiebreak_order__pos_goals_scored="2",
    )
    assert widget.value_from_datadict(data, {}, "tiebreak_order") == [
        "head_to_head",
        "goals_scored",
        "goal_difference",
    ]


def facet_widget_js_list_wins_and_may_be_empty():
    widget = TiebreakOrderField().widget
    data = _form_data(tiebreak_order__sent="1", tiebreak_order__list="goals_scored,head_to_head")
    assert widget.value_from_datadict(data, {}, "tiebreak_order") == [
        "goals_scored",
        "head_to_head",
    ]
    data = _form_data(tiebreak_order__sent="1", tiebreak_order__list="")
    assert widget.value_from_datadict(data, {}, "tiebreak_order") == []
    # Nothing selected in the fallback posts only the marker: points only.
    assert (
        widget.value_from_datadict(_form_data(tiebreak_order__sent="1"), {}, "tiebreak_order") == []
    )
    assert not widget.value_omitted_from_data(
        _form_data(tiebreak_order__sent="1"), {}, "tiebreak_order"
    )
    assert widget.value_omitted_from_data(_form_data(), {}, "tiebreak_order")


def _league_form_data(league):
    return {
        "name": league.name,
        "abbrev": league.abbrev,
        "league_type": "soccer",
        "points_win": 3,
        "points_draw": 1,
        "points_loss": 0,
        "bye_home_goals": 10,
    }


def facet_a_post_without_the_field_keeps_the_stored_order():
    stage, _ = _stage(["goals_scored"])
    league = stage.league
    form = LeagueForm(_league_form_data(league), instance=league)
    assert form.is_valid(), form.errors
    form.save()
    league.refresh_from_db()
    assert league.tiebreak_order == ["goals_scored"]


def facet_league_form_saves_points_only_and_a_new_order():
    league = StageFactory().league
    data = _league_form_data(league)
    form = LeagueForm(
        {**data, "tiebreak_order__sent": "1", "tiebreak_order__list": ""}, instance=league
    )
    assert form.is_valid(), form.errors
    form.save()
    league.refresh_from_db()
    assert league.tiebreak_order == []
    form = LeagueForm(
        {
            **data,
            "tiebreak_order__sent": "1",
            "tiebreak_order__list": "goals_scored,goal_difference",
        },
        instance=league,
    )
    assert form.is_valid(), form.errors
    form.save()
    league.refresh_from_db()
    assert league.tiebreak_order == ["goals_scored", "goal_difference"]


def test_the_tiebreak_order():
    """Tiebreak order: one world per facet, each rolled back (run_facets), so the per-test cost is paid once."""
    run_facets(
        locals(),
        facet_default_order_shares_the_place_when_nothing_separates_them,
        facet_goals_scored_in_the_order_separates_them,
        facet_goals_scored_before_goal_difference,
        facet_order_decides_between_goal_difference_and_head_to_head,
        facet_points_only_leaves_everyone_level_on_points_sharing_a_place,
        facet_a_changed_order_recounts_the_same_games,
        facet_cut_names_the_criterion_that_decided_it,
        facet_cut_after_offset_names_the_criterion_at_its_own_boundary,
        facet_cut_decided_by_points_needs_no_note,
        facet_bye_value_is_a_league_setting,
        facet_validation_and_form_field,
        facet_goals_scored_tiebreak_uses_the_counted_goals,
        facet_widget_reads_the_no_js_fallback_in_numbered_order,
        facet_widget_js_list_wins_and_may_be_empty,
        facet_a_post_without_the_field_keeps_the_stored_order,
        facet_league_form_saves_points_only_and_a_new_order,
    )
