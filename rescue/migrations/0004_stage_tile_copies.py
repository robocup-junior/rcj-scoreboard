"""A Line stage gets its own copies of the tile library (Shape 40).

The library's tiles carry labels in place of rule sets (each tag becomes a label with the rule
set's name), tile names are unique per stage and in the library instead of site-wide, and every
Line stage that exists gets its tiles as a new one does: a copy of each library tile labelled with
its league's default rule set's name, with the links to inputs its current rules lack made none
(and remembered, so the tile asks to be relinked). Each tournament gets one Activity entry.

Reversible: the labels become rule set tags again (by name), the stages' tiles are deleted. The
copies hold edits made after this migration; reversing it drops them.
"""

import copy

import django.db.models.deletion
from django.db import migrations, models

from core.activity.migration_audit import summary

#: The library rule set a new Line stage starts with, by variant (``rescue.rules.library.DEFAULTS``
#: as of writing): its name is the label the stage's tiles were loaded with.
DEFAULT_LABEL = {"": "Rescue Line 2026", "entry": "Rescue Line Entry 2026"}
CONTENT = ("name", "kind", "role", "image", "shapes", "edges", "paths")


def _settle(schema_editor):
    """Check the rows written so far now: Postgres refuses the next ``ALTER TABLE`` of a table with
    deferred foreign key checks still queued."""
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute("SET CONSTRAINTS ALL IMMEDIATE")


def _free(name, taken):
    found, n = name, 1
    while found.lower() in taken:
        n += 1
        found = f"{name[:114]} ({n})"
    return found


def give_stages_their_tiles(apps, schema_editor):
    from rescue.maps.tile_library.library import content_hash
    from rescue.rules.layout.model import effective

    Tile = apps.get_model("rescue", "RescueTileDesign")
    StageRules = apps.get_model("rescue", "RescueStageRules")
    LeagueConfig = apps.get_model("rescue", "RescueLeagueConfig")

    for tile in Tile.objects.all().prefetch_related("rule_sets"):
        tile.labels = [r.name for r in tile.rule_sets.all()]
        tile.save(update_fields=["labels"])

    library = list(Tile.objects.filter(stage__isnull=True))
    hashes = {t.pk: content_hash({f: getattr(t, f) for f in (*CONTENT, "links")}) for t in library}
    entry_leagues = set(
        LeagueConfig.objects.filter(subleague="line_entry").values_list("league_id", flat=True)
    )
    stats: dict[int, list[int]] = {}  # tournament id -> [stages, tiles]
    for link in StageRules.objects.filter(stage__stage_type="line").select_related(
        "stage__league", "rule_set"
    ):
        stage = link.stage
        label = DEFAULT_LABEL["entry" if stage.league_id in entry_leagues else ""]
        link.tile_label = label
        link.save(update_fields=["tile_label"])
        rule_set = link.rule_set
        try:
            inputs = effective(rule_set.definition, rule_set.layout).get("inputs", {})
        except Exception:  # a layout this code cannot read: every link stays, as the builder does
            inputs = None
        taken: set[str] = set()
        made = []
        for site in library:
            if label not in site.labels:
                continue
            kept = [k for k in site.links if inputs is None or k["input"] in inputs]
            lost = [k for k in site.links if inputs is not None and k["input"] not in inputs]
            made.append(
                Tile(
                    stage=stage,
                    source=site,
                    origin=site.pk,
                    name=_free(site.name, taken),
                    **{f: copy.deepcopy(getattr(site, f)) for f in CONTENT if f != "name"},
                    links=kept,
                    lost_links=lost,
                    labels=list(site.labels),
                    source_hash=hashes[site.pk],
                )
            )
            taken.add(made[-1].name.lower())
        Tile.objects.bulk_create(made)
        totals = stats.setdefault(stage.league.tournament_id, [0, 0])
        totals[0] += 1
        totals[1] += len(made)
    _settle(schema_editor)
    for tournament_id, (stages, tiles) in stats.items():
        summary(
            apps,
            tournament_id=tournament_id,
            changes={
                "Line tiles": [
                    "",
                    f"{tiles} tiles copied from the site library to {stages} "
                    f"Line stage{'s' if stages != 1 else ''}",
                ]
            },
            note="Each Line stage got its own copies of the site's Line tiles, labelled with "
            "its default rule set's name; links to inputs its rules lack became none.",
            migration="rescue.0004_stage_tile_copies",
        )


def take_the_tiles_back(apps, schema_editor):
    Tile = apps.get_model("rescue", "RescueTileDesign")
    StageRules = apps.get_model("rescue", "RescueStageRules")
    RuleSet = apps.get_model("rescue", "RescueRuleSet")
    Tile.objects.filter(stage__isnull=False).delete()
    StageRules.objects.update(tile_label="")
    by_name = {r.name: r for r in RuleSet.objects.filter(tournament__isnull=True, archived=False)}
    for tile in Tile.objects.all():
        tile.rule_sets.set([by_name[n] for n in tile.labels if n in by_name])
    _settle(schema_editor)


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0004_displays_public_tick"),
        ("rescue", "0003_run_numbers"),
    ]

    operations = [
        migrations.AddField(
            model_name="rescuestagerules",
            name="tile_label",
            field=models.CharField(blank=True, default="", max_length=120),
        ),
        migrations.AddField(
            model_name="rescuetiledesign",
            name="stage",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="rescue_tile_designs",
                to="core.stage",
            ),
        ),
        migrations.AddField(
            model_name="rescuetiledesign",
            name="source",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="copies",
                to="rescue.rescuetiledesign",
            ),
        ),
        migrations.AddField(
            model_name="rescuetiledesign",
            name="origin",
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="rescuetiledesign",
            name="labels",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AddField(
            model_name="rescuetiledesign",
            name="lost_links",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AddField(
            model_name="rescuetiledesign",
            name="edited",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="rescuetiledesign",
            name="source_hash",
            field=models.CharField(blank=True, max_length=64),
        ),
        migrations.AlterField(
            model_name="rescuetiledesign",
            name="name",
            field=models.CharField(max_length=120),
        ),
        migrations.AddConstraint(
            model_name="rescuetiledesign",
            constraint=models.UniqueConstraint(
                condition=models.Q(("stage__isnull", False)),
                fields=("stage", "name"),
                name="rescue_tiledesign_stage_name_uniq",
            ),
        ),
        migrations.AddConstraint(
            model_name="rescuetiledesign",
            constraint=models.UniqueConstraint(
                condition=models.Q(("stage__isnull", True)),
                fields=("name",),
                name="rescue_tiledesign_library_name_uniq",
            ),
        ),
        migrations.AddConstraint(
            model_name="rescuetiledesign",
            constraint=models.UniqueConstraint(
                condition=models.Q(("source__isnull", False), ("stage__isnull", False)),
                fields=("stage", "source"),
                name="rescue_tiledesign_stage_source_uniq",
            ),
        ),
        migrations.RunPython(give_stages_their_tiles, take_the_tiles_back),
        migrations.RemoveField(
            model_name="rescuetiledesign",
            name="rule_sets",
        ),
    ]
