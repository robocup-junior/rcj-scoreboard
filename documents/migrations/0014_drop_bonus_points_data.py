"""Bonus points are gone and the maximum is the rubric's sum: strip the stored ``max_points`` /
``bonus_points`` keys from every document's ``scoring``. One audit entry per tournament whose
documents changed. Kept apart from the RemoveField (0015): Postgres
refuses data and schema changes on one table in one transaction. Reverse is a no-op."""

from collections import defaultdict

from django.db import migrations

from core.migration_audit import summary

KEYS = ("max_points", "bonus_points")


def strip_points(apps, schema_editor=None):
    """Returns ``{tournament_id: n documents changed}``; importable so tests can re-run it."""
    Document = apps.get_model("documents", "Document")
    changed = defaultdict(int)
    for row in Document.objects.all():
        scoring = dict(row.scoring or {})
        if any(key in scoring for key in KEYS):
            for key in KEYS:
                scoring.pop(key, None)
            row.scoring = scoring
            row.save(update_fields=["scoring"])
            changed[row.tournament_id] += 1
    return changed


def _run(apps, schema_editor):
    for tournament_id, n in sorted(strip_points(apps).items()):
        summary(
            apps,
            tournament_id=tournament_id,
            changes={
                "rubric points": [
                    "maximum and bonus stored",
                    f"{n} document(s): maximum is the rubric sum",
                ]
            },
            note="Bonus points are gone; the maximum points of a document are the sum of its rubric.",
            migration="documents.0014_drop_bonus_points_data",
        )


class Migration(migrations.Migration):
    dependencies = [("documents", "0012_handin_mail_texts")]

    operations = [migrations.RunPython(_run, migrations.RunPython.noop)]
