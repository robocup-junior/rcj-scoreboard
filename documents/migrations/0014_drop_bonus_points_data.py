"""Bonus points are gone and the maximum is the rubric's sum: strip the stored ``max_points`` /
``bonus_points`` keys from every document's and template's ``scoring`` and the ``bonus`` flag from
the templates' stored rubrics (a bonus question stays an ordinary question). One audit entry per
tournament whose documents or templates changed. Kept apart from the RemoveField (0015): Postgres
refuses data and schema changes on one table in one transaction. Reverse is a no-op."""

from collections import defaultdict

from django.db import migrations

from core.migration_audit import summary

KEYS = ("max_points", "bonus_points")


def strip_points(apps, schema_editor=None):
    """Returns ``{tournament_id: n rows changed}``; importable so tests can re-run it."""
    Document = apps.get_model("documents", "Document")
    DocumentType = apps.get_model("documents", "DocumentType")
    changed = defaultdict(int)
    for model in (Document, DocumentType):
        for row in model.objects.all():
            scoring = dict(row.scoring or {})
            update = {}
            if any(key in scoring for key in KEYS):
                for key in KEYS:
                    scoring.pop(key, None)
                update["scoring"] = scoring
            if model is DocumentType:
                rubric = row.rubric or []
                if any("bonus" in q for b in rubric for q in b.get("questions") or []):
                    for block in rubric:
                        for question in block.get("questions") or []:
                            question.pop("bonus", None)
                    update["rubric"] = rubric
            if update:
                for field, value in update.items():
                    setattr(row, field, value)
                row.save(update_fields=list(update))
                if row.tournament_id:
                    changed[row.tournament_id] += 1
    return changed


def _run(apps, schema_editor):
    for tournament_id, n in sorted(strip_points(apps).items()):
        summary(
            apps,
            tournament_id=tournament_id,
            changes={"rubric points": ["maximum and bonus stored", f"{n} item(s): maximum is the rubric sum"]},
            note="Bonus points are gone; the maximum points of a document are the sum of its rubric.",
            migration="documents.0014_drop_bonus_points_data",
        )


class Migration(migrations.Migration):
    dependencies = [("documents", "0013_templates_are_league_scoped")]

    operations = [migrations.RunPython(_run, migrations.RunPython.noop)]
