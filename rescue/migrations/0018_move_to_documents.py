"""Move the documents models to the ``documents`` app: state only (``documents.0001`` already
declares them on the same tables), plus the content-type rows, so audit entries and
permissions follow the models."""

from django.db import migrations

#: new model name (lower case): its pk in neither app changes, only ``app_label`` moves.
MOVED = [
    "cabinetfile",
    "document",
    "materialsseeded",
    "review",
    "reviewassignment",
    "reviewblock",
    "reviewer",
    "reviewquestion",
    "submission",
    "submissionfile",
    "submissionimage",
    "submissionversion",
    "survey",
    "surveyanswer",
    "surveyfileanswer",
    "teamportal",
]


def _move(apps, old_app, new_app):
    ContentType = apps.get_model("contenttypes", "ContentType")
    for model in MOVED:
        existing = ContentType.objects.filter(app_label=old_app, model=model).first()
        if existing is None:
            continue
        # post_migrate may already have created an empty row under the target label: the
        # row that carries the audit entries and permissions wins.
        ContentType.objects.filter(app_label=new_app, model=model).exclude(pk=existing.pk).delete()
        existing.app_label = new_app
        existing.save(update_fields=["app_label"])


def forwards(apps, schema_editor):
    _move(apps, "rescue", "documents")


def backwards(apps, schema_editor):
    _move(apps, "documents", "rescue")


class Migration(migrations.Migration):
    dependencies = [
        ("contenttypes", "0002_remove_content_type_name"),
        ("documents", "0001_initial"),
        ("rescue", "0017_rename_document_models"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[],
            # Referencing models first, so no state step leaves a dangling relation.
            state_operations=[
                migrations.DeleteModel(name=name)
                for name in (
                    "ReviewAssignment",
                    "ReviewQuestion",
                    "ReviewBlock",
                    "Review",
                    "SubmissionVersion",
                    "SubmissionFile",
                    "SubmissionImage",
                    "Submission",
                    "Reviewer",
                    "Document",
                    "TeamPortal",
                    "CabinetFile",
                    "SurveyFileAnswer",
                    "SurveyAnswer",
                    "Survey",
                    "MaterialsSeeded",
                )
            ],
        ),
        migrations.RunPython(forwards, backwards),
    ]
