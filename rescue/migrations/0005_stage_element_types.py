import hashlib
import json
import re

import django.db.models.deletion
from django.db import migrations, models

from core.activity.migration_audit import summary

LEAGUES = ("line", "maze")
MIGRATION = "rescue.0005_stage_element_types"


def content_hash(doc: dict) -> str:
    """``rescue.elements.schema.content_hash`` as of writing, frozen here: stored documents are
    already canonical, so no schema check is needed (a test holds the two equal)."""
    body = {k: v for k, v in doc.items() if k not in ("source", "hash")}
    return hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()[:16]


def _repointed(maps, changed_ids: dict[str, str], prefix_from: str, prefix_to: str) -> None:
    """Rewrite the ``source`` of the embedded types of ``maps`` (``prefix_from:<pk>`` to
    ``prefix_to:<changed_ids[pk]>``); a source with no entry stays as it is."""
    for map_row in maps:
        types = map_row.definition.get("types") if isinstance(map_row.definition, dict) else None
        touched = False
        for t in types if isinstance(types, list) else []:
            kind, _, pk = (t.get("source") or "").partition(":") if isinstance(t, dict) else ("", "", "")
            if kind == prefix_from and pk in changed_ids:
                t["source"] = f"{prefix_to}:{changed_ids[pk]}"
                touched = True
        if touched:
            map_row.save(update_fields=["definition"])


def to_stages(apps, schema_editor):
    """Every Line or Maze stage gets its own copy of its tournament's element types of its league
    (the library's, when the tournament had none); each map's embedded types that name a
    tournament row name the stage's copy instead. The tournament's rows are then removed."""
    Type = apps.get_model("rescue", "RescueElementType")
    Stage = apps.get_model("core", "Stage")
    RescueMap = apps.get_model("rescue", "RescueMap")
    library = {
        league: list(Type.objects.filter(tournament=None, stage=None, league=league).order_by("id"))
        for league in LEAGUES
    }
    old: dict[tuple, list] = {}
    for row in Type.objects.filter(tournament__isnull=False).select_related("source").order_by("id"):
        old.setdefault((row.tournament_id, row.league), []).append(row)
    made: dict[int, list[int]] = {}  # tournament id -> [copies, stages]
    stages = Stage.objects.filter(league_app="rescue", stage_type__in=LEAGUES).select_related(
        "league"
    )
    for stage in stages.order_by("id"):
        tournament_id = stage.league.tournament_id
        sources = old.get((tournament_id, stage.stage_type)) or library[stage.stage_type]
        new = []
        copied = set()  # a second copy of one library type (made with Copy) is a type of its own
        for row in sources:
            site = row if row.tournament_id is None else row.source
            if site is not None and site.pk in copied:
                site = None
            elif site is not None:
                copied.add(site.pk)
            # a copy keeps its own id, and takes "<name> (2)" when its group had the name
            made_free = site is not None and re.fullmatch(
                re.escape(site.name) + r" \(\d+\)", row.name
            )
            same = site is not None and row.document == {
                **site.document,
                "id": row.document["id"],
                "name": row.name if made_free else site.name,
            }
            new.append(
                Type(
                    stage=stage,
                    source=site,
                    league=row.league,
                    group=row.group,
                    name=row.name,
                    document=row.document,
                    # "": a copy that differs from its row reads as older than the library
                    source_hash=content_hash(site.document) if same else "",
                    edited=site is not None and not same,
                )
            )
        Type.objects.bulk_create(new)
        _repointed(
            RescueMap.objects.filter(stage=stage),
            {
                str(row.pk): str(copy.pk)
                for row, copy in zip(sources, new, strict=True)
                if row.tournament_id is not None
            },
            "tournament",
            "stage",
        )
        count = made.setdefault(tournament_id, [0, 0])
        count[0] += len(new)
        count[1] += 1
    Type.objects.filter(tournament__isnull=False).delete()
    # The rows above and their foreign keys are checked now: the schema steps after this one may
    # not run with checks still queued (PostgreSQL).
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute("SET CONSTRAINTS ALL IMMEDIATE")
    for tournament_id, (copies, stage_count) in made.items():
        if copies:
            summary(
                apps,
                tournament_id=tournament_id,
                changes={"element types": [None, f"{copies} copies in {stage_count} stages"]},
                note="Each Line and Maze stage got its own copies of the tournament's element types.",
                migration=MIGRATION,
            )


def to_tournaments(apps, schema_editor):
    """Back to one set per tournament and league: the rows of the stage with the lowest id are kept
    (a type another stage has under the same group and name is the same row), the rest removed."""
    Type = apps.get_model("rescue", "RescueElementType")
    RescueMap = apps.get_model("rescue", "RescueMap")
    kept: dict[tuple, int] = {}
    mapping: dict[str, str] = {}
    doomed = []
    for row in Type.objects.filter(stage__isnull=False).select_related("stage__league").order_by(
        "stage_id", "id"
    ):
        tournament_id = row.stage.league.tournament_id
        key = (tournament_id, row.league, row.group, row.name)
        if key in kept:
            mapping[str(row.pk)] = str(kept[key])
            doomed.append(row.pk)
            continue
        kept[key] = mapping[str(row.pk)] = row.pk
        row.tournament_id, row.stage = tournament_id, None
        row.save(update_fields=["tournament", "stage"])
    _repointed(RescueMap.objects.all(), mapping, "stage", "tournament")
    Type.objects.filter(pk__in=doomed).delete()
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute("SET CONSTRAINTS ALL IMMEDIATE")


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0004_displays_public_tick"),
        ("rescue", "0004_stage_tile_copies"),
    ]

    operations = [
        migrations.AddField(
            model_name="rescueelementtype",
            name="stage",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="rescue_element_types",
                to="core.stage",
            ),
        ),
        migrations.AddField(
            model_name="rescueelementtype",
            name="source_hash",
            field=models.CharField(blank=True, default="", max_length=64),
        ),
        migrations.AddField(
            model_name="rescueelementtype",
            name="edited",
            field=models.BooleanField(default=False),
        ),
        migrations.RemoveConstraint(
            model_name="rescueelementtype", name="rescue_elementtype_tournament_name_uniq"
        ),
        migrations.RemoveConstraint(
            model_name="rescueelementtype", name="rescue_elementtype_library_name_uniq"
        ),
        migrations.RunPython(to_stages, to_tournaments, elidable=False),
        migrations.RemoveField(model_name="rescueelementtype", name="tournament"),
        migrations.AddConstraint(
            model_name="rescueelementtype",
            constraint=models.UniqueConstraint(
                condition=models.Q(("stage__isnull", False)),
                fields=("stage", "league", "group", "name"),
                name="rescue_elementtype_stage_name_uniq",
            ),
        ),
        migrations.AddConstraint(
            model_name="rescueelementtype",
            constraint=models.UniqueConstraint(
                condition=models.Q(("stage__isnull", True)),
                fields=("league", "group", "name"),
                name="rescue_elementtype_library_name_uniq",
            ),
        ),
    ]
