"""Tables take Django's default ``documents_<model>`` names (M2M tables follow)."""

from django.db import migrations

MODELS = [
    "CabinetFile",
    "Document",
    "MaterialsSeeded",
    "Review",
    "ReviewAssignment",
    "ReviewBlock",
    "Reviewer",
    "ReviewQuestion",
    "Submission",
    "SubmissionFile",
    "SubmissionImage",
    "SubmissionVersion",
    "Survey",
    "SurveyAnswer",
    "SurveyFileAnswer",
    "TeamPortal",
]


class Migration(migrations.Migration):
    dependencies = [
        ("documents", "0001_initial"),
        ("rescue", "0018_move_to_documents"),
    ]

    operations = [migrations.AlterModelTable(name=name, table=None) for name in MODELS]
