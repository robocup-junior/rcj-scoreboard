"""Helpers shared between tests, moved out of ``test_maze_map_editor``."""

import json

from rescue.constants import RESCUE_STAGE_TYPE_MAZE
from rescue.tests.views_helpers import _run_stage


def _maze_stage(tournament=None):
    return _run_stage(tournament, stage_type=RESCUE_STAGE_TYPE_MAZE)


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
            "3,1,0": {"tile": {"victims": {"top": "PHI"}}},
            "1,3,0": {"tile": {"black": True}},
            "3,3,0": {"tile": {}},
        },
    }
    definition.update(overrides)
    return definition


def _editor_post_data(definition, **overrides):
    data = {
        "action": "save",
        "name": definition["name"],
        "width": definition["width"],
        "length": definition["length"],
        "height": definition["height"],
        "duration_seconds": definition["duration"],
        "is_finished": "on" if definition["finished"] else "",
        "league_type": definition["leagueType"],
        "definition_json": json.dumps(definition),
    }
    data.update(overrides)
    return data
