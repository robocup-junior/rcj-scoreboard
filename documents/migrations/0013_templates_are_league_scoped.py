"""The Everyone and All soccer teams hub sections are gone, so a template can no longer be added
for everyone: the one Everyone template (the community award vote) becomes league-scoped, in the
site library and in every tournament's copy. Reverse is a no-op."""

from django.db import migrations

from core.migration_audit import summary


def _to_league(apps, schema_editor):
    DocumentType = apps.get_model("documents", "DocumentType")
    rows = DocumentType.objects.filter(scope="everyone")
    copies = list(rows.exclude(tournament=None).values_list("tournament_id", "name"))
    rows.update(scope="league")
    for tournament_id, name in sorted(copies):
        summary(
            apps,
            tournament_id=tournament_id,
            changes={"template scope": ["Everyone", f"{name}: one league"]},
            note=f"The template {name} is now added to a league, like the others.",
            migration="documents.0013_templates_are_league_scoped",
        )


class Migration(migrations.Migration):
    dependencies = [("documents", "0012_handin_mail_texts")]

    operations = [migrations.RunPython(_to_league, migrations.RunPython.noop)]
