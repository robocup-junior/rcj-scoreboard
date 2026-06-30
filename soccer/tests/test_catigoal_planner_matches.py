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


def _synthetic_feed(stage_names, matches=None):
    """Build a FeedDTO from a one-league feed with the given stage names."""
    return parse_feed(
        RawFeed(
            slug="SYN",
            base_url="https://catigoal.com",
            matches_payload={
                "tournament_name": "Synthetic",
                "tournament_abbrev": "SYN",
                "tournament_publishing_timezone": "UTC",
                "matches": matches or [],
            },
            leagues_payload={
                "leagues": [
                    {
                        "abbrev": "V",
                        "name": "Vision",
                        "league_stages": [{"name": n} for n in stage_names],
                    }
                ]
            },
        )
    )


def test_bare_swiss_stage_becomes_one_round_shell():
    # RCJI26 publishes a single stage named "Swiss" (no per-round breakdown) and
    # no matches yet. It must classify as a Swiss stage (not be left out), with
    # a one-round shell the host can extend.
    feed = _synthetic_feed(["Swiss"])
    stages = plan_stages(feed)
    assert len(stages) == 1
    s = stages[0]
    assert s.name == "Swiss"
    assert s.stage_type == "swiss"
    assert s.swiss_rounds == 1
    assert s.stage_round_indexes == [1]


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


def test_import_scores_marks_two_team_match_completed_with_points():
    # RCJE26's feed is fully scored. With import_scores on, both-team matches
    # become completed results; points are recomputed from the scheme (not the
    # feed's points fields).
    feed = _feed("RCJE26")
    stages = plan_stages(feed)
    matches, _dropped, warnings = plan_matches(
        feed, stages, ImportParams(region_slug="x", import_scores=True, points_win=3, points_draw=1)
    )
    scored = [m for m in matches if not m.is_bye and m.status == "completed"]
    assert scored, "expected completed results when importing scores"
    for m in scored:
        assert m.home_goals is not None and m.away_goals is not None
        # Points match the recomputed scheme, not whatever CatiGoal published.
        if m.home_goals > m.away_goals:
            assert (m.home_points, m.away_points) == (3, 0)
        elif m.home_goals < m.away_goals:
            assert (m.home_points, m.away_points) == (0, 3)
        else:
            assert (m.home_points, m.away_points) == (1, 1)
    # The "imported as scheduled (this app owns)" warning must NOT fire when the
    # host explicitly opted into importing the scores.
    assert not [w for w in warnings if w[0] == "already_scored"]


def test_import_scores_off_keeps_two_team_match_scheduled():
    feed = _feed("RCJE26")
    stages = plan_stages(feed)
    matches, _dropped, warnings = plan_matches(feed, stages, ImportParams(region_slug="x"))
    assert all(m.status == "scheduled" or m.is_bye for m in matches)
    assert [w for w in warnings if w[0] == "already_scored"]


def test_import_scores_skips_tied_single_elim():
    # A tied knockout result can't be a completed match (the model forbids it),
    # so it stays a scheduled fixture and is flagged.
    import dataclasses

    from soccer.catigoal.stages import SINGLE_ELIM

    feed = _feed("RCJE26")
    stages = plan_stages(feed)
    se = next(s for s in stages if s.stage_type == SINGLE_ELIM)
    raw = se.source_stages[0]
    # Force a tie on a real both-team match in that single-elim stage.
    target = next(
        m
        for m in feed.matches
        if m.league_stage == raw and m.team1_id and m.team2_id and m.goals1 is not None
    )
    patched = [
        dataclasses.replace(m, goals1=2, goals2=2) if m is target else m for m in feed.matches
    ]
    feed = dataclasses.replace(feed, matches=patched)
    matches, _dropped, warnings = plan_matches(
        feed, stages, ImportParams(region_slug="x", import_scores=True)
    )
    tied = next(m for m in matches if m.sequence == target.number)
    assert tied.status == "scheduled"
    assert [w for w in warnings if w[0] == "score_not_imported"]
