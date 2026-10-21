"""CatiGoal feed boundary: HTTP client, DTO parsing, country and stage classification."""

import io
import json

import pytest

from soccer.catigoal.client import DEFAULT_BASE_URL, CatigoalError, RawFeed, fetch_feed
from soccer.catigoal.country import resolve_country
from soccer.catigoal.dto import parse_feed
from soccer.catigoal.stages import (
    ROUND_ROBIN,
    SINGLE_ELIM,
    SKIP,
    SWISS,
    UNKNOWN,
    classify_stage,
)


class _FakeOpener:
    def __init__(self, by_url):
        self.by_url = by_url
        self.seen = []

    def open(self, req, timeout=None):
        self.seen.append(req.full_url)
        return io.BytesIO(json.dumps(self.by_url[req.full_url]).encode())


@pytest.mark.parametrize("base_url", [DEFAULT_BASE_URL, "https://example.test/"])
def test_fetch_feed_reads_matches_then_leagues(base_url):
    base = base_url.rstrip("/")
    urls = [f"{base}/rest/v1/X/{resource}?format=json" for resource in ("matches", "leagues")]
    opener = _FakeOpener({urls[0]: {"matches": [{"number": 1}]}, urls[1]: {"leagues": []}})
    raw = fetch_feed("X", base_url=base_url, opener=opener)
    assert opener.seen == urls
    assert (raw.slug, raw.base_url) == ("X", base)
    assert raw.matches_payload == {"matches": [{"number": 1}]}
    assert raw.leagues_payload == {"leagues": []}


def _match_row(**extra):
    return {"number": 1, "league": "X", "league_stage": "Y", "last_published": "t", **extra}


@pytest.mark.parametrize(
    "matches_payload",
    [
        {"matches": [{"number": 1}]},
        {"leagues_placeholder": True},  # leagues below lack an abbrev
        {"matches": [_match_row()]},
        {"tournament_publishing_timezone": "Not/AZone", "matches": []},
        {"matches": [_match_row(start="not-a-date")]},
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
    "affiliation, expected",
    [
        ("Gymnázium Grösslingová 18, Bratislava - Slovakia", "SK"),
        ("RITSUMEIKAN MORIYAMA SENIOR HIGH SCHOOL - Japan", "JP"),
        ("Princeton Soccer Robotistry - USA", "US"),
        ("Escola dos Moradores de Macau - China", "CN"),
        ("NAMDONG HIGHTECH -Republic of Korea", "KR"),  # never KP
        ("Ministry of Education - United Arab Emirates", "AE"),
        ("Germany - Lessing-Gymnasium Neu-Ulm", "DE"),
        ("Italy - IIS Cobianchi - Elettra Robotics Lab", "IT"),
        ("Italy", "IT"),
        ("Slovenia", "SI"),
        ("Brasil", "BR"),
        ("", None),
        ("INTERNATIONAL", None),
        ("SSL University", None),
    ],
)
def test_resolve_country(affiliation, expected):
    assert resolve_country(affiliation) == expected


@pytest.mark.parametrize(
    "expected, names",
    [
        ((SWISS, 3), ["SwissR3"]),
        ((SWISS, 7), ["Swiss R7"]),
        ((SWISS, None), ["Swiss", "swiss", "Swiss System", "Swiss Stage"]),
        ((ROUND_ROBIN, 5), ["2vs2LW Groupphase 5"]),
        ((ROUND_ROBIN, None), ["Round Robin", "Group Phase", "RR", "Stage 1", "Pool A"]),
        ((ROUND_ROBIN, None), ["Preliminary", "Division 2"]),
        ((SINGLE_ELIM, None), ["Semifinals", "Finals", "Final", "Quarterfinals", "Quarters"]),
        ((SINGLE_ELIM, None), ["Playoffs", "Play-off", "Knockout", "Round of 16", "Last 8"]),
        ((SINGLE_ELIM, None), ["Third place", "Bronze Match", "QF", "SF2", "RO16"]),
        ((SKIP, None), ["Interview 3", "Friendly Match"]),
        # "bracket" is too generic, and an abbreviation inside a word is not a knockout.
        ((UNKNOWN, None), ["Mystery Bracket", "Transfer Window"]),
    ],
)
def test_classify_stage(expected, names):
    assert {name: classify_stage(name) for name in names} == dict.fromkeys(names, expected)
