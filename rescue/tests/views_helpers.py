"""URLs, users and stages shared by the Rescue view tests."""

from django.contrib.messages import get_messages
from django.urls import reverse

from core.models import League
from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from rescue.constants import (
    RESCUE_APP_LABEL,
    RESCUE_STAGE_TYPE_LINE,
    RESCUE_STAGE_TYPE_MAZE,
    RESCUE_STAGE_TYPE_SIMULATION,
)
from rescue.tests.factories import RescueFieldFactory, RescueRunFactory
from tests.helpers import give_permission

JUDGE_URLS = {
    RESCUE_STAGE_TYPE_LINE: "rescue:stage_run_judge_line",
    RESCUE_STAGE_TYPE_MAZE: "rescue:stage_run_judge_maze",
    RESCUE_STAGE_TYPE_SIMULATION: "rescue:stage_run_judge_simulation",
}


def _judge_url(stage, run):
    """The judge screen of ``run`` for its stage's type."""
    return reverse(
        JUDGE_URLS[stage.stage_type],
        kwargs={
            "slug": stage.league.tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
            "run_pk": run.pk,
        },
    )


def _landing_url(tournament):
    return reverse("rescue:landing", kwargs={"slug": tournament.slug})


def _stage_url(tournament, league, stage):
    return reverse(
        "rescue:stage",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )


def _stage_create_url(tournament, league):
    return reverse("rescue:stage_create", kwargs={"slug": tournament.slug, "abbrev": league.abbrev})


def _maps_url(tournament, league, stage):
    return reverse(
        "rescue:stage_maps",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )


def _map_editor_url(tournament, league, stage, map_):
    return reverse(
        "rescue:stage_map_editor",
        kwargs={
            "slug": tournament.slug,
            "abbrev": league.abbrev,
            "pk": stage.pk,
            "map_pk": map_.pk,
        },
    )


def _map_export_url(tournament, league, stage, map_):
    return reverse(
        "rescue:stage_map_export",
        kwargs={
            "slug": tournament.slug,
            "abbrev": league.abbrev,
            "pk": stage.pk,
            "map_pk": map_.pk,
        },
    )


def _map_import_url(tournament, league, stage, map_):
    return reverse(
        "rescue:stage_map_import",
        kwargs={
            "slug": tournament.slug,
            "abbrev": league.abbrev,
            "pk": stage.pk,
            "map_pk": map_.pk,
        },
    )


def _runs_url(tournament, league, stage):
    return reverse(
        "rescue:stage_runs",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )


def _run_edit_url(tournament, league, stage, run):
    return reverse(
        "rescue:stage_run_edit",
        kwargs={
            "slug": tournament.slug,
            "abbrev": league.abbrev,
            "pk": stage.pk,
            "run_pk": run.pk,
        },
    )


def _member(tournament, role):
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=tournament, role=role)
    return user


def _staff(tournament, role):
    user = UserFactory()
    give_permission(user, tournament, role)
    return user


def _rescue_league(tournament, **overrides):
    data = {
        "tournament": tournament,
        "league_type": League.Type.RESCUE,
        "abbrev": "RSC",
    }
    data.update(overrides)
    return LeagueFactory(**data)


def _run_stage(tournament=None, stage_type=RESCUE_STAGE_TYPE_LINE, **overrides):
    league = overrides.pop("league", None) or _rescue_league(tournament or TournamentFactory())
    return StageFactory(
        league=league, league_app=RESCUE_APP_LABEL, stage_type=stage_type, **overrides
    )


def _cms_map_definition(**overrides):
    definition = {
        "tileSet": "line-2026",
        "name": "CMS Final",
        "width": 5,
        "length": 6,
        "height": 2,
        "duration": 300,
        "finished": True,
        "startTile": {"x": 0, "y": 0, "z": 0},
        "startTile2": {"x": 1, "y": 0, "z": 1},
        "tiles": {
            "0,0,0": {
                "x": 0,
                "y": 0,
                "z": 0,
                "rot": 90,
                "tileType": {
                    "_id": "straight",
                    "image": "straight.png",
                    "gaps": False,
                    "intersections": 0,
                    "seesaw": False,
                    "paths": [[0, 2]],
                },
                "items": {"obstacles": 1, "speedbumps": 0, "rampPoints": 2},
                "checkPoint": True,
                "levelUp": False,
                "levelDown": False,
                "index": [0],
                "next": ["1,0,0"],
                "evacEntrance": False,
                "evacExit": False,
            },
            "1,0,1": {
                "x": 1,
                "y": 0,
                "z": 1,
                "rot": 180,
                "tileType": {
                    "_id": "corner",
                    "image": "corner.png",
                    "gaps": True,
                    "intersections": 1,
                    "seesaw": False,
                    "paths": [[1, 2]],
                },
                "items": {"obstacles": 0, "speedbumps": 1, "rampPoints": 0},
                "checkPoint": False,
                "levelUp": True,
                "levelDown": False,
                "index": [1, 2],
                "next": [],
                "evacEntrance": True,
                "evacExit": True,
            },
        },
        "victims": {"live": 3, "dead": 2},
        "indexCount": 7,
        "EvacuationAreaLoPIndex": 4,
    }
    definition.update(overrides)
    return definition


def _edit_version(client, tournament, stage, run):
    """The version token the edit page hands out, as a browser would submit it."""
    resp = client.get(_run_edit_url(tournament, stage.league, stage, run))
    assert resp.status_code == 200
    return resp.context["run_version"]


