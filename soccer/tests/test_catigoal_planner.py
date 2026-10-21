"""Pure CatiGoal planning over the fixture feeds, and the preview presenter."""

import dataclasses
import datetime

import pytest

from soccer.catigoal.params import ExistingSnapshot, ImportParams
from soccer.catigoal.plan import Action
from soccer.catigoal.planner import build_plan, plan_matches, plan_stages
from soccer.catigoal.presenter import _utc_offset_label, plan_to_context
from soccer.catigoal.stages import SINGLE_ELIM
from soccer.tests.catigoal_fixtures import feed


def _plan(slug, **params):
    return build_plan(feed(slug), ImportParams(region_slug="x", **params), ExistingSnapshot())


def _kinds(plan):
    return {w.kind for w in plan.warnings}


class TestMatches:
    def test_tied_knockout_stays_a_fixture(self):
        fixture = feed("RCJE26")
        stages = plan_stages(fixture)
        knockout = next(s for s in stages if s.stage_type == SINGLE_ELIM).source_stages[0]
        target = next(
            m
            for m in fixture.matches
            if m.league_stage == knockout and m.team2_id and m.goals1 is not None
        )
        tied = [
            dataclasses.replace(m, goals1=2, goals2=2) if m is target else m
            for m in fixture.matches
        ]
        matches, warnings = plan_matches(
            dataclasses.replace(fixture, matches=tied),
            stages,
            ImportParams(region_slug="x", import_scores=True),
        )
        assert next(m for m in matches if m.sequence == target.number).status == "scheduled"
        assert any(kind == "score_not_imported" for kind, _ in warnings)


class TestBuildPlan:
    def test_full_graph(self):
        plan = _plan("RCJE26")
        summary = plan.summary()
        assert plan.tournament.action == Action.CREATE
        created = {k: summary[k]["create"] for k in ("leagues", "stages", "teams", "matches")}
        assert created == {"leagues": 4, "stages": 12, "teams": 37, "matches": 140}
        assert plan.stage_entries
        assert isinstance(plan.tournament_start_date, datetime.date)
        assert plan.tournament_start_date <= plan.tournament_end_date
        assert "already_scored" in _kinds(plan)
        assert all(m.status == "scheduled" or m.is_bye for m in plan.matches)

    def test_only_competitive_leagues_and_their_teams(self):
        plan = _plan("RCJI25", default_country="BR")
        abbrevs = {lg.abbrev for lg in plan.leagues}
        assert len(abbrevs) == 4 and plan.summary()["teams"]["create"] == 54
        assert not abbrevs & {"OSSL", "LWSSL", "IntO", "IntLW"}
        assert all(t.league_abbrev in abbrevs for t in plan.teams)
        assert sorted(lg.order for lg in plan.leagues) == [1, 2, 3, 4]
        assert {"country_unresolved", "placeholder_dropped"} <= _kinds(plan)

    @pytest.mark.parametrize(
        "slug, timezone, warning",
        [
            ("RCJE26", "Europe/Rome", "timezone_mismatch"),  # feed publishes Etc/GMT-1
            ("RCJE26", "Etc/GMT-1", None),
            ("RCJE26", None, None),
            ("RCJE2025", None, "timezone_missing"),  # feed publishes none
            ("RCJE2025", "Europe/Rome", None),
        ],
    )
    def test_timezone_warnings(self, slug, timezone, warning):
        kinds = _kinds(_plan(slug, timezone=timezone, default_country="IT"))
        assert kinds & {"timezone_mismatch", "timezone_missing"} == (
            {warning} if warning else set()
        )


class TestPresenter:
    def test_context_summary_and_grouped_warnings(self):
        ctx = plan_to_context(_plan("RCJI25", default_country="BR"))
        assert ctx["summary"]["leagues"]["create"] == 4
        assert ctx["summary"]["matches"]["create"] == 188
        assert ("Matches", ctx["summary"]["matches"]) in ctx["summary_rows"]
        assert (ctx["tournament_name"], ctx["tournament_action"]) == ("Salvador 2025", "create")
        assert ctx["warning_count"] > 0
        assert "country_unresolved" in {g["kind"] for g in ctx["needs_resolution"]}
        dropped = next(g for g in ctx["cannot_import"] if g["kind"] == "placeholder_dropped")
        assert dropped["label"] and any("154" in m for m in dropped["messages"])

    def test_timezone_shows_resolved_utc_offset(self):
        rcji25 = plan_to_context(_plan("RCJI25", default_country="BR"))
        assert (rcji25["timezone"], rcji25["timezone_offset"]) == ("Etc/GMT+3", "UTC-3")
        rcje26 = plan_to_context(_plan("RCJE26"))
        assert rcje26["timezone_offset"] == "UTC+1"
        assert rcje26["start_date"] <= rcje26["end_date"]
        assert _utc_offset_label("Asia/Kolkata", datetime.date(2025, 1, 1)) == "UTC+5:30"
        assert _utc_offset_label("Not/AZone", None) == ""
