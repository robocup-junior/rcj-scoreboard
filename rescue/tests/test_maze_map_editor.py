"""The Rescue Maze map editor: the old editor's JSON through the bridge to the map document
(``rescue.maps.legacy_editor``, kept for the old judge screens), the editor's save route and the map
export and import.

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


@pytest.mark.sweep
def test_the_editor_stores_the_posted_document_with_the_form_fields_on_top(client, world):
    tournament, stage, map_ = new_map(world, name="Old Name")
    columns = (map_.live_victims, map_.dead_victims)
    document = {**maze_document(placed=[("phi", 1, 0, 0, "north")]), "name": "The document's"}
    resp = post_editor(
        client, tournament, stage, map_, document, name="Form name", league_type="entry"
    )
    assert resp.status_code in (302, 303)
    map_.refresh_from_db()
    # The row's size follows the document (the builder has no size fields); finished is not the builder's.
    assert (map_.name, map_.width, map_.length, map_.height) == ("Form name", 3, 1, 1)
    assert map_.is_finished is False
    stored = map_.definition
    assert (stored["name"], stored["league_type"]) == ("Form name", "entry")
    assert [e["id"] for e in stored["elements"]] == ["start@0,0,0#0", "phi@1,0,0#north"]
    assert (map_.live_victims, map_.dead_victims) == columns  # Line-only columns stay as they were


@pytest.mark.sweep
def test_nothing_but_the_document_itself_blocks_a_save(client, world):
    """A victim on a black tile is a Must fix check on the page, not a save error."""
    tournament, stage, map_ = new_map(world)
    document = maze_document(placed=[("black", 1, 0, 0), ("phi", 1, 0, 0, "north")])
    assert post_editor(client, tournament, stage, map_, document).status_code in (302, 303)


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
