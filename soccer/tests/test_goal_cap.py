"""Actual vs counted score (#433): the cap, the display and the two confirmations."""

import json

import pytest
from auditlog.models import LogEntry
from django.urls import reverse

from core.tests.factories import StageEntryFactory, StageFactory, TeamFactory
from soccer.models import Match
from soccer.results.scoring import (
    at_cap,
    counted_goals,
    result_text,
    result_warnings,
    unconfirmed,
)
from soccer.results.standings import compute
from soccer.tests.factories import MatchFactory, report_match

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    ("home", "away", "cap", "counted"),
    [
        (15, 3, 10, (13, 3)),
        (3, 15, 10, (3, 13)),
        (13, 3, 10, (13, 3)),
        (12, 3, 10, (12, 3)),
        (20, 0, 10, (10, 0)),
        (15, 3, None, (15, 3)),
        (4, 4, 10, (4, 4)),
    ],
)
def test_counted_goals(home, away, cap, counted):
    assert counted_goals(home, away, cap) == counted


def test_at_cap_is_the_exact_margin_only():
    assert at_cap(13, 3, 10) and at_cap(3, 13, 10)
    assert not at_cap(14, 3, 10) and not at_cap(12, 3, 10)
    assert not at_cap(13, 3, None)


def test_league_defaults_to_the_rules_cap():
    stage = StageFactory()
    assert stage.league.goal_diff_cap == 10
    assert stage.league.scoring().goal_diff_cap == 10


def test_result_text_names_both_scores():
    match = MatchFactory(stage=StageFactory())
    match = report_match(match, 15, 3)
    assert result_text(match, 10, separator=":") == "15:3 (counts as 13:3)"
    assert result_text(match, None, separator=":") == "15:3"
    assert match.capped_goals == (13, 3)


def _table(stage, results, **league_fields):
    for field, value in league_fields.items():
        setattr(stage.league, field, value)
    stage.league.save()
    teams = {}
    for name in ("A", "B"):
        teams[name] = TeamFactory(league=stage.league, name=name)
        StageEntryFactory(stage=stage, team=teams[name])
    for home, away, hg, ag in results:
        report_match(
            MatchFactory(stage=stage, home_team=teams[home], away_team=teams[away]), hg, ag
        )
    return {r.team.name: r for r in compute(stage)}


def test_standings_count_the_capped_score_and_results_keep_the_actual_one():
    stage = StageFactory()
    rows = _table(stage, [("A", "B", 15, 3)])
    assert (rows["A"].goals_for, rows["A"].goals_against, rows["A"].goal_diff) == (13, 3, 10)
    assert (rows["B"].goals_for, rows["B"].goals_against) == (3, 13)
    assert Match.objects.get(stage=stage).home_goals == 15


def test_a_league_without_a_cap_counts_the_actual_score():
    rows = _table(StageFactory(), [("A", "B", 15, 3)], goal_diff_cap=None)
    assert rows["A"].goal_diff == 12


def test_a_changed_cap_recounts_existing_games():
    stage = StageFactory()
    assert _table(stage, [("A", "B", 15, 3)], goal_diff_cap=8)["A"].goal_diff == 8


def test_byes_keep_their_fixed_score():
    stage = StageFactory()
    team = TeamFactory(league=stage.league)
    StageEntryFactory(stage=stage, team=team)
    Match.objects.create(stage=stage, sequence=1, home_team=team, is_bye=True)
    stage.league.goal_diff_cap = 3
    stage.league.save()
    (row,) = compute(stage)
    assert (row.goals_for, row.points) == (10, 3)


def test_warnings_for_points_that_do_not_fit_the_score():
    scheme = StageFactory().league.scoring()
    (warning,) = result_warnings(scheme, 3, 1, 1, 1)
    assert warning["code"] == "points_mismatch"
    assert "3:1" in warning["message"] and "1:1" in warning["message"]
    assert result_warnings(scheme, 3, 1, 3, 0) == []
    assert result_warnings(scheme, 3, 1) == []


def test_warning_for_a_score_already_at_the_cap():
    scheme = StageFactory().league.scoring()
    (warning,) = result_warnings(scheme, 13, 3)
    assert warning["code"] == "at_cap"
    assert "13:3" in warning["message"]
    # W-21: says the entered score is kept; does not read as if scores were cut.
    assert "save it as it is" in warning["message"]
    assert "reduces" not in warning["message"]
    assert unconfirmed([warning], ["at_cap"]) == []
    assert unconfirmed([warning], []) == [warning]


def _json_url(match):
    slug = match.stage.league.tournament.slug
    return reverse("soccer:match_result_json", kwargs={"slug": slug, "number": match.number})


def _post(client, match, **body):
    body = {"home_goals": 13, "away_goals": 3, "version": match.version, **body}
    return client.post(_json_url(match), data=json.dumps(body), content_type="application/json")


@pytest.fixture
def match(stage):
    return MatchFactory(stage=stage)


def test_grid_asks_before_saving_a_score_at_the_cap(scorer_client, match):
    response = _post(scorer_client, match)
    assert response.status_code == 409
    body = response.json()
    assert body["reason"] == "confirm"
    assert [w["code"] for w in body["warnings"]] == ["at_cap"]
    match.refresh_from_db()
    assert match.status == Match.Status.SCHEDULED


