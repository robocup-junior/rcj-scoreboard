"""Helpers shared between tests, moved out of ``test_maze_map_editor``
(``_cms_maze_map_definition`` lives in ``views_helpers``)."""

import json

from rescue.constants import RESCUE_STAGE_TYPE_MAZE
from rescue.tests.views_helpers import _run_stage


def _maze_stage(tournament=None):
    return _run_stage(tournament, stage_type=RESCUE_STAGE_TYPE_MAZE)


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
