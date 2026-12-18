import hashlib
import json
import re

import django.db.models.deletion
from django.db import migrations, models

from core.activity.migration_audit import summary

LEAGUES = ("line", "maze")
MIGRATION = "rescue.0005_stage_element_types"

#: The bundled element types as of writing (``rescue.elements.seeds.seed_types``), frozen so a later
#: change to the seeds cannot change this migration (a test holds them equal today).
SEEDS = json.loads(
    """{"line":[{"colour":"#15803d","effects":{"ends_stretch":true,"no_entry":false,"zone_entrance":false,"zone_exit":false},"fields":[],"group":"Line common","hash":"","icon":null,"id":"checkpoint","league":"line","link":null,"name":"Checkpoint","placement":"icon","role":"","source":""},{"colour":"#6b7280","effects":{"ends_stretch":false,"no_entry":false,"zone_entrance":false,"zone_exit":false},"fields":[{"key":"count","kind":"number","label":"How many","min":1,"show_on_map":false}],"group":"Line common","hash":"","icon":null,"id":"speedbump","league":"line","link":{"input":"in_speedbump","values":{}},"name":"Speed bump","placement":"icon","role":"","source":""},{"colour":"#7c3aed","effects":{"ends_stretch":false,"no_entry":false,"zone_entrance":false,"zone_exit":false},"fields":[{"key":"count","kind":"number","label":"How many","min":1,"show_on_map":false}],"group":"Line common","hash":"","icon":null,"id":"obstacle","league":"line","link":{"input":"in_obstacle","values":{}},"name":"Obstacle","placement":"icon","role":"","source":""},{"colour":"#e8710a","effects":{"ends_stretch":false,"no_entry":false,"zone_entrance":false,"zone_exit":false},"fields":[],"group":"Line common","hash":"","icon":null,"id":"ramp","league":"line","link":{"input":"in_ramp","values":{}},"name":"Ramp","placement":"icon","role":"","source":""},{"colour":"#0f766e","effects":{"ends_stretch":false,"no_entry":false,"zone_entrance":false,"zone_exit":false},"fields":[{"key":"count","kind":"number","label":"How many","min":1,"show_on_map":false}],"group":"Line common","hash":"","icon":null,"id":"seesaw","league":"line","link":{"input":"in_seesaw","values":{}},"name":"Seesaw","placement":"icon","role":"","source":""},{"colour":"#dc2626","effects":{"ends_stretch":false,"no_entry":false,"zone_entrance":true,"zone_exit":false},"fields":[],"group":"Line common","hash":"","icon":{"kind":"text","value":"IN"},"id":"zone_entrance","league":"line","link":null,"name":"Evacuation zone entrance","placement":"wall","role":"","source":""},{"colour":"#16a34a","effects":{"ends_stretch":false,"no_entry":false,"zone_entrance":false,"zone_exit":true},"fields":[],"group":"Line common","hash":"","icon":{"kind":"text","value":"OUT"},"id":"zone_exit","league":"line","link":null,"name":"Evacuation zone exit","placement":"wall","role":"","source":""}],"maze":[{"colour":"#c2410c","effects":{"ends_stretch":false,"no_entry":false,"zone_entrance":false,"zone_exit":false},"fields":[],"group":"Maze victims 2026","hash":"","icon":{"kind":"text","value":"\u03a6"},"id":"phi","league":"maze","link":{"input":"in_victims","values":{"state":"harmed","type":"smiley"}},"name":"PHI victim","placement":"wall","role":"","source":""},{"colour":"#a16207","effects":{"ends_stretch":false,"no_entry":false,"zone_entrance":false,"zone_exit":false},"fields":[],"group":"Maze victims 2026","hash":"","icon":{"kind":"text","value":"\u03a8"},"id":"psi","league":"maze","link":{"input":"in_victims","values":{"state":"stable","type":"smiley"}},"name":"PSI victim","placement":"wall","role":"","source":""},{"colour":"#4d7c0f","effects":{"ends_stretch":false,"no_entry":false,"zone_entrance":false,"zone_exit":false},"fields":[],"group":"Maze victims 2026","hash":"","icon":{"kind":"text","value":"\u03a9"},"id":"omega","league":"maze","link":{"input":"in_victims","values":{"state":"unharmed","type":"smiley"}},"name":"OMEGA victim","placement":"wall","role":"","source":""},{"colour":"#b45309","effects":{"ends_stretch":false,"no_entry":false,"zone_entrance":false,"zone_exit":false},"fields":[],"group":"Maze victims 2027","hash":"","icon":null,"id":"smiley","league":"maze","link":{"input":"in_victims","values":{"type":"smiley"}},"name":"Smiley victim","placement":"wall","role":"","source":""},{"colour":"#7c3aed","effects":{"ends_stretch":false,"no_entry":false,"zone_entrance":false,"zone_exit":false},"fields":[{"decides":"state","key":"rings","kind":"rings","label":"Rings","rings":{"colours":{"B":2,"G":1,"K":-2,"R":-1,"Y":0},"count":5,"other":"fake","states":{"harmed":2,"stable":1,"unharmed":0}},"show_on_map":false}],"group":"Maze victims 2027","hash":"","icon":null,"id":"cognitive","league":"maze","link":{"input":"in_victims","values":{"type":"other"}},"name":"Cognitive target","placement":"wall","role":"","source":""},{"colour":"#111827","effects":{"ends_stretch":false,"no_entry":true,"zone_entrance":false,"zone_exit":false},"fields":[],"group":"Maze common","hash":"","icon":null,"id":"black","league":"maze","link":null,"name":"Black tile","placement":"fill","role":"","source":""},{"colour":"#0e7490","effects":{"ends_stretch":false,"no_entry":false,"zone_entrance":false,"zone_exit":false},"fields":[],"group":"Maze common","hash":"","icon":null,"id":"start","league":"maze","link":null,"name":"Start","placement":"fill","role":"start","source":""},{"colour":"#2563eb","effects":{"ends_stretch":false,"no_entry":false,"zone_entrance":false,"zone_exit":false},"fields":[],"group":"Maze common","hash":"","icon":null,"id":"blue","league":"maze","link":{"input":"in_blue","values":{}},"name":"Blue tile","placement":"fill","role":"","source":""},{"colour":"#15803d","effects":{"ends_stretch":true,"no_entry":false,"zone_entrance":false,"zone_exit":false},"fields":[],"group":"Maze common","hash":"","icon":null,"id":"checkpoint","league":"maze","link":{"input":"in_checkpoint","values":{}},"name":"Checkpoint","placement":"icon","role":"","source":""},{"colour":"#6b7280","effects":{"ends_stretch":false,"no_entry":false,"zone_entrance":false,"zone_exit":false},"fields":[],"group":"Maze common","hash":"","icon":null,"id":"speedbump","league":"maze","link":{"input":"in_speedbump","values":{}},"name":"Speed bump","placement":"icon","role":"","source":""},{"colour":"#e8710a","effects":{"ends_stretch":false,"no_entry":false,"zone_entrance":false,"zone_exit":false},"fields":[],"group":"Maze common","hash":"","icon":null,"id":"ramp","league":"maze","link":{"input":"in_ramp","values":{}},"name":"Ramp","placement":"icon","role":"","source":""},{"colour":"#0f766e","effects":{"ends_stretch":false,"no_entry":false,"zone_entrance":false,"zone_exit":false},"fields":[],"group":"Maze common","hash":"","icon":null,"id":"stair","league":"maze","link":{"input":"in_steps","values":{}},"name":"Stair","placement":"icon","role":"","source":""}]}"""
)


