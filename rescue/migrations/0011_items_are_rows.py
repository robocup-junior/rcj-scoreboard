"""P-M1: hand-in items are rows. ``name``, ``description``, ``template_key`` and ``shared_key``
join ``DocumentConfig``; the soccer rows (kind tdp / poster / video / journal) become
``kind="item"`` with their old kind kept as ``template_key``; ``unique(league, kind)`` now only
holds for Rescue's ``document``."""


import django.db.models.deletion
from django.db import migrations, models

NAMES = {
    "tdp": "Team description paper",
    "poster": "Poster",
    "video": "Short-form video",
    "journal": "Engineering journal",
}


def fill(apps, schema_editor):
    Config = apps.get_model("rescue", "DocumentConfig")
    for config in Config.objects.all().iterator():
        if config.kind == "document":
            config.name = "Document Submission"
        else:
            config.template_key = config.kind
            config.name = NAMES.get(config.kind, config.kind)
            config.kind = "item"
        config.save(update_fields=["name", "template_key", "kind"])


def mark_seeded(apps, schema_editor):
    """A league that already has items was set up by its host: never seed it again."""
    Config = apps.get_model("rescue", "DocumentConfig")
    Seeded = apps.get_model("rescue", "MaterialsSeeded")
    league_ids = set(
        Config.objects.filter(kind="item").values_list("league_id", flat=True).distinct()
    )
    Seeded.objects.bulk_create([Seeded(league_id=pk) for pk in league_ids])


def unfill(apps, schema_editor):
    Config = apps.get_model("rescue", "DocumentConfig")
    for config in Config.objects.filter(kind="item").iterator():
        config.kind = config.template_key if config.template_key in NAMES else "poster"
        config.save(update_fields=["kind"])


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0001_initial"),
        ("rescue", "0010_documentconfig_links_sent_at"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="documentconfig", name="rescuedocumentconfig_one_per_kind"
        ),
        migrations.AddField(
            model_name="documentconfig",
            name="name",
            field=models.CharField(blank=True, default="", max_length=120),
        ),
        migrations.AddField(
            model_name="documentconfig",
            name="description",
            field=models.TextField(blank=True, default=""),
        ),
        migrations.AddField(
            model_name="documentconfig",
            name="template_key",
            field=models.CharField(blank=True, default="", max_length=32),
        ),
        migrations.AddField(
            model_name="documentconfig",
            name="shared_key",
            field=models.UUIDField(blank=True, null=True),
        ),
        migrations.AlterField(
            model_name="documentconfig",
            name="kind",
            field=models.CharField(
                choices=[("document", "Document (Rescue)"), ("item", "Hand-in item")],
                default="document",
                max_length=16,
            ),
        ),
        migrations.CreateModel(
            name="MaterialsSeeded",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "league",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="materials_seeded",
                        to="core.league",
                    ),
                ),
            ],
        ),
        migrations.RunPython(fill, unfill),
        migrations.RunPython(mark_seeded, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name="documentconfig",
            constraint=models.UniqueConstraint(
                condition=models.Q(("kind", "document")),
                fields=("league", "kind"),
                name="rescuedocumentconfig_one_document",
            ),
        ),
        migrations.AddConstraint(
            model_name="documentconfig",
            constraint=models.UniqueConstraint(
                fields=("league", "name"), name="rescuedocumentconfig_name"
            ),
        ),
    ]
