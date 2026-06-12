from soccer.catigoal.client import RawFeed
from soccer.catigoal.dto import parse_feed
from soccer.catigoal.params import ImportParams
from soccer.catigoal.planner import plan_matches, plan_stages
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


def test_two_team_match_is_scheduled_with_no_result():
    feed = _feed("RCJI25")
    stages = plan_stages(feed)
    matches, _dropped, _warnings = plan_matches(feed, stages, ImportParams(region_slug="x"))
    by_seq = {(m.league_abbrev, m.sequence): m for m in matches}
    m1 = by_seq[("OPEN", 1)]
    assert m1.status == "scheduled"
    assert m1.home_goals is None and m1.away_goals is None
    assert m1.home_team_cid and m1.away_team_cid
    assert m1.stage_round_index == 1  # SwissR1 -> round 1


def test_bye_is_completed_canonical():
    feed = _feed("RCJI25")
    stages = plan_stages(feed)
    matches, _dropped, _warnings = plan_matches(
        feed, stages, ImportParams(region_slug="x", points_win=3)
    )
    byes = [m for m in matches if m.is_bye]
    assert byes
    b = byes[0]
    assert b.status == "completed"
    assert b.home_team_cid is not None and b.away_team_cid is None
    assert b.home_goals == 10 and b.away_goals == 0
    assert b.home_points == 3 and b.away_points == 0


def test_both_null_placeholder_is_dropped():
    feed = _feed("RCJI25")
    stages = plan_stages(feed)
    matches, dropped, _warnings = plan_matches(feed, stages, ImportParams(region_slug="x"))
    assert 154 in dropped and 166 in dropped and 178 in dropped
    assert all(not (m.home_team_cid is None and m.away_team_cid is None) for m in matches)


def test_noncompetitive_stage_matches_excluded():
    feed = _feed("RCJI25")
    stages = plan_stages(feed)
    matches, _dropped, _warnings = plan_matches(feed, stages, ImportParams(region_slug="x"))
    assert all(m.stage_key in {s.key for s in stages} for m in matches)
