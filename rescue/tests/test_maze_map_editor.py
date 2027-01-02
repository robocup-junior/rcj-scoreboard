"""The Rescue Maze map editor: the editor's save route and the map export and import.

Reuses the URL/fixture helpers from ``views_helpers`` rather than duplicating them -- the Maze
editor shares every route with the Line editor and only diverges in form class, template, and JSON
contract (see ``RescueMapEditorView`` dispatch in ``rescue/views/maps.py``). Deleted with the old
editors; the document's own rules are tested in ``test_map_format.py``.
"""

import pytest

from core.models import TournamentMembership
from core.tests.factories import TournamentFactory
from rescue.tests.factories import RescueMazeMapFactory
from rescue.tests.maze_map_editor_helpers import (
    _document_post_data,
    _maze_stage,
    maze_document,
)
from rescue.tests.views_helpers import (
    _map_editor_url,
    _member,
)
from tests.world import module_world

pytestmark = pytest.mark.django_db


def build_world():
    """A tournament with a stage, built once for the module."""
    tournament = TournamentFactory(is_public=False)
    return tournament, _maze_stage(tournament)


world = module_world(build_world)


# ---------------------------------------------------------------------------
# The bridge: map document -> editor JSON
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Editor POST: the map document
# ---------------------------------------------------------------------------


def post_editor(client, tournament, stage, map_, document, **overrides):
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))
    return client.post(
        _map_editor_url(tournament, stage.league, stage, map_),
        _document_post_data(document, **overrides),
    )


def new_map(world, **kwargs):
    tournament, stage = world
    return tournament, stage, RescueMazeMapFactory(stage=stage, **kwargs)


@pytest.mark.parametrize(
    ("document", "sentence"),
    [
        (maze_document(start=None), "Set a starting tile before saving."),
        (
            {**maze_document(), "elements": [{"id": "a", "type": "phi", "tile": [9, 0, 0]}]},
            "x must be a whole number from 0 to 2.",
        ),
    ],
    ids=["no start", "off the map"],
)
def test_a_document_the_map_cannot_hold_is_refused_and_nothing_is_stored(
    client, document, sentence, world
):
    tournament, stage, map_ = new_map(world, name="Kept")
    resp = post_editor(client, tournament, stage, map_, document, name="Changed")
    assert resp.status_code == 400
    assert sentence in resp.content.decode().replace("&#x27;", "'")
    map_.refresh_from_db()
    assert map_.name == "Kept"


# ---------------------------------------------------------------------------
# Export / Import
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Model-level validation still governs Maze stages
# ---------------------------------------------------------------------------
