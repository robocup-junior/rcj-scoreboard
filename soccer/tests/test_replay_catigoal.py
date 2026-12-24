"""CatiGoal replay (#385): input building, command safety, and the slow full replay.

The full replay runs the anonymised German Open 2026 data (``data/go2026_replay.json``)
through the scoreboard. It is slow, so it is skipped unless ``RUN_SLOW_TESTS=1``.
"""

import json
import os
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.core.management import CommandError, call_command

from core.models import Tournament
from core.tests.factories import TournamentFactory, UserFactory
from soccer.catigoal.replay import REPLAY_MARKER, Replay
from soccer.catigoal.replay_input import (
    FORMAT,
    anonymise,
    build_replay_input,
    parse_standings_html,
)
from soccer.models import SoccerStageConfig

DATA = Path(__file__).parent / "data" / "go2026_replay.json"


def _row(team_id, cells):
    tds = "".join(f"<td>{c}</td>" for c in cells)
    return f'<tr><td>1</td><td><a href="/X/matches?team={team_id}">T{team_id}</a></td>{tds}</tr>'


def _table(rows):
    """A CatiGoal stage standings page: (team id, P, W/D/L, Pts, GF, GA, rank)."""
    body = "".join(
        _row(t, ["Org", p, wdl, pts, gf, ga, gf - ga, f"<span>{rank}</span>", "qualified"])
        for t, p, wdl, pts, gf, ga, rank in rows
    )
    return f"<html><table><tbody>{body}</tbody></table></html>"


def _team(team_id):
    return {"id": team_id, "name": f"Name {team_id}", "affiliation": f"School {team_id % 2}"}


def _match(number, stage, home, away, goals=(None, None), league="L", start="2026-03-12T09:00:00"):
    return {
        "number": number,
        "league": league,
        "league_stage": stage,
        "group_name": None,
        "team1": _team(home) if home else None,
        "team2": _team(away) if away else None,
        "start": start,
        "duration": "00:40:00",
        "pitch": "A_Field01 ",
        "goals1": goals[0],
        "goals2": goals[1],
        "referees": [
            {"first_name": "Zed", "last_name": "Ref"},
            {"first_name": "Al", "last_name": "Bee"},
        ],
    }


@pytest.fixture
def feed():
    leagues = {
        "tournament_abbrev": "EV26",
        "tournament_name": "Calendar item 26",
        "leagues": [
            {
                "abbrev": "L",
                "name": "L",
                "league_stages": [
                    {"name": "Runde 1", "standings_publishing_state": "PUBLISHED"},
                    {"name": "Runde 2", "standings_publishing_state": "PUBLISHED"},
                    {"name": "Finals", "standings_publishing_state": "PUBLISHED"},
                ],
            },
            {"abbrev": "I", "name": "Interviews", "league_stages": [{"name": "Talk"}]},
        ],
    }
    matches = {
        "tournament_publishing_timezone": "Europe/Berlin",
        "matches": [
            _match(1, "Runde 1", 11, 12, (2, 0)),
            _match(2, "Runde 1", 13, 14, (1, 1)),
            _match(9, "Runde 1", 15, 16, (0, 3)),
            # Two of round 2's results were never published in the feed.
            _match(3, "Runde 2", 11, 13, start="2026-03-12T10:00:00"),
            _match(4, "Runde 2", 12, 14, start="2026-03-12T10:00:00"),
            _match(8, "Runde 2", 16, 15, (1, 0), start="2026-03-12T10:00:00"),
            _match(5, "Finals", 14, 13, start="2026-03-12T11:00:00"),
            _match(6, "Finals", 16, 11, start="2026-03-12T11:00:00"),
            _match(7, "Talk", None, None, league="Interviews"),
        ],
    }
    pages = {
        ("L", 0): _table(
            [
                (16, 1, "1 / 0 / 0", 3, 3, 0, 1),
                (11, 1, "1 / 0 / 0", 3, 2, 0, 2),
                (13, 1, "0 / 1 / 0", 1, 1, 1, 3),
                (14, 1, "0 / 1 / 0", 1, 1, 1, 3),
                (12, 1, "0 / 0 / 1", 0, 0, 2, 5),
                (15, 1, "0 / 0 / 1", 0, 0, 3, 6),
            ]
        ),
        ("L", 1): _table(
            [
                (16, 2, "2 / 0 / 0", 6, 4, 0, 1),
                (11, 2, "2 / 0 / 0", 6, 5, 1, 1),
                (14, 2, "1 / 1 / 0", 4, 3, 1, 3),
                (13, 2, "0 / 1 / 1", 1, 2, 4, 4),
                (12, 2, "0 / 0 / 2", 0, 0, 4, 5),
                (15, 2, "0 / 0 / 2", 0, 0, 4, 5),
            ]
        ),
        ("L", 2): _table(
            [
                (16, 1, "1 / 0 / 0", 3, 4, 2, 1),
                (11, 1, "0 / 0 / 1", 0, 2, 4, 2),
                (13, 1, "1 / 0 / 0", 3, 1, 0, 3),
                (14, 1, "0 / 0 / 1", 0, 0, 1, 4),
            ]
        ),
    }
    return leagues, matches, pages


