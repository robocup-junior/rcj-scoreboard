from soccer.catigoal.client import RawFeed
from soccer.catigoal.dto import parse_feed
from soccer.catigoal.planner import plan_stages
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


def test_swiss_rounds_collapse_to_one_stage_rcji25():
    feed = _feed("RCJI25")
    stages = plan_stages(feed)
    open_swiss = [s for s in stages if s.league_abbrev == "OPEN" and s.stage_type == "swiss"]
    assert len(open_swiss) == 1
    s = open_swiss[0]
    assert s.swiss_rounds == 7
    assert s.stage_round_indexes == [1, 2, 3, 4, 5, 6, 7]
    assert "SwissR1" in s.source_stages and "SwissR7" in s.source_stages


def test_numbered_groupphases_collapse_to_one_rr_rcje2025():
    feed = _feed("RCJE2025")
    stages = plan_stages(feed)
    lw = [s for s in stages if s.stage_type == "round_robin" and len(s.stage_round_indexes) == 6]
    assert lw, "expected one RR stage collapsed from 6 numbered groupphases"


def test_semis_and_finals_are_separate_single_elim_rcje26():
    feed = _feed("RCJE26")
    stages = plan_stages(feed)
    by_league = {}
    for s in stages:
        by_league.setdefault(s.league_abbrev, []).append(s)
    for lg, sts in by_league.items():
        ordered = sorted(sts, key=lambda x: x.order)
        types = [x.stage_type for x in ordered]
        assert types == ["round_robin", "single_elim", "single_elim"], (lg, types)
        assert [x.order for x in ordered] == list(range(1, len(ordered) + 1))


def test_interview_and_friendly_are_skipped():
    feed = _feed("RCJI25")
    stages = plan_stages(feed)
    assert all(s.stage_type != "skip" for s in stages)
    names = {s.name for s in stages}
    assert not any("Interview" in n or "Friendly" in n for n in names)
