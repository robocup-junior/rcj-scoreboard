"""Tests for the `import_cms` management command
(rescue/management/commands/import_cms.py) against a `mongomock`
in-memory Mongo instance seeded with fixtures matching the real CMS
schemas (rcj-rescue-cms-1/models/competition.js, lineMap.js, mazeMap.js,
lineRun.js/mazeRun.js) -- no live Mongo source is available in this
environment, so `mongomock` stands in via a monkeypatch of
`get_mongo_client`, exactly as the command's docstring anticipates.
"""

from unittest.mock import patch

import mongomock
import pytest
from bson import ObjectId
from django.core.management import call_command
from django.core.management.base import CommandError

from core.models import League, Stage, Team
from core.tests.factories import TournamentFactory
from rescue.models import RescueField, RescueMap, RescueRankingConfig, RescueRound, RescueRun

pytestmark = pytest.mark.django_db

MONGO_URI = "mongodb://localhost/rcj_rescue_test"


def _seed_client():
    """A mongomock client + a realistic single-competition fixture:
    2 leagues (Line, Maze), 4 teams (2 per league), 1 round, 1 field,
    1 line map, 1 maze map, 1 line run, 1 maze run -- structurally
    faithful to the real schemas, deliberately small."""
    client = mongomock.MongoClient(MONGO_URI)
    db = client.get_default_database()

    competition_id = ObjectId()
    round_id = ObjectId()
    field_id = ObjectId()
    line_team_a = ObjectId()
    line_team_b = ObjectId()
    maze_team_a = ObjectId()
    line_map_id = ObjectId()
    maze_map_id = ObjectId()

    db.competitions.insert_one(
        {
            "_id": competition_id,
            "name": "Test Open 2026",
            "leagues": [
                {"league": "Line", "mode": "SUM_OF_BEST_N_GAMES", "num": 5, "disclose": True},
                {"league": "Maze", "mode": "SUM_OF_BEST_N_GAMES", "num": 3, "disclose": False},
            ],
        }
    )
    db.rounds.insert_one({"_id": round_id, "competition": competition_id, "name": "R1"})
    db.fields.insert_one({"_id": field_id, "competition": competition_id, "name": "Field A"})
    db.teams.insert_many(
        [
            {
                "_id": line_team_a,
                "competition": competition_id,
                "league": "Line",
                "name": "Line Alpha",
                "country": "DE",
                "teamCode": "LA1",
            },
            {
                "_id": line_team_b,
                "competition": competition_id,
                "league": "Line",
                "name": "Line Beta",
                "country": "AT",
            },
            {
                "_id": maze_team_a,
                "competition": competition_id,
                "league": "Maze",
                "name": "Maze Alpha",
                "country": "CH",
            },
        ]
    )
    db.linemaps.insert_one(
        {
            "_id": line_map_id,
            "competition": competition_id,
            "league": "Line",
            "name": "Line Map 1",
            "width": 4,
            "length": 4,
            "height": 1,
            "duration": 300,
            "finished": True,
            "victims": {"live": 2, "dead": 1},
            "tiles": [],
        }
    )
    db.mazemaps.insert_one(
        {
            "_id": maze_map_id,
            "competition": competition_id,
            "league": "Maze",
            "name": "Maze Map 1",
            "width": 2,
            "length": 2,
            "height": 1,
            "duration": 480,
            "finished": True,
            "leagueType": "standard",
            "startTile": {"x": 1, "y": 1, "z": 0},
            "cells": {"1,1,0": {"tile": {"checkpoint": True}}},
        }
    )
    db.lineruns.insert_one(
        {
            "_id": ObjectId(),
            "competition": competition_id,
            "round": round_id,
            "field": field_id,
            "map": line_map_id,
            "team": line_team_a,
            "score": 220,
            "raw_score": 220,
            "time": {"minutes": 4, "seconds": 30},
            "status": 3,
            "adjustment": 0,
        }
    )
    db.mazeruns.insert_one(
        {
            "_id": ObjectId(),
            "competition": competition_id,
            "round": round_id,
            "field": field_id,
            "map": maze_map_id,
            "team": maze_team_a,
            "score": 150,
            "time": {"minutes": 8, "seconds": 0},
            "status": 3,
            "adjustment": 0,
        }
    )
    # A run with an unresolvable team reference -- exercises the
    # skip-and-report (default) vs --strict (hard abort) branches.
    db.lineruns.insert_one(
        {
            "_id": ObjectId(),
            "competition": competition_id,
            "round": round_id,
            "field": field_id,
            "map": line_map_id,
            "team": ObjectId(),  # dangling reference, no matching team doc
            "score": 10,
            "time": {"minutes": 0, "seconds": 30},
            "status": 3,
            "adjustment": 0,
        }
    )
    return client, competition_id