@pytest.mark.parametrize("count", [4, 5])
def test_replay_keeps_supported_referee_counts(count):
    replay = Replay(
        {"format": FORMAT, "tournament": {"timezone": "UTC"}}, slug="referees", actor=None
    )
    matches = [{"away": "T2", "referees": ["R"] * count} for _ in range(2)]

    assert replay._referees_wanted(SimpleNamespace(abbrev="L"), matches, "setup") == count
    assert not [d for d in replay.report.differences if d.cause == "unsupported"]


@pytest.mark.sweep
def test_parse_standings_page():
    rows = parse_standings_html(_table([(7, 3, "2 / 1 / 0", 7, 9, 2, 1)]))
    assert rows == [
        {
            "team_id": 7,
            "played": 3,
            "won": 2,
            "drawn": 1,
            "lost": 0,
            "points": 7,
            "goals_for": 9,
            "goals_against": 2,
            "rank": 1,
        }
    ]
    assert parse_standings_html("<html>no field</html>") == []


@pytest.mark.sweep
def test_build_classifies_stages_and_recovers_missing_results(feed):
    data = build_replay_input(*feed)

    assert data["format"] == FORMAT
    [league] = data["leagues"]
    swiss, finals = league["stages"]
    assert swiss["kind"] == "swiss" and len(swiss["rounds"]) == 2
    # Round 2 goals come from the cumulative standings delta.
    r2 = {m["number"]: m for m in swiss["rounds"][1]["matches"]}
    assert (r2[3]["home_goals"], r2[3]["away_goals"], r2[3]["result_source"]) == (3, 1, "standings")
    assert (r2[4]["home_goals"], r2[4]["away_goals"]) == (0, 2)
    assert r2[8]["result_source"] == "feed"
    # Finals: the 1st v 2nd match is the final, whatever its number; goals from its table.
    assert finals["kind"] == "final_and_third"
    final, third = finals["matches"]
    assert (final["label"], final["home"], final["away"]) == ("F", "16", "11")
    assert (final["home_goals"], final["away_goals"]) == (4, 2)
    assert (third["label"], third["home"], third["home_goals"], third["away_goals"]) == (
        "3RD",
        "14",
        0,
        1,
    )
    # Finals decide 1-4; the rest keep their last Swiss places (5 is shared).
    assert [(r["team"], r["rank"]) for r in league["final_ranking"]] == [
        ("16", 1),
        ("11", 2),
        ("13", 3),
        ("14", 4),
        ("12", 5),
        ("15", 5),
    ]
    # The interview slots are not games.
    assert [o["league"] for o in data["out_of_scope"]] == ["I"]
    assert data["fields"] == [{"name": "A_Field01", "leagues": ["L"]}]


def test_anonymise_replaces_names_and_keeps_referee_order(feed):
    data = anonymise(build_replay_input(*feed))
    text = json.dumps(data)

    for secret in ("Name 1", "School", "Zed", "Bee", "Calendar item 26"):
        assert secret not in text
    # "Bee" sorts before "Ref": numbering follows the real (last, first) name order.
    refs = {r["key"]: r["last_name"] for r in data["referees"]}
    assert sorted(refs.values()) == ["01", "02"]
    first_match = data["leagues"][0]["stages"][0]["rounds"][0]["matches"][0]
    assert first_match["referees"] == ["R02", "R01"]


