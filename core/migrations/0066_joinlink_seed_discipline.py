from collections import Counter, defaultdict

from django.db import migrations, models

from core.activity.migration_audit import summary


def backfill_default_labels(apps, schema_editor):
    JoinLink = apps.get_model("core", "JoinLink")
    changed = defaultdict(Counter)
    for label, discipline in (
        ("Soccer volunteers", "soccer"),
        ("Rescue volunteers", "rescue"),
        ("OnStage volunteers", "onstage"),
    ):
        rows = JoinLink.objects.filter(label=label, seed_discipline="")
        for tournament_id in rows.values_list("tournament_id", flat=True):
            changed[tournament_id][discipline] += 1
        rows.update(seed_discipline=discipline)
    for tournament_id, counts in changed.items():
        details = ", ".join(f"{sport}: {count}" for sport, count in sorted(counts.items()))
        summary(
            apps,
            tournament_id=tournament_id,
            changes={"default join link identity": ["unidentified", details]},
            note="Recorded disciplines for recognized default join links: " + details + ".",
            migration="core.0066_joinlink_seed_discipline",
        )


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0065_contactkind"),
        ("auditlog", "0017_add_actor_email"),
        ("contenttypes", "0002_remove_content_type_name"),
    ]
    operations = [
        migrations.AddField(
            model_name="joinlink",
            name="seed_discipline",
            field=models.CharField(blank=True, default="", editable=False, max_length=16),
        ),
        migrations.RunPython(backfill_default_labels, migrations.RunPython.noop),
    ]
