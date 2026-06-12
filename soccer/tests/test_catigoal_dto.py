import pytest

from soccer.catigoal.client import CatigoalError, RawFeed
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


@pytest.mark.parametrize(
    "matches_payload",
    [
        {"matches": [{"number": 1}]},  # match missing league/league_stage/teams/last_published
        {"leagues_placeholder": True},  # no "matches" key at all is tolerated (empty), but...
        {"matches": [{"number": 1, "league": "X", "league_stage": "Y", "last_published": "t"}]},
    ],
)
def test_parse_feed_malformed_raises_catigoal_error(matches_payload):
    # A partial/oddly-shaped feed must surface as CatigoalError (caught by the
    # web/CLI layers), never a bare KeyError/TypeError 500.
    raw = RawFeed(
        slug="BAD",
        base_url="https://catigoal.com",
        matches_payload=matches_payload,
        leagues_payload={"leagues": [{"name": "no abbrev"}]},
    )
    with pytest.raises(CatigoalError):
        parse_feed(raw)


@pytest.mark.parametrize(
    "matches_payload",
    [
        {"tournament_publishing_timezone": "Not/AZone", "matches": []},
        {
            "matches": [
                {
                    "number": 1,
                    "league": "X",
                    "league_stage": "Y",
                    "last_published": "t",
                    "start": "not-a-date",
                }
            ]
        },
        {
            "matches": [
                {
                    "number": 1,
                    "league": "X",
                    "league_stage": "Y",
                    "last_published": "t",
                    "duration": "banana",
                }
            ]
        },
    ],
)
def test_parse_feed_invalid_values_raise_catigoal_error(matches_payload):
    # Bad-but-present values (timezone / start / duration) must surface as
    # CatigoalError at the parse boundary, not a ValueError/ZoneInfoNotFoundError
    # 500 deep in the committer.
    raw = RawFeed(
        slug="BAD",
        base_url="https://catigoal.com",
        matches_payload=matches_payload,
        leagues_payload={"leagues": []},
    )
    with pytest.raises(CatigoalError):
        parse_feed(raw)