@pytest.fixture
def mongo_fixture():
    client, competition_id = _seed_client()
    with patch("rescue.management.commands.import_cms.get_mongo_client", return_value=client):
        yield competition_id


def _run_import(competition_id, tournament_slug, **extra_options):
    call_command(
        "import_cms",
        mongo_uri=MONGO_URI,
        competition_id=str(competition_id),
        tournament_slug=tournament_slug,
        **extra_options,
    )


def test_full_import_creates_expected_rows(mongo_fixture):
    tournament = TournamentFactory()
    _run_import(mongo_fixture, tournament.slug)

    line_league = League.objects.get(tournament=tournament, name="Rescue Line")
    maze_league = League.objects.get(tournament=tournament, name="Rescue Maze")
    assert line_league.league_type == League.Type.RESCUE
    assert line_league.abbrev == "LINE"
    assert line_league.rescue_subleague == League.RescueSubleague.LINE
    assert maze_league.rescue_subleague == League.RescueSubleague.MAZE

    line_stage = Stage.objects.get(league=line_league, name="Main competition")
    maze_stage = Stage.objects.get(league=maze_league, name="Main competition")
    assert line_stage.stage_type == "line"
    assert maze_stage.stage_type == "maze"

    assert RescueRankingConfig.objects.get(stage=line_stage).best_n == 5
    assert RescueRankingConfig.objects.get(stage=line_stage).disclose is True

    assert Team.objects.filter(league=line_league).count() == 2
    line_alpha = Team.objects.get(league=line_league, name="Line Alpha")
    assert line_alpha.country == "DE"
    assert line_alpha.external_ref["cms_team_code"] == "LA1"

    assert RescueRound.objects.filter(tournament=tournament, name="R1").exists()
    assert RescueField.objects.filter(tournament=tournament, name="Field A").exists()

    line_map = RescueMap.objects.get(stage=line_stage, name="Line Map 1")
    assert line_map.width == 4
    assert line_map.live_victims == 2

    maze_map = RescueMap.objects.get(stage=maze_stage, name="Maze Map 1")
    assert maze_map.duration_seconds == 480

    line_run = RescueRun.objects.get(map=line_map, team=line_alpha)
    assert line_run.score == 220
    assert line_run.time_seconds == 4 * 60 + 30

    maze_run = RescueRun.objects.get(map=maze_map)
    assert maze_run.score == 150
    # mazeRun has no raw_score field in the source -- falls back to score.
    assert maze_run.raw_score == 150


def test_import_is_idempotent(mongo_fixture):
    tournament = TournamentFactory()
    _run_import(mongo_fixture, tournament.slug)
    _run_import(mongo_fixture, tournament.slug)

    assert League.objects.filter(tournament=tournament).count() == 2
    assert Team.objects.filter(league__tournament=tournament).count() == 3
    assert RescueMap.objects.filter(stage__league__tournament=tournament).count() == 2
    # 2 resolvable runs (1 line + 1 maze); the dangling-team-reference run
    # is never created regardless of how many times this runs.
    assert RescueRun.objects.filter(stage__league__tournament=tournament).count() == 2