def load_library(Type, league: str) -> list:
    """The site library's rows of ``league``, made from :data:`SEEDS` when it has none (a site that
    never loaded the bundled types: every stage still gets copies, as a new stage would)."""
    rows = list(Type.objects.filter(stage=None, tournament=None, league=league).order_by("id"))
    if rows:
        return rows
    return [
        Type.objects.create(
            league=league,
            group=doc["group"],
            name=doc["name"],
            document=doc,
        )
        for doc in SEEDS[league]
    ]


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
            kind, _, pk = (
                (t.get("source") or "").partition(":") if isinstance(t, dict) else ("", "", "")
            )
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
    library: dict[str, list] = {}
    old: dict[tuple, list] = {}
    for row in (
        Type.objects.filter(tournament__isnull=False).select_related("source").order_by("id")
    ):
        old.setdefault((row.tournament_id, row.league), []).append(row)
    stage_leagues: set[tuple] = set()
    made: dict[int, list[int]] = {}  # tournament id -> [copies, stages]
    stages = Stage.objects.filter(league_app="rescue", stage_type__in=LEAGUES).select_related(
        "league"
    )
    for stage in stages.order_by("id"):
        tournament_id = stage.league.tournament_id
        sources = old.get((tournament_id, stage.stage_type))
        if not sources:
            if stage.stage_type not in library:
                library[stage.stage_type] = load_library(Type, stage.stage_type)
            sources = library[stage.stage_type]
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
        stage_leagues.add((tournament_id, stage.stage_type))
        count = made.setdefault(tournament_id, [0, 0])
        count[0] += len(new)
        count[1] += 1
    # types of a league the tournament has no stage for have no stage to go to: they are dropped
    dropped: dict[int, int] = {}
    for (tournament_id, league), rows in old.items():
        if (tournament_id, league) not in stage_leagues:
            dropped[tournament_id] = dropped.get(tournament_id, 0) + len(rows)
    Type.objects.filter(tournament__isnull=False).delete()
    # The rows above and their foreign keys are checked now: the schema steps after this one may
    # not run with checks still queued (PostgreSQL).
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute("SET CONSTRAINTS ALL IMMEDIATE")
    for tournament_id in sorted({*made, *dropped}):
        copies, stage_count = made.get(tournament_id, (0, 0))
        if copies or dropped.get(tournament_id):
            text = f"{copies} copies in {stage_count} stages"
            if dropped.get(tournament_id):
                text += f"; {dropped[tournament_id]} types of a league with no stage dropped"
            summary(
                apps,
                tournament_id=tournament_id,
                changes={"element types": [None, text]},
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
    for row in (
        Type.objects.filter(stage__isnull=False)
        .select_related("stage__league")
        .order_by("stage_id", "id")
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
