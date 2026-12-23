"""Actual vs counted score (#433): the cap, the display and the two confirmations."""

import json

import pytest
from auditlog.models import LogEntry
from django.core.exceptions import ValidationError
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
from tests.facets import run_facets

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


def facet_at_cap_is_the_exact_margin_only():
    assert at_cap(13, 3, 10) and at_cap(3, 13, 10)
    assert not at_cap(14, 3, 10) and not at_cap(12, 3, 10)
    assert not at_cap(13, 3, None)


def facet_the_league_cap_defaults_to_the_rules_names_both_scores_and_warns_when_points_do_not_fit():
    stage = StageFactory()
    assert stage.league.goal_diff_cap == 10
    assert stage.league.scoring().goal_diff_cap == 10
    match = report_match(MatchFactory(stage=stage), 15, 3)
    assert result_text(match, 10, separator=":") == "15:3 (counts as 13:3)"
    assert result_text(match, None, separator=":") == "15:3"
    assert match.capped_goals == (13, 3)

    scheme = stage.league.scoring()
    (warning,) = result_warnings(scheme, 3, 1, 1, 1)
    assert warning["code"] == "points_mismatch"
    assert "3:1" in warning["message"] and "1:1" in warning["message"]
    assert result_warnings(scheme, 3, 1, 3, 0) == []
    assert result_warnings(scheme, 3, 1) == []
    # A score already at the cap says the entered score is kept (W-21).
    (warning,) = result_warnings(scheme, 13, 3)
    assert warning["code"] == "at_cap"
    assert "13:3" in warning["message"]
    assert "save it as it is" in warning["message"]
    assert "reduces" not in warning["message"]
    assert unconfirmed([warning], ["at_cap"]) == []
    assert unconfirmed([warning], []) == [warning]

    # A cap of zero is refused by the model.
    stage.league.goal_diff_cap = 0
    with pytest.raises(ValidationError):
        stage.league.full_clean(
            exclude=[f.name for f in stage.league._meta.fields if f.name != "goal_diff_cap"]
        )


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


def facet_standings_count_the_capped_score_recount_a_changed_cap_and_keep_byes_and_tiebreaks():
    stage = StageFactory()
    rows = _table(stage, [("A", "B", 15, 3)])
    assert (rows["A"].goals_for, rows["A"].goals_against, rows["A"].goal_diff) == (13, 3, 10)
    assert (rows["B"].goals_for, rows["B"].goals_against) == (3, 13)
    assert Match.objects.get(stage=stage).home_goals == 15  # results keep the actual score
    # A changed cap recounts existing games; a league without a cap counts the actual score.
    for cap, goal_diff in ((8, 8), (None, 12)):
        stage.league.goal_diff_cap = cap
        stage.league.save()
        assert {r.team.name: r for r in compute(stage)}["A"].goal_diff == goal_diff

    # Byes keep their fixed score.
    bye_stage = StageFactory()
    team = TeamFactory(league=bye_stage.league)
    StageEntryFactory(stage=bye_stage, team=team)
    Match.objects.create(stage=bye_stage, sequence=1, home_team=team, is_bye=True)
    bye_stage.league.goal_diff_cap = 3
    bye_stage.league.save()
    (row,) = compute(bye_stage)
    assert (row.goals_for, row.points) == (10, 3)

    # Goal difference, goals scored and head-to-head use the capped goals.
    tie_stage = StageFactory()
    teams = {n: TeamFactory(league=tie_stage.league, name=n) for n in "ABCD"}
    for team in teams.values():
        StageEntryFactory(stage=tie_stage, team=team)
    report_match(MatchFactory(stage=tie_stage, home_team=teams["A"], away_team=teams["B"]), 20, 0)
    report_match(MatchFactory(stage=tie_stage, home_team=teams["C"], away_team=teams["D"]), 10, 0)
    rows = {r.team.name: r for r in compute(tie_stage)}
    assert (rows["A"].goals_for, rows["A"].goal_diff) == (10, 10)
    assert (rows["C"].goals_for, rows["C"].goal_diff) == (10, 10)
    assert rows["A"].goals_for == rows["C"].goals_for


def _json_url(match):
    slug = match.stage.league.tournament.slug
    return reverse("soccer:match_result_json", kwargs={"slug": slug, "number": match.number})


def _post(client, match, **body):
    body = {"home_goals": 13, "away_goals": 3, "version": match.version, **body}
    return client.post(_json_url(match), data=json.dumps(body), content_type="application/json")


