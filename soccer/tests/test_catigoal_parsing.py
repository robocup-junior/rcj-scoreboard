"""CatiGoal feed boundary: malformed feeds and stage classification."""

import pytest

from soccer.catigoal.client import CatigoalError, RawFeed
from soccer.catigoal.dto import parse_feed
from soccer.catigoal.stages import (
    SKIP,
    SWISS,
    UNKNOWN,
    classify_stage,
)


def _match_row(**extra):
    return {"number": 1, "league": "X", "league_stage": "Y", "last_published": "t", **extra}


@pytest.mark.parametrize(
    "matches_payload",
    [
        {"matches": [_match_row()]},
        {"tournament_publishing_timezone": "Not/AZone", "matches": []},
        {"matches": [_match_row(duration="banana")]},
    ],
)
def test_malformed_feed_raises_catigoal_error(matches_payload):
    raw = RawFeed(
        slug="BAD",
        base_url="https://catigoal.com",
        matches_payload=matches_payload,
        leagues_payload={"leagues": [{"name": "no abbrev"}]},
    )
    with pytest.raises(CatigoalError):
        parse_feed(raw)


@pytest.mark.parametrize(
    "expected, names",
    [
        ((SWISS, None), ["Swiss", "swiss", "Swiss System", "Swiss Stage"]),
        ((SKIP, None), ["Interview 3", "Friendly Match"]),
        # "bracket" is too generic, and an abbreviation inside a word is not a knockout.
        ((UNKNOWN, None), ["Mystery Bracket", "Transfer Window"]),
    ],
)
def test_classify_stage(expected, names):
    assert {name: classify_stage(name) for name in names} == dict.fromkeys(names, expected)
