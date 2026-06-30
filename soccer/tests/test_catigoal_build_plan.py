import datetime

from soccer.catigoal.client import RawFeed
from soccer.catigoal.dto import parse_feed
from soccer.catigoal.params import ExistingSnapshot, ImportParams
from soccer.catigoal.plan import Action
from soccer.catigoal.planner import build_plan
from soccer.tests.catigoal_fixtures import load_payload


def _feed(slug):
    return parse_feed(
        RawFeed(
            slug=slug,
            base_url="https://catigoal.com",
            matches_payload=load_payload(slug, "matches"),
            leagues_payload=load_payload(slug, "leagues"),
        )
    )


def test_build_plan_full_graph_rcje26():
    feed = _feed("RCJE26")
    plan = build_plan(feed, ImportParams(region_slug="x"), ExistingSnapshot.empty())
    s = plan.summary()
    assert plan.tournament.action == Action.CREATE
    assert s["leagues"]["create"] == 4
    assert s["stages"]["create"] == 12
    assert s["teams"]["create"] == 37
    assert s["matches"]["create"] == 140
    assert len(plan.stage_entries) > 0


def test_build_plan_defaults_dates_from_match_starts():
    feed = _feed("RCJE26")
    plan = build_plan(feed, ImportParams(region_slug="x"), ExistingSnapshot.empty())
    assert isinstance(plan.tournament_start_date, datetime.date)
    assert plan.tournament_start_date <= plan.tournament_end_date


def test_build_plan_emits_country_flag_warnings():
    feed = _feed("RCJI25")
    plan = build_plan(
        feed, ImportParams(region_slug="x", default_country="BR"), ExistingSnapshot.empty()
    )
    kinds = {w.kind for w in plan.warnings}
    assert "country_unresolved" in kinds
    assert "placeholder_dropped" in kinds


def test_build_plan_skips_unchanged_matches_on_reimport():
    feed = _feed("RCJE26")
    snap = ExistingSnapshot.empty()
    snap.match_lastpub_by_seq = {
        m["number"]: m["last_published"] for m in load_payload("RCJE26", "matches")["matches"]
    }
    snap.tournament = object()
    plan = build_plan(feed, ImportParams(region_slug="x"), snap)
    assert plan.summary()["matches"]["create"] == 0
    assert plan.summary()["matches"]["skip"] == 140


def test_build_plan_excludes_noncompetitive_leagues_and_teams_rcji25():
    feed = _feed("RCJI25")
    plan = build_plan(
        feed, ImportParams(region_slug="x", default_country="BR"), ExistingSnapshot.empty()
    )
    s = plan.summary()
    # Only the 4 competitive leagues (Open, Lightweight, SuperTeam Open,
    # SuperTeam Lightweight) — NOT the SSL/Interview leagues.
    assert s["leagues"]["create"] == 4
    assert s["teams"]["create"] == 54
    # No empty (non-competitive) league leaked in:
    league_abbrevs = {lg.abbrev for lg in plan.leagues}
    assert not (league_abbrevs & {"OSSL", "LWSSL", "IntO", "IntLW"})
    # Every planned team belongs to a planned (competitive) league:
    assert all(t.league_abbrev in league_abbrevs for t in plan.teams)
    # League order is gap-free 1..4:
    assert sorted(lg.order for lg in plan.leagues) == [1, 2, 3, 4]


def test_build_plan_warns_on_timezone_mismatch():
    # Issue #105: host override differs from CatiGoal's published tz -> warn.
    feed = _feed("RCJE26")  # feed tz is Etc/GMT-1
    plan = build_plan(
        feed,
        ImportParams(region_slug="x", timezone="Europe/Rome"),
        ExistingSnapshot.empty(),
    )
    kinds = {w.kind for w in plan.warnings}
    assert "timezone_mismatch" in kinds
    # No mismatch warning when the override equals the feed's tz.
    plan_same = build_plan(
        feed, ImportParams(region_slug="x", timezone="Etc/GMT-1"), ExistingSnapshot.empty()
    )
    assert "timezone_mismatch" not in {w.kind for w in plan_same.warnings}
    # No mismatch warning when the host supplies no override.
    plan_none = build_plan(feed, ImportParams(region_slug="x"), ExistingSnapshot.empty())
    assert "timezone_mismatch" not in {w.kind for w in plan_none.warnings}


def test_build_plan_flags_already_scored_but_imports_as_scheduled():
    # RCJE26's feed matches all carry a score; Part 1 still imports them as
    # scheduled fixtures (this app owns results) and flags them for the host.
    feed = _feed("RCJE26")
    plan = build_plan(feed, ImportParams(region_slug="x"), ExistingSnapshot.empty())
    already = [w for w in plan.warnings if w.kind == "already_scored"]
    assert already, "expected already_scored warnings for a fully-scored feed"
    # The matches are scheduled fixtures, not completed, despite source scores.
    assert all(m.status == "scheduled" or m.is_bye for m in plan.matches)
    assert any(m.already_scored for m in plan.matches)


def test_build_plan_flags_missing_timezone_rcje2025():
    # RCJE2025's feed omits tournament_publishing_timezone -> warn (defaults UTC)
    # unless an explicit override is supplied.
    feed = _feed("RCJE2025")
    plan = build_plan(
        feed, ImportParams(region_slug="x", default_country="IT"), ExistingSnapshot.empty()
    )
    assert any(w.kind == "timezone_missing" for w in plan.warnings)
    plan2 = build_plan(
        feed,
        ImportParams(region_slug="x", default_country="IT", timezone="Europe/Rome"),
        ExistingSnapshot.empty(),
    )
    assert not any(w.kind == "timezone_missing" for w in plan2.warnings)