@pytest.mark.django_db
def test_command_refuses_a_tournament_it_did_not_create(settings, tmp_path):
    settings.DEBUG = True
    TournamentFactory(slug="replay-go2026")
    with pytest.raises(CommandError, match="not created by replay_catigoal"):
        call_command("replay_catigoal", str(DATA), "--reset")
    assert Tournament.objects.filter(slug="replay-go2026").count() == 1


@pytest.mark.django_db
def test_command_refuses_to_reset_an_archived_replay(settings):
    settings.DEBUG = True
    TournamentFactory(slug="replay-go2026", external_ref={REPLAY_MARKER: True}, is_archived=True)
    with pytest.raises(CommandError, match="archived"):
        call_command("replay_catigoal", str(DATA), "--reset")
    assert Tournament.objects.filter(slug="replay-go2026").count() == 1


@pytest.mark.django_db
def test_command_refuses_with_debug_off(settings):
    settings.DEBUG = False
    with pytest.raises(CommandError, match="DEBUG is off"):
        call_command("replay_catigoal", str(DATA))


def _places_ok(catigoal, ours):
    """Teams whose scoreboard place falls outside their (possibly shared) CatiGoal place."""
    size = Counter(r["rank"] for r in catigoal)
    off = []
    for r in catigoal:
        place = ours.index(r["team"]) + 1
        if not r["rank"] <= place < r["rank"] + size[r["rank"]]:
            off.append((r["rank"], place))
    return off


@pytest.mark.slow
@pytest.mark.skipif(not os.environ.get("RUN_SLOW_TESTS"), reason="slow: set RUN_SLOW_TESTS=1")
@pytest.mark.django_db(transaction=True)
def test_replay_german_open_2026_final_ranking():
    data = json.loads(DATA.read_text(encoding="utf-8"))
    report = Replay(data, slug="replay-test", actor=UserFactory()).run()

    assert Tournament.objects.get(slug="replay-test").external_ref[REPLAY_MARKER] is True
    assert report.stopped == {}
    assert [d for d in report.differences if d.cause == "bug"] == []
    # The 2vs2 finals are one "final and third place" stage, not two 2-team knockouts.
    formats = SoccerStageConfig.objects.filter(
        stage__league__tournament__slug="replay-test", stage__stage_type="single_elim"
    ).values_list("knockout_format", flat=True)
    assert list(formats) == ["final_third", "final_third"]
    assert not [d for d in report.differences if d.area == "format" and d.cause == "unsupported"]
    rankings = report.final_rankings
    for abbrev in ("1vs1e", "2vs2L", "2vs2o"):
        assert _places_ok(rankings[abbrev]["catigoal"], rankings[abbrev]["scoreboard"]) == []
    # Known rule difference: the top two are level on points and goal difference and never
    # met; CatiGoal ranks by goals scored, the scoreboard falls back to the seed.
    assert _places_ok(rankings["1vs1L"]["catigoal"], rankings["1vs1L"]["scoreboard"]) == [
        (1, 2),
        (2, 1),
    ]
    # CatiGoal's only superteam table was published after one of three games.
    assert data["leagues"][4]["final_ranking_outdated"] is True
    assert report.counts["1vs1e"]["tables_equal"] == 6


@pytest.mark.slow
@pytest.mark.skipif(not os.environ.get("RUN_SLOW_TESTS"), reason="slow: set RUN_SLOW_TESTS=1")
@pytest.mark.django_db(transaction=True)
def test_replay_1vs1_lightweight_with_goals_scored_tiebreak_matches_catigoal():
    """#432: with CatiGoal's own order (goal difference, goals scored) the champions agree."""
    data = json.loads(DATA.read_text(encoding="utf-8"))
    for league in data["leagues"]:
        if league["abbrev"] == "1vs1L":
            league["tiebreak_order"] = ["goal_difference", "goals_scored", "head_to_head"]
    report = Replay(data, slug="replay-test-tb", actor=UserFactory()).run()

    assert [d for d in report.differences if d.cause == "bug"] == []
    rankings = report.final_rankings
    assert _places_ok(rankings["1vs1L"]["catigoal"], rankings["1vs1L"]["scoreboard"]) == []