def test_grid_saves_the_confirmed_score_and_logs_the_confirmation(scorer_client, match):
    assert _post(scorer_client, match, confirm=["at_cap"]).status_code == 200
    match.refresh_from_db()
    assert (match.home_goals, match.away_goals) == (13, 3)
    entry = LogEntry.objects.filter(object_pk=str(match.pk)).order_by("-timestamp").first()
    assert entry.additional_data["confirmed_warnings"] == ["at_cap"]


def test_grid_does_not_ask_for_an_ordinary_score(scorer_client, match):
    assert _post(scorer_client, match, home_goals=15, away_goals=3).status_code == 200
    match.refresh_from_db()
    assert (match.home_goals, match.away_goals) == (15, 3)


def test_grid_points_that_do_not_fit_need_a_confirmation(scorer_client, match):
    response = _post(scorer_client, match, home_goals=3, away_goals=1, home_points=1, away_points=1)
    assert response.status_code == 409
    assert response.json()["warnings"][0]["code"] == "points_mismatch"
    response = _post(
        scorer_client,
        match,
        home_goals=3,
        away_goals=1,
        home_points=1,
        away_points=1,
        confirm=["points_mismatch"],
    )
    assert response.status_code == 200
    match.refresh_from_db()
    assert (match.home_points, match.away_points) == (1, 1)


def _edit_url(match):
    slug = match.stage.league.tournament.slug
    return reverse("soccer:match_edit", kwargs={"slug": slug, "number": match.number})


def _edit_post(client, match, **overrides):
    data = {
        "version": match.version,
        "status": "completed",
        "home_goals": "13",
        "away_goals": "3",
        "comment": "",
        **overrides,
    }
    return client.post(_edit_url(match), data)


def test_edit_form_shows_the_confirmation_and_saves_after_the_tick(scorer_client, match):
    first = _edit_post(scorer_client, match)
    assert first.status_code == 200
    assert b'name="confirm" value="at_cap"' in first.content
    match.refresh_from_db()
    assert match.status == Match.Status.SCHEDULED

    second = _edit_post(scorer_client, match, confirm="at_cap")
    assert second.status_code == 302
    match.refresh_from_db()
    assert (match.home_goals, match.away_goals) == (13, 3)


def test_edit_form_points_mismatch_needs_a_tick(scorer_client, match):
    response = _edit_post(
        scorer_client, match, home_goals="3", away_goals="1", home_points="1", away_points="1"
    )
    assert b'value="points_mismatch"' in response.content
    saved = _edit_post(
        scorer_client,
        match,
        home_goals="3",
        away_goals="1",
        home_points="1",
        away_points="1",
        confirm="points_mismatch",
    )
    assert saved.status_code == 302


def test_edit_page_of_a_completed_match_shows_what_it_counts_as(scorer_client, match):
    report_match(match, 15, 3)
    page = scorer_client.get(_edit_url(match))
    assert page.status_code == 200
    assert b"Counts as" in page.content


def test_a_hand_awarded_result_survives_a_later_edit(scorer_client, match):
    _edit_post(
        scorer_client,
        match,
        home_goals="3",
        away_goals="1",
        home_points="1",
        away_points="1",
        confirm="points_mismatch",
    )
    match.refresh_from_db()
    assert (match.home_points, match.away_points) == (1, 1)

    page = scorer_client.get(_edit_url(match))
    assert b'name="home_points"' in page.content
    form = page.context["form"]
    assert (form["home_points"].value(), form["away_points"].value()) == (1, 1)
    assert (
        b"match-edit-points" in page.content
        and b"open>" in page.content.split(b"match-edit-points")[1][:40]
    )

    # The browser posts the seeded values back with the comment change.
    _edit_post(
        scorer_client,
        match,
        home_goals="3",
        away_goals="1",
        home_points="1",
        away_points="1",
        comment="typo fixed",
        confirm="points_mismatch",
    )
    match.refresh_from_db()
    assert (match.home_points, match.away_points) == (1, 1)


def test_a_cap_of_zero_is_refused_by_the_model():
    from django.core.exceptions import ValidationError

    stage = StageFactory()
    stage.league.goal_diff_cap = 0
    with pytest.raises(ValidationError):
        stage.league.full_clean(
            exclude=[f.name for f in stage.league._meta.fields if f.name != "goal_diff_cap"]
        )


def test_goal_tiebreaks_see_the_counted_goals_not_the_actual_ones():
    """Decided: goal difference, goals scored and head-to-head use the capped goals."""
    stage = StageFactory()
    teams = {n: TeamFactory(league=stage.league, name=n) for n in "ABCD"}
    for team in teams.values():
        StageEntryFactory(stage=stage, team=team)
    report_match(MatchFactory(stage=stage, home_team=teams["A"], away_team=teams["B"]), 20, 0)
    report_match(MatchFactory(stage=stage, home_team=teams["C"], away_team=teams["D"]), 10, 0)
    rows = {r.team.name: r for r in compute(stage)}
    assert (rows["A"].goals_for, rows["A"].goal_diff) == (10, 10)
    assert (rows["C"].goals_for, rows["C"].goal_diff) == (10, 10)
    assert rows["A"].goals_for == rows["C"].goals_for