def facet_the_grid_asks_before_a_score_at_the_cap_and_before_points_that_do_not_fit(
    scorer_client, stage
):
    at_cap_match = MatchFactory(stage=stage)
    response = _post(scorer_client, at_cap_match)
    assert response.status_code == 409
    body = response.json()
    assert body["reason"] == "confirm"
    assert [w["code"] for w in body["warnings"]] == ["at_cap"]
    at_cap_match.refresh_from_db()
    assert at_cap_match.status == Match.Status.SCHEDULED
    # Saving the confirmed score logs the confirmation.
    assert _post(scorer_client, at_cap_match, confirm=["at_cap"]).status_code == 200
    at_cap_match.refresh_from_db()
    assert (at_cap_match.home_goals, at_cap_match.away_goals) == (13, 3)
    entry = LogEntry.objects.filter(object_pk=str(at_cap_match.pk)).order_by("-timestamp").first()
    assert entry.additional_data["confirmed_warnings"] == ["at_cap"]

    ordinary = MatchFactory(stage=stage)
    assert _post(scorer_client, ordinary, home_goals=15, away_goals=3).status_code == 200
    ordinary.refresh_from_db()
    assert (ordinary.home_goals, ordinary.away_goals) == (15, 3)

    mismatch = MatchFactory(stage=stage)
    response = _post(
        scorer_client, mismatch, home_goals=3, away_goals=1, home_points=1, away_points=1
    )
    assert response.status_code == 409
    assert response.json()["warnings"][0]["code"] == "points_mismatch"
    response = _post(
        scorer_client,
        mismatch,
        home_goals=3,
        away_goals=1,
        home_points=1,
        away_points=1,
        confirm=["points_mismatch"],
    )
    assert response.status_code == 200
    mismatch.refresh_from_db()
    assert (mismatch.home_points, mismatch.away_points) == (1, 1)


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


def facet_the_edit_form_asks_for_ticks_shows_what_a_result_counts_as_and_keeps_awarded_points(
    scorer_client, stage
):
    capped = MatchFactory(stage=stage)
    first = _edit_post(scorer_client, capped)
    assert first.status_code == 200
    assert b'name="confirm" value="at_cap"' in first.content
    capped.refresh_from_db()
    assert capped.status == Match.Status.SCHEDULED
    second = _edit_post(scorer_client, capped, confirm="at_cap")
    assert second.status_code == 302
    capped.refresh_from_db()
    assert (capped.home_goals, capped.away_goals) == (13, 3)
    # The edit page of a completed match shows what it counts as.
    capped = report_match(capped, 15, 3)
    page = scorer_client.get(_edit_url(capped))
    assert page.status_code == 200
    assert b"Counts as" in page.content

    # Points that do not fit the score need a tick; a hand-awarded result survives a later edit.
    awarded = MatchFactory(stage=stage)
    points = {"home_goals": "3", "away_goals": "1", "home_points": "1", "away_points": "1"}
    response = _edit_post(scorer_client, awarded, **points)
    assert b'value="points_mismatch"' in response.content
    _edit_post(scorer_client, awarded, confirm="points_mismatch", **points)
    awarded.refresh_from_db()
    assert (awarded.home_points, awarded.away_points) == (1, 1)

    page = scorer_client.get(_edit_url(awarded))
    assert b'name="home_points"' in page.content
    form = page.context["form"]
    assert (form["home_points"].value(), form["away_points"].value()) == (1, 1)
    assert (
        b"match-edit-points" in page.content
        and b"open>" in page.content.split(b"match-edit-points")[1][:40]
    )
    # The browser posts the seeded values back with the comment change.
    saved = _edit_post(
        scorer_client, awarded, comment="typo fixed", confirm="points_mismatch", **points
    )
    assert saved.status_code == 302
    awarded.refresh_from_db()
    assert (awarded.home_points, awarded.away_points) == (1, 1)


@pytest.mark.sweep
def test_the_goal_cap(scorer_client, stage):
    """The goal cap and its two confirmations: one world per facet, each rolled back (run_facets)."""
    run_facets(
        locals(),
        facet_at_cap_is_the_exact_margin_only,
        facet_the_league_cap_defaults_to_the_rules_names_both_scores_and_warns_when_points_do_not_fit,
        facet_standings_count_the_capped_score_recount_a_changed_cap_and_keep_byes_and_tiebreaks,
        facet_the_grid_asks_before_a_score_at_the_cap_and_before_points_that_do_not_fit,
        facet_the_edit_form_asks_for_ticks_shows_what_a_result_counts_as_and_keeps_awarded_points,
    )
