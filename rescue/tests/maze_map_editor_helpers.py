"""Helpers shared between tests, moved out of ``test_maze_map_editor``
(``_cms_maze_map_definition`` lives in ``views_helpers``)."""

import json

from rescue.constants import RESCUE_STAGE_TYPE_MAZE
from rescue.elements.seeds import seed_types
from rescue.maps import format as map_format
from rescue.rules import library
from rescue.rules.models import RescueStageRules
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
        "is_finished": "on" if definition["finished"] else "",
        "league_type": definition["leagueType"],
        "definition_json": json.dumps(definition),
    }
    data.update(overrides)
    return data


def maze_document(*, size=(3, 1, 1), start=(0, 0, 0), walls=(), placed=(), tiles=(), **extra):
    """A Maze map document (``rcj-rescue-map``) with every tile open to its neighbours. It embeds the
    library's seed types of the Maze league.

    ``walls``: ``(x, y, z, "north" | "west")``; ``placed``: ``(type, x, y, z[, wall[, attrs]])``;
    ``tiles``: ``(x, y, z, floor)`` floor changes; ``start``: ``(x, y, z)`` of the Start element
    (None: no start on the map)."""
    elements = []
    if start:
        placed = [("start", *start), *placed]
    for type_, x, y, z, *more in placed:
        wall, attrs, *_ = [*more, None, None]
        elements.append(
            {
                "id": f"{type_}@{x},{y},{z}#{wall or 0}",
                "type": type_,
                "tile": [x, y, z],
                **({"wall": wall} if wall else {}),
                "attrs": attrs or {},
            }
        )
    for x, y, z, floor in tiles:
        elements.append(
            {
                "id": f"floor_change@{x},{y},{z}#0",
                "type": "floor_change",
                "tile": [x, y, z],
                "attrs": {"to": floor},
            }
        )
    return map_format.read(
        {
            "format": map_format.FORMAT,
            "version": map_format.VERSION,
            "league": "maze",
            "name": "Maze Final",
            "finished": True,
            "size": dict(zip(("width", "length", "floors"), size, strict=True)),
            "types": list(seed_types("maze").values()),
            "walls": [dict(zip(("x", "y", "z", "side"), w, strict=True)) for w in walls],
            "elements": elements,
            **extra,
        }
    )


def _document_post_data(document, **overrides):
    """What the Maze builder posts: the form fields beside the whole document."""
    data = {
        "action": "save",
        "name": document["name"],
        "width": document["size"]["width"],
        "length": document["size"]["length"],
        "height": document["size"]["floors"],
        "is_finished": "on" if document["finished"] else "",
        "league_type": document.get("league_type", "standard"),
        "definition_json": json.dumps(document),
    }
    data.update(overrides)
    return data


def use_rule_set(stage, name):
    """Link the bundled rule set ``name`` to ``stage``; returns it."""
    library.load_bundled()
    copy = library.copy_to_tournament(
        [library.library_rows().get(name=name)], stage.league.tournament
    )[0]
    RescueStageRules.objects.update_or_create(stage=stage, defaults={"rule_set": copy})
    return copy
