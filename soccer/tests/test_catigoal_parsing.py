"""CatiGoal feed boundary: HTTP client, DTO parsing, country and stage classification."""

import io
import json

import pytest

from soccer.catigoal.client import DEFAULT_BASE_URL, CatigoalError, RawFeed, fetch_feed
from soccer.catigoal.country import resolve_country
from soccer.catigoal.dto import parse_feed
from soccer.catigoal.plan import Action, Plan, PlannedMatch, PlannedStage
from soccer.catigoal.stages import (
    ROUND_ROBIN,
    SINGLE_ELIM,
    SKIP,
    SWISS,
    UNKNOWN,
    classify_stage,
    finals_leg,
    group_name_to_int,
)
from soccer.tests.catigoal_fixtures import SLUGS, feed, load_payload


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


def test_parse_feed_fixture_fields():
    rcji25 = feed("RCJI25")
    assert (rcji25.meta.slug, rcji25.meta.name, rcji25.meta.timezone) == (
        "RCJI25",
        "Salvador 2025",
        "Etc/GMT+3",
    )
    assert "OPEN" in {lg.abbrev for lg in rcji25.leagues}
    assert len(rcji25.teams) == 104  # deduplicated by CatiGoal id
    assert rcji25.teams[2163].name == "LNX Robots"
    assert "Slovakia" in rcji25.teams[2163].affiliation
    matches = {m.number: m for m in rcji25.matches}
    assert (matches[68].team1_id, matches[68].team2_id) == (2157, None)  # a bye
    assert (matches[1].league_name, matches[1].league_stage) == ("Open", "SwissR1")
    assert feed("RCJE2025").meta.timezone is None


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


@pytest.mark.parametrize("slug", SLUGS)
def test_no_fixture_affiliation_resolves_to_a_wrong_country(slug):
    pinned = {"republic of korea": "KR", "brasil": "BR", "united arab emirates": "AE"}
    rows = load_payload(slug, "matches")["matches"]
    affiliations = {
        (row.get(k) or {}).get("affiliation") or "" for row in rows for k in ("team1", "team2")
    }
    for affiliation in affiliations:
        code = resolve_country(affiliation)
        assert code is None or len(code) == 2
        for needle, want in pinned.items():
            if needle in affiliation.lower():
                assert code == want, affiliation


@pytest.mark.parametrize(
    "expected, names",
    [
        ((SWISS, 3), ["SwissR3"]),
        ((SWISS, 7), ["Swiss R7"]),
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


@pytest.mark.parametrize(
    "group_name, group, leg",
    [("Group 2", 2, None), (" 1. Set", None, 1), (" 2. Set", None, 2), (None, None, None)],
)
def test_group_and_finals_leg_parsing(group_name, group, leg):
    assert group_name_to_int(group_name) == group
    assert finals_leg(group_name) == leg


def test_plan_summary_counts_by_type_and_action():
    plan = Plan()
    plan.stages.append(
        PlannedStage(
            action=Action.CREATE, league_abbrev="OPEN", name="Swiss", stage_type=SWISS, order=1
        )
    )
    for action in (Action.CREATE, Action.SKIP):
        plan.matches.append(
            PlannedMatch(
                action=action,
                league_abbrev="OPEN",
                stage_key=("OPEN", "Swiss"),
                sequence=1,
                home_team_cid=1,
                away_team_cid=2,
                is_bye=False,
                status="scheduled",
                last_published="t",
            )
        )
    plan.warn("kind", "message")
    summary = plan.summary()
    assert summary["stages"] == {"create": 1, "update": 0, "skip": 0}
    assert summary["matches"] == {"create": 1, "update": 0, "skip": 1}
    assert (summary["stage_entries"], summary["warnings"]) == (0, 1)
