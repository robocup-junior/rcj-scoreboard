"""Every Line tile is a drawing (Shape 48): the picture kind and its ``image`` file name are gone.

A tile that was a picture becomes a drawing with no shapes: it shows blank and can be redrawn, in the
site library and in every stage's own copies. The tile PNGs are deleted with this change, so nothing
could draw a picture any more. A saved map or a map file that holds a picture design reads it the
same way (``rescue.maps.format``), so none of them needs a rewrite here. Each tournament that had
picture tiles in a stage gets one Activity entry.

Reversible: the field and the choice come back; the tiles stay blank drawings (their pictures are
not kept, and the old code reads a drawing with no shapes without a problem). A former bundled
picture (tile-58, which the bundle no longer ships) stops being a bundled tile.
"""

import hashlib
import json

from django.db import migrations, models

from core.activity.migration_audit import summary

MIGRATION = "rescue.0006_line_tiles_are_drawings"


def blank_hash(row) -> str:
    """The content hash of ``row`` as a blank drawing: what ``rescue.maps.tile_library.library.
    content_hash`` gives as of writing (the fields it hashes, with the two it once hashed as
    constants), inlined so a later change to it cannot change this migration."""
    content = {
        "name": row.name,
        "kind": "drawing",
        "role": row.role,
        "shapes": [],
        "links": row.links,
        "image": "",
        "paths": {},
    }
    return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()


def blank_the_pictures(apps, schema_editor):
    Tile = apps.get_model("rescue", "RescueTileDesign")
    Stage = apps.get_model("core", "Stage")
    pictures = Tile.objects.filter(kind="picture")
    ids = list(pictures.values_list("pk", flat=True))
    per_stage: dict[int, int] = {}
    for stage_id in pictures.filter(stage__isnull=False).values_list("stage_id", flat=True):
        per_stage[stage_id] = per_stage.get(stage_id, 0) + 1
    pictures.update(kind="drawing", image="", shapes=[], edges=[], paths={})
    # A bundled picture is not in the bundle any more: its row is the admin's own tile now (it can be
    # deleted), and the hash its stage copies hold is the blank tile's, so they are not "newer".
    for row in Tile.objects.filter(pk__in=ids):
        Tile.objects.filter(source_id=row.pk).update(source_hash=blank_hash(row))
    Tile.objects.filter(pk__in=ids).update(bundled_id="", bundled_version=0, bundled_hash="")
    per_tournament: dict[int, int] = {}
    for stage in Stage.objects.filter(pk__in=per_stage).select_related("league"):
        tournament_id = stage.league.tournament_id
        per_tournament[tournament_id] = per_tournament.get(tournament_id, 0) + per_stage[stage.pk]
    if schema_editor.connection.vendor == "postgresql":
        # Postgres refuses the next ALTER TABLE while foreign key checks of these rows are queued.
        schema_editor.execute("SET CONSTRAINTS ALL IMMEDIATE")
    for tournament_id, count in per_tournament.items():
        summary(
            apps,
            tournament_id=tournament_id,
            changes={
                "Line tiles": [
                    "",
                    f"{count} picture tile{'s' if count != 1 else ''} became blank drawings",
                ]
            },
            note="Line tiles are all drawings now: a tile that was a picture shows blank and can "
            "be redrawn on the Tile set tab.",
            migration=MIGRATION,
        )


def keep_them_blank(apps, schema_editor):
    """The pictures are not kept: reversing leaves the blank drawings as they are."""


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0004_displays_public_tick"),
        ("rescue", "0005_stage_element_types"),
    ]

    operations = [
        migrations.RunPython(blank_the_pictures, keep_them_blank),
        migrations.RemoveField(model_name="rescuetiledesign", name="image"),
        migrations.AlterField(
            model_name="rescuetiledesign",
            name="kind",
            field=models.CharField(choices=[("drawing", "Drawing")], max_length=10),
        ),
    ]
