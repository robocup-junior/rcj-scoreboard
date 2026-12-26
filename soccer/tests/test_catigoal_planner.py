"""Pure CatiGoal planning over the fixture feeds, and the preview presenter."""

import dataclasses
import datetime

import pytest

from soccer.catigoal.params import ExistingSnapshot, ImportParams
from soccer.catigoal.planner import build_plan, plan_matches, plan_stages
from soccer.catigoal.presenter import _utc_offset_label, plan_to_context
from soccer.catigoal.stages import SINGLE_ELIM
from soccer.tests.catigoal_fixtures import feed as trimmed_feed


def feed(slug, **edits):
    """The whole feed: planning is pure and fast, and these tests count what the full feeds hold."""
    return trimmed_feed(slug, full=True, **edits)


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
    @pytest.mark.parametrize(
        "slug, timezone, warning",
        [
            ("RCJE26", "Europe/Rome", "timezone_mismatch"),  # feed publishes Etc/GMT-1
            ("RCJE26", "Etc/GMT-1", None),
            ("RCJE26", None, None),
            ("RCJE2025", "Europe/Rome", None),
        ],
    )
    def test_timezone_warnings(self, slug, timezone, warning):
        kinds = _kinds(_plan(slug, timezone=timezone, default_country="IT"))
        assert kinds & {"timezone_mismatch", "timezone_missing"} == (
            {warning} if warning else set()
        )


class TestPresenter:
    def test_timezone_shows_resolved_utc_offset(self):
        rcji25 = plan_to_context(_plan("RCJI25", default_country="BR"))
        assert (rcji25["timezone"], rcji25["timezone_offset"]) == ("Etc/GMT+3", "UTC-3")
        rcje26 = plan_to_context(_plan("RCJE26"))
        assert rcje26["timezone_offset"] == "UTC+1"
        assert rcje26["start_date"] <= rcje26["end_date"]
        assert _utc_offset_label("Asia/Kolkata", datetime.date(2025, 1, 1)) == "UTC+5:30"
        assert _utc_offset_label("Not/AZone", None) == ""
