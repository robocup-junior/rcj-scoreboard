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


def test_plan_to_context_groups_warnings_and_lists_dropped_fixtures():
    # Issues #104/#107: warnings split into "needs attention" vs "cannot import",
    # and the dropped-placeholder group carries the actual fixture numbers.
    ctx = plan_to_context(_plan("RCJI25"))

    res_kinds = {g["kind"] for g in ctx["needs_resolution"]}
    cannot_kinds = {g["kind"] for g in ctx["cannot_import"]}
    assert "country_unresolved" in res_kinds  # operator action
    assert "placeholder_dropped" in cannot_kinds  # technically un-importable

    dropped = next(g for g in ctx["cannot_import"] if g["kind"] == "placeholder_dropped")
    # The exact dropped fixture numbers are surfaced, not just a count (#107).
    assert dropped["messages"], "expected per-fixture messages"
    assert any("154" in m for m in dropped["messages"])
    assert dropped["label"]  # human-readable heading present
