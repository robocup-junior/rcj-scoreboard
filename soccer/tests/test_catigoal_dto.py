from soccer.catigoal.client import RawFeed
from soccer.catigoal.dto import parse_feed
from soccer.tests.catigoal_fixtures import load_payload


def _raw(slug):
    return RawFeed(
        slug=slug,
        base_url="https://catigoal.com",
        matches_payload=load_payload(slug, "matches"),
        leagues_payload=load_payload(slug, "leagues"),
    )


def test_parse_feed_tournament_meta():
    feed = parse_feed(_raw("RCJI25"))
    assert feed.meta.slug == "RCJI25"
    assert feed.meta.name == "Salvador 2025"
    assert feed.meta.timezone == "Etc/GMT+3"


def test_parse_feed_absent_timezone_is_none():
    feed = parse_feed(_raw("RCJE2025"))
    assert feed.meta.timezone is None  # RCJE2025 omits the key entirely


def test_parse_feed_leagues_and_teams():
    feed = parse_feed(_raw("RCJI25"))
    abbrevs = {lg.abbrev for lg in feed.leagues}
    assert "OPEN" in abbrevs
    # teams deduped by catigoal id
    assert len(feed.teams) == 104
    sample = feed.teams[2163]
    assert sample.name == "LNX Robots"
    assert "Slovakia" in sample.affiliation


def test_parse_feed_match_fields_and_bye():
    feed = parse_feed(_raw("RCJI25"))
    by_number = {m.number: m for m in feed.matches}
    bye = by_number[68]
    assert bye.team1_id == 2157
    assert bye.team2_id is None
    first = by_number[1]
    assert first.league_name == "Open"
    assert first.league_stage == "SwissR1"
    assert first.team1_id and first.team2_id