def test_dry_run_creates_nothing(mongo_fixture):
    tournament = TournamentFactory()
    _run_import(mongo_fixture, tournament.slug, dry_run=True)

    assert not League.objects.filter(tournament=tournament).exists()
    assert not Team.objects.filter(league__tournament=tournament).exists()
    assert not RescueMap.objects.filter(stage__league__tournament=tournament).exists()


def test_unresolvable_team_reference_skipped_not_crashed_by_default(mongo_fixture):
    tournament = TournamentFactory()
    _run_import(mongo_fixture, tournament.slug)  # must not raise

    line_league = League.objects.get(tournament=tournament, name="Rescue Line")
    line_map = RescueMap.objects.get(stage__league=line_league, name="Line Map 1")
    # Only the resolvable run (score=220) was created; the dangling-team
    # run (score=10) was skipped and reported, not silently dropped.
    assert RescueRun.objects.filter(map=line_map).count() == 1
    assert RescueRun.objects.filter(map=line_map).first().score == 220


def test_strict_mode_aborts_on_unresolvable_reference(mongo_fixture):
    tournament = TournamentFactory()
    with pytest.raises(CommandError):
        _run_import(mongo_fixture, tournament.slug, strict=True)

    # Whole import rolled back inside the same transaction.atomic() --
    # nothing partially committed.
    assert not League.objects.filter(tournament=tournament).exists()


def test_unknown_tournament_slug_raises_command_error(mongo_fixture):
    with pytest.raises(CommandError):
        _run_import(mongo_fixture, "nonexistent-slug-xyz")


def test_invalid_competition_id_raises_command_error():
    tournament = TournamentFactory()
    client, _cid = _seed_client()
    with (
        patch("rescue.management.commands.import_cms.get_mongo_client", return_value=client),
        pytest.raises(CommandError),
    ):
        call_command(
            "import_cms",
            mongo_uri=MONGO_URI,
            competition_id="not-a-valid-objectid",
            tournament_slug=tournament.slug,
        )


def test_stamps_tournament_provenance(mongo_fixture):
    tournament = TournamentFactory()
    _run_import(mongo_fixture, tournament.slug)

    tournament.refresh_from_db()
    assert tournament.external_ref.get("cms_competition_id") == str(mongo_fixture)


def test_relinking_tournament_to_different_competition_rejected(mongo_fixture):
    """A Tournament already stamped with one Competition's provenance
    must refuse a second import that targets a *different* Competition
    id -- Tournament<->Competition provenance is one-to-one."""
    tournament = TournamentFactory()
    _run_import(mongo_fixture, tournament.slug)

    client, _first_id = _seed_client()
    other_competition_id = ObjectId()
    client.get_default_database().competitions.insert_one(
        {"_id": other_competition_id, "name": "A Different Competition", "leagues": []}
    )
    with (
        patch("rescue.management.commands.import_cms.get_mongo_client", return_value=client),
        pytest.raises(CommandError),
    ):
        _run_import(other_competition_id, tournament.slug)

    tournament.refresh_from_db()
    assert tournament.external_ref.get("cms_competition_id") == str(mongo_fixture)


def test_same_competition_can_be_reimported_into_a_different_tournament(mongo_fixture):
    """Unlike relinking to a *different* competition, importing the SAME
    competition into a second, never-before-linked Tournament is
    allowed -- the guard only protects one Tournament from being
    silently relinked, not one Competition from feeding multiple
    Tournaments (e.g. a re-run against a freshly created Tournament
    after a mistake)."""
    tournament_a = TournamentFactory()
    tournament_b = TournamentFactory()
    _run_import(mongo_fixture, tournament_a.slug)
    _run_import(mongo_fixture, tournament_b.slug)  # must not raise

    tournament_b.refresh_from_db()
    assert tournament_b.external_ref.get("cms_competition_id") == str(mongo_fixture)