def _run_edit_data(run, version, **overrides):
    data = {
        "field": run.field_id,
        "map": run.map_id,
        "status": run.status,
        "score": run.score,
        "time_seconds": run.time_seconds,
        "adjustment": run.adjustment,
        "normalization_group": "",
        "comment": "",
        "version": version,
    }
    data.update(overrides)
    return data


def _error_messages(resp):
    return [str(m) for m in get_messages(resp.wsgi_request) if m.level_tag == "error"]


def _map_with_two_checkpoints():
    """5 tiles on the path (index 0-4), checkpoints at index 1 and 4."""
    definition = _cms_map_definition(
        tiles={
            "0,0,0": {
                "x": 0,
                "y": 0,
                "z": 0,
                "rot": 0,
                "tileType": {
                    "_id": "t0",
                    "image": "t0.png",
                    "gaps": 0,
                    "intersections": 0,
                    "seesaw": 0,
                    "paths": [],
                },
                "items": {"obstacles": 0, "speedbumps": 0, "rampPoints": False},
                "checkPoint": False,
                "index": [0],
                "next": [],
                "next_dir": [],
            },
            "1,0,0": {
                "x": 1,
                "y": 0,
                "z": 0,
                "rot": 0,
                "tileType": {
                    "_id": "t1",
                    "image": "t1.png",
                    "gaps": 0,
                    "intersections": 0,
                    "seesaw": 0,
                    "paths": [],
                },
                "items": {"obstacles": 0, "speedbumps": 0, "rampPoints": False},
                "checkPoint": True,
                "index": [1],
                "next": [],
                "next_dir": [],
            },
            "2,0,0": {
                "x": 2,
                "y": 0,
                "z": 0,
                "rot": 0,
                "tileType": {
                    "_id": "t2",
                    "image": "t2.png",
                    "gaps": 0,
                    "intersections": 0,
                    "seesaw": 0,
                    "paths": [],
                },
                "items": {"obstacles": 0, "speedbumps": 0, "rampPoints": False},
                "checkPoint": False,
                "index": [2],
                "next": [],
                "next_dir": [],
            },
            "3,0,0": {
                "x": 3,
                "y": 0,
                "z": 0,
                "rot": 0,
                "tileType": {
                    "_id": "t3",
                    "image": "t3.png",
                    "gaps": 0,
                    "intersections": 0,
                    "seesaw": 0,
                    "paths": [],
                },
                "items": {"obstacles": 0, "speedbumps": 0, "rampPoints": False},
                "checkPoint": False,
                "index": [3],
                "next": [],
                "next_dir": [],
            },
            "4,0,0": {
                "x": 4,
                "y": 0,
                "z": 0,
                "rot": 0,
                "tileType": {
                    "_id": "t4",
                    "image": "t4.png",
                    "gaps": 0,
                    "intersections": 0,
                    "seesaw": 0,
                    "paths": [],
                },
                "items": {"obstacles": 0, "speedbumps": 0, "rampPoints": False},
                "checkPoint": True,
                "index": [4],
                "next": [],
                "next_dir": [],
            },
        },
        victims={"live": 0, "dead": 0},
        EvacuationAreaLoPIndex=1,
    )
    return definition


def _line_tile(x, index, *, checkpoint=False, intersections=0, ramp=False):
    return {
        "x": x,
        "y": 0,
        "z": 0,
        "rot": 0,
        "tileType": {
            "_id": f"t{x}",
            "image": f"t{x}.png",
            "gaps": 0,
            "intersections": intersections,
            "seesaw": 0,
            "paths": [],
        },
        "items": {"obstacles": 0, "speedbumps": 0, "rampPoints": ramp},
        "checkPoint": checkpoint,
        "index": index,
        "next": [],
        "next_dir": [],
    }


def _cms_maze_map_definition(**overrides):
    """A 2x2-tile maze: (1,1) is the checkpointed start, (3,1) carries a
    top-edge victim, (1,3) is black/impassable, connected to start via the
    open wall at (1,2); every other edge is walled."""

    definition = {
        "name": "Maze Final",
        "width": 2,
        "length": 2,
        "height": 1,
        "duration": 480,
        "finished": True,
        "leagueType": "standard",
        "startTile": {"x": 1, "y": 1, "z": 0},
        "cells": {
            "1,0,0": {"isWall": True},
            "0,1,0": {"isWall": True},
            "2,1,0": {"isWall": True},
            "3,0,0": {"isWall": True},
            "4,1,0": {"isWall": True},
            "3,2,0": {"isWall": True},
            "0,3,0": {"isWall": True},
            "2,3,0": {"isWall": True},
            "1,4,0": {"isWall": True},
            "4,3,0": {"isWall": True},
            "3,4,0": {"isWall": True},
            "1,1,0": {"tile": {"checkpoint": True}},
            "3,1,0": {"tile": {"victims": {"top": "phi"}}},
            "1,3,0": {"tile": {"black": True}},
            "3,3,0": {"tile": {}},
        },
    }
    definition.update(overrides)
    return definition


def _simulation_stage(tournament=None):
    tournament = tournament or TournamentFactory()
    league = _rescue_league(tournament)
    return StageFactory(
        league=league, league_app=RESCUE_APP_LABEL, stage_type=RESCUE_STAGE_TYPE_SIMULATION
    )


def _simulation_run(stage, **overrides):
    """Simulation runs never carry a map (MAP_STAGE_TYPES is Line/Maze only)."""
    field = RescueFieldFactory(tournament=stage.league.tournament)
    return RescueRunFactory(stage=stage, map=None, field=field, **overrides)
