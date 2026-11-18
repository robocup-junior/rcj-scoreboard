"""Tests for the `import_cms` management command
(rescue/management/commands/import_cms.py) against a `mongomock`
in-memory Mongo instance seeded with fixtures matching the real CMS
schemas (rcj-rescue-cms-1/models/competition.js, lineMap.js, mazeMap.js,
lineRun.js/mazeRun.js) -- no live Mongo source is available in this
environment, so `mongomock` stands in via a monkeypatch of
`get_mongo_client`, exactly as the command's docstring anticipates.
"""

from io import StringIO
from unittest.mock import patch

import mongomock
import pytest
from bson import ObjectId
from django.core.management import call_command
from django.core.management.base import CommandError

from core.models import Field, League, Stage, Team
from core.tests.factories import LeagueFactory, TournamentFactory
from rescue.league_provisioning import provision_rescue_league
from rescue.models import (
    RescueLeagueConfig,
    RescueMap,
    RescueRankingConfig,
    RescueRound,
    RescueRun,
)

pytestmark = pytest.mark.django_db

MONGO_URI = "mongodb://localhost/rcj_rescue_test"
GAP_TILE_TYPE_ID = ObjectId()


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
    db.tiletypes.insert_many(
        [
            {
                "_id": GAP_TILE_TYPE_ID,
                "image": "tile-gap.png",
                "gaps": 1,
                "intersections": 2,
                "seesaw": 1,
                "paths": {"top": "bottom", "bottom": "top"},
            },
            {"_id": ObjectId(), "image": "tile-0.png", "gaps": 0, "intersections": 0, "seesaw": 0},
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
            "tiles": [
                {"x": 1, "y": 2, "z": 0, "tileType": GAP_TILE_TYPE_ID, "rot": 90},
            ],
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
    assert line_league.rescue_config.subleague == RescueLeagueConfig.Subleague.LINE
    assert maze_league.rescue_config.subleague == RescueLeagueConfig.Subleague.MAZE
    # Same provisioning as a hand-created league: Technical Challenge too.
    assert Stage.objects.filter(league=line_league, stage_type="technical_challenge").exists()

    line_stage = Stage.objects.get(league=line_league, name="Main competition")
    maze_stage = Stage.objects.get(league=maze_league, name="Main competition")
    assert line_stage.stage_type == "line"
    assert maze_stage.stage_type == "maze"

    assert RescueRankingConfig.objects.get(stage=line_stage).best_n == 5
    assert RescueRankingConfig.objects.get(stage=line_stage).disclose is True
    assert RescueRankingConfig.objects.get(stage=line_stage).count_mode == "sum"

    assert Team.objects.filter(league=line_league).count() == 2
    line_alpha = Team.objects.get(league=line_league, name="Line Alpha")
    assert line_alpha.regions == ["germany"]
    assert line_alpha.external_ref["cms_team_code"] == "LA1"

    assert RescueRound.objects.filter(tournament=tournament, name="R1").exists()
    assert Field.objects.filter(tournament=tournament, name="Field A", group="rescue").exists()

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


def test_archived_tournament_is_not_imported_into(mongo_fixture, tmp_path):
    from core.tests.test_archive_lock import Snapshot

    tournament = TournamentFactory(is_archived=True)
    snapshot = Snapshot(tmp_path)
    with pytest.raises(CommandError, match="archived"):
        _run_import(mongo_fixture, tournament.slug)
    assert snapshot.changes() == []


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


@pytest.fixture
def mongo_db():
    """Like ``mongo_fixture`` but also yields the mongomock db so a test
    can add/change source documents between imports."""
    client, competition_id = _seed_client()
    with patch("rescue.management.commands.import_cms.get_mongo_client", return_value=client):
        yield client.get_default_database(), competition_id


def _add_second_line_run_on_same_slot(db, competition_id, *, score):
    """A Line Beta run on the very same round/field/map as the fixture's
    Line Alpha run -- the normal shape of a CMS schedule."""
    existing = db.lineruns.find_one({"competition": competition_id, "score": 220})
    beta = db.teams.find_one({"competition": competition_id, "name": "Line Beta"})
    run_id = ObjectId()
    db.lineruns.insert_one(
        {
            "_id": run_id,
            "competition": competition_id,
            "round": existing["round"],
            "field": existing["field"],
            "map": existing["map"],
            "team": beta["_id"],
            "score": score,
            "time": {"minutes": 2, "seconds": 0},
            "status": 3,
            "adjustment": 0,
        }
    )
    return run_id


def test_runs_sharing_round_field_map_are_imported_separately(mongo_db):
    db, competition_id = mongo_db
    _add_second_line_run_on_same_slot(db, competition_id, score=180)
    tournament = TournamentFactory()
    _run_import(competition_id, tournament.slug)

    line_map = RescueMap.objects.get(stage__league__tournament=tournament, name="Line Map 1")
    scores = {run.team.name: run.score for run in RescueRun.objects.filter(map=line_map)}
    assert scores == {"Line Alpha": 220, "Line Beta": 180}


def test_reimport_updates_the_same_run_without_duplicating(mongo_db):
    db, competition_id = mongo_db
    beta_run_id = _add_second_line_run_on_same_slot(db, competition_id, score=180)
    tournament = TournamentFactory()
    _run_import(competition_id, tournament.slug)
    run = RescueRun.objects.get(external_ref__cms_run_id=str(beta_run_id))

    db.lineruns.update_one({"_id": beta_run_id}, {"$set": {"score": 195}})
    _run_import(competition_id, tournament.slug)

    line_map = RescueMap.objects.get(stage__league__tournament=tournament, name="Line Map 1")
    assert RescueRun.objects.filter(map=line_map).count() == 2
    run.refresh_from_db()
    assert run.score == 195
    assert run.team.name == "Line Beta"


def test_imported_run_with_a_result_but_unstarted_status_is_ranked(mongo_db):
    db, competition_id = mongo_db
    run_id = _add_second_line_run_on_same_slot(db, competition_id, score=180)
    db.lineruns.update_one({"_id": run_id}, {"$set": {"status": 0, "started": False}})
    tournament = TournamentFactory()
    _run_import(competition_id, tournament.slug)

    run = RescueRun.objects.get(external_ref__cms_run_id=str(run_id))
    assert run.status == RescueRun.Status.SCORED


def test_existing_soccer_league_with_same_name_is_not_converted(mongo_fixture):
    tournament = TournamentFactory()
    soccer = LeagueFactory(tournament=tournament, name="Rescue Line", abbrev="RL")
    soccer_stage = Stage.objects.create(
        league=soccer,
        name="Main competition",
        order=1,
        league_app="soccer",
        stage_type="round_robin",
    )
    _run_import(mongo_fixture, tournament.slug)  # non-strict: reported, not raised

    soccer.refresh_from_db()
    soccer_stage.refresh_from_db()
    assert soccer.league_type == League.Type.SOCCER
    assert soccer.abbrev == "RL"
    assert not RescueLeagueConfig.objects.filter(league=soccer).exists()
    assert (soccer_stage.league_app, soccer_stage.stage_type) == ("soccer", "round_robin")
    assert not Team.objects.filter(league=soccer).exists()
    # The other league still imports.
    assert Team.objects.filter(league__tournament=tournament, league__name="Rescue Maze").exists()


def test_existing_rescue_league_of_other_subleague_is_refused(mongo_fixture):
    tournament = TournamentFactory()
    league = LeagueFactory(
        tournament=tournament, name="Rescue Line", abbrev="RL", league_type=League.Type.RESCUE
    )
    provision_rescue_league(league, RescueLeagueConfig.Subleague.LINE_ENTRY)
    _run_import(mongo_fixture, tournament.slug)

    league.refresh_from_db()
    assert league.rescue_config.subleague == RescueLeagueConfig.Subleague.LINE_ENTRY
    assert not Team.objects.filter(league=league).exists()


def test_existing_matching_rescue_league_is_reused_unchanged(mongo_fixture):
    tournament = TournamentFactory()
    league = LeagueFactory(
        tournament=tournament, name="Rescue Line", abbrev="RL", league_type=League.Type.RESCUE
    )
    provision_rescue_league(league, RescueLeagueConfig.Subleague.LINE)
    _run_import(mongo_fixture, tournament.slug)

    league.refresh_from_db()
    assert league.abbrev == "RL"
    assert Team.objects.filter(league=league).count() == 2
    assert RescueRun.objects.filter(stage__league=league).count() == 1


def test_duplicate_team_name_is_skipped_without_aborting(mongo_db):
    db, competition_id = mongo_db
    db.teams.insert_one(
        {
            "_id": ObjectId(),
            "competition": competition_id,
            "league": "Line",
            "name": "Line Alpha",  # same name, different CMS team
            "country": "FR",
        }
    )
    tournament = TournamentFactory()
    _run_import(competition_id, tournament.slug)  # must not raise

    line_teams = Team.objects.filter(league__tournament=tournament, league__name="Rescue Line")
    assert sorted(line_teams.values_list("name", flat=True)) == ["Line Alpha", "Line Beta"]
    # Later steps still ran in the same transaction.
    assert RescueRun.objects.filter(stage__league__tournament=tournament).count() == 2


def test_duplicate_team_name_aborts_in_strict_mode(mongo_db):
    db, competition_id = mongo_db
    db.lineruns.delete_many({"score": 10})  # drop the dangling-team run
    db.teams.insert_one(
        {"_id": ObjectId(), "competition": competition_id, "league": "Line", "name": "Line Alpha"}
    )
    tournament = TournamentFactory()
    with pytest.raises(CommandError):
        _run_import(competition_id, tournament.slug, strict=True)
    assert not League.objects.filter(tournament=tournament).exists()


def test_reimport_merges_team_external_ref(mongo_db):
    db, competition_id = mongo_db
    tournament = TournamentFactory()
    _run_import(competition_id, tournament.slug)
    alpha = Team.objects.get(league__tournament=tournament, name="Line Alpha")
    alpha.external_ref = {**alpha.external_ref, "other_sync_id": "X1"}
    alpha.save(update_fields=["external_ref"])

    db.teams.update_one({"name": "Line Alpha"}, {"$unset": {"teamCode": ""}})
    _run_import(competition_id, tournament.slug)

    alpha.refresh_from_db()
    assert alpha.external_ref["other_sync_id"] == "X1"
    assert alpha.external_ref["cms_competition_id"] == str(competition_id)
    assert "cms_team_code" not in alpha.external_ref


def test_line_tile_type_resolved_from_cms_tiletypes(mongo_fixture):
    tournament = TournamentFactory()
    _run_import(mongo_fixture, tournament.slug)

    line_map = RescueMap.objects.get(stage__league__tournament=tournament, name="Line Map 1")
    tile_type = line_map.definition["tiles"]["1,2,0"]["tileType"]
    assert tile_type["_id"] == str(GAP_TILE_TYPE_ID)
    assert tile_type["image"] == "tile-gap.png"
    assert (tile_type["gaps"], tile_type["intersections"], tile_type["seesaw"]) == (1, 2, 1)
    assert tile_type["paths"] == {"top": "bottom", "bottom": "top"}


def test_unresolvable_tile_type_is_reported(mongo_db):
    db, competition_id = mongo_db
    missing = ObjectId()
    db.linemaps.update_one(
        {"competition": competition_id},
        {"$push": {"tiles": {"x": 0, "y": 0, "z": 0, "tileType": missing, "rot": 0}}},
    )
    tournament = TournamentFactory()
    out = StringIO()
    call_command(
        "import_cms",
        mongo_uri=MONGO_URI,
        competition_id=str(competition_id),
        tournament_slug=tournament.slug,
        stdout=out,
    )
    assert str(missing) in out.getvalue()
    # The map itself is still imported; the resolvable tile keeps its type.
    line_map = RescueMap.objects.get(stage__league__tournament=tournament, name="Line Map 1")
    assert line_map.definition["tiles"]["1,2,0"]["tileType"]["gaps"] == 1

    with pytest.raises(CommandError, match=str(missing)):
        _run_import(competition_id, TournamentFactory().slug, strict=True)


@pytest.mark.parametrize("group", ["soccer", "room"])
def test_a_cms_field_named_like_another_groups_location_stops_the_import(mongo_fixture, group):
    tournament = TournamentFactory()
    taken = Field.objects.create(
        tournament=tournament, name="Field A", short_name="FA", group=group
    )

    with pytest.raises(CommandError, match="Field A"):
        _run_import(mongo_fixture, tournament.slug)

    assert list(Field.objects.filter(tournament=tournament)) == [taken]
    assert not RescueRun.objects.filter(field=taken).exists()


def test_a_cms_field_reuses_the_rescue_field_of_the_same_name(mongo_fixture):
    tournament = TournamentFactory()
    mine = Field.objects.create(
        tournament=tournament, name="Field A", short_name="FA", group="rescue"
    )

    _run_import(mongo_fixture, tournament.slug)

    assert list(Field.objects.filter(tournament=tournament)) == [mine]
    assert RescueRun.objects.filter(field=mine).count() == 2
