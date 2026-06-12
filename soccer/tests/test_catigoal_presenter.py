from soccer.catigoal.client import RawFeed
from soccer.catigoal.dto import parse_feed
from soccer.catigoal.params import ExistingSnapshot, ImportParams
from soccer.catigoal.planner import build_plan
from soccer.catigoal.presenter import plan_to_context
from soccer.tests.catigoal_fixtures import load_payload


def _plan(slug):
    feed = parse_feed(
        RawFeed(
            slug=slug,
            base_url="https://catigoal.com",
            matches_payload=load_payload(slug, "matches"),
            leagues_payload=load_payload(slug, "leagues"),
        )
    )
    return build_plan(
        feed, ImportParams(region_slug="x", default_country="BR"), ExistingSnapshot.empty()
    )


def test_plan_to_context_summary_and_warnings():
    ctx = plan_to_context(_plan("RCJI25"))
    assert ctx["summary"]["leagues"]["create"] == 4
    assert ctx["summary"]["matches"]["create"] == 188
    assert ctx["tournament_name"] == "Salvador 2025"
    assert ctx["tournament_action"] == "create"
    assert ctx["warning_count"] > 0
    assert "country_unresolved" in ctx["warnings_by_kind"]
    assert isinstance(ctx["warnings_by_kind"]["country_unresolved"], list)


def test_plan_to_context_dates_and_tz():
    ctx = plan_to_context(_plan("RCJE26"))
    assert ctx["timezone"]  # non-empty
    assert ctx["start_date"] <= ctx["end_date"]
