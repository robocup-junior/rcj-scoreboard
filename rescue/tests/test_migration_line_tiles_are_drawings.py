"""``rescue.0006``: a Line tile that was a picture becomes a blank drawing, in the site library and in
a stage's own tiles (one Activity entry for the tournament); the migration goes back.

It runs with rows on PostgreSQL in real transactions (``transaction=True``), so the update and the
``ALTER TABLE`` after it meet as they do on a deploy."""

import pytest
from auditlog.models import LogEntry
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from core.tests.factories import TournamentFactory
from rescue.league_provisioning import provision_rescue_league
from rescue.maps.tile_library.library import content_hash
from rescue.models import RescueTileDesign
from rescue.tests.views_helpers import _rescue_league

pytestmark = pytest.mark.django_db(transaction=True)

BEFORE = [("rescue", "0005_stage_element_types")]
ACROSS = {"kind": "line", "colour": "#000000", "width": 15, "points": [[0, 150], [300, 150]]}


def migrate(targets):
    MigrationExecutor(connection).migrate(targets)
    return MigrationExecutor(connection).loader.project_state(targets).apps


def test_pictures_become_blank_drawings_and_it_goes_back():
    latest = [("rescue", MigrationExecutor(connection).loader.graph.leaf_nodes("rescue")[0][1])]
    tournament = TournamentFactory()
    league = _rescue_league(tournament, abbrev="RL")
    provision_rescue_league(league, "line")
    stage = league.stages.get(name="Main competition")
    try:
        old = migrate(BEFORE)
        Tile = old.get_model("rescue", "RescueTileDesign")
        RescueTileDesign.objects.filter(stage=stage).delete()
        site = Tile.objects.create(
            name="Pic",
            kind="picture",
            image="tile-58.png",
            paths={"left": "right"},
            bundled_id="x",
            bundled_version=1,
            bundled_hash="old",
        )
        Tile.objects.create(name="Drawn", kind="drawing", shapes=[ACROSS])
        Tile.objects.create(
            name="Pic",
            kind="picture",
            image="tile-58.png",
            stage_id=stage.pk,
            source_id=site.pk,
            source_hash="old",
        )
        Tile.objects.create(name="Drawn", kind="drawing", shapes=[ACROSS], stage_id=stage.pk)

        migrate(latest)
        for where in ({"stage": None}, {"stage": stage}):
            rows = {t.name: t for t in RescueTileDesign.objects.filter(**where)}
            assert (rows["Pic"].kind, rows["Pic"].shapes, rows["Pic"].edges) == ("drawing", [], [])
            assert rows["Drawn"].shapes == [ACROSS]
        blank = content_hash(
            {"name": "Pic", "kind": "drawing", "role": "normal", "shapes": [], "links": []}
        )
        library_pic = RescueTileDesign.objects.get(stage=None, name="Pic")
        assert not library_pic.builtin  # no longer shipped: the admin can delete it
        assert library_pic.bundled_hash == "" and library_pic.bundled_version == 0
        assert RescueTileDesign.objects.get(stage=stage, name="Pic").source_hash == blank
        entry = LogEntry.objects.get(
            additional_data__migration="rescue.0006_line_tiles_are_drawings"
        )
        assert entry.additional_data["tournament_id"] == tournament.pk
        assert entry.changes["Line tiles"][1].startswith("1 picture tile ")

        old = migrate(BEFORE)  # back: the field returns, the tiles stay blank drawings
        assert {
            t.name: (t.kind, t.image)
            for t in old.get_model("rescue", "RescueTileDesign").objects.all()
        }["Pic"] == ("drawing", "")
    finally:
        migrate(latest)
