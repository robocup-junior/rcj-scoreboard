"""Sport-neutral names for the documents models (documents/cabinet task 3): the same tables
and rows. ``RenameModel`` renames the tables and the content types, ``RenameField`` the
columns, so the audit history stays linked. The models move to the ``documents`` app next
(``rescue.0018_move_to_documents``)."""

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("rescue", "0016_remove_reservations"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="teamdocument", name="rescueteamdocument_one_per_config"
        ),
        migrations.RemoveConstraint(
            model_name="documentfile", name="rescuedocumentfile_one_per_question"
        ),
        migrations.RemoveConstraint(
            model_name="documentreview", name="rescuedocumentreview_one_per_reviewer"
        ),
        migrations.RemoveConstraint(model_name="reviewblock", name="rescuereviewblock_one_per_key"),
        migrations.RenameModel(old_name="RescueTeamProfile", new_name="TeamPortal"),
        migrations.RenameModel(old_name="DocumentConfig", new_name="Document"),
        migrations.RenameModel(old_name="TeamDocument", new_name="Submission"),
        migrations.RenameModel(old_name="TeamDocumentVersion", new_name="SubmissionVersion"),
        migrations.RenameModel(old_name="DocumentFile", new_name="SubmissionFile"),
        migrations.RenameModel(old_name="DocumentAnswerImage", new_name="SubmissionImage"),
        migrations.RenameModel(old_name="DocumentReviewer", new_name="Reviewer"),
        migrations.RenameModel(old_name="DocumentReview", new_name="Review"),
        migrations.RenameField(model_name="submission", old_name="profile", new_name="portal"),
        migrations.RenameField(model_name="submission", old_name="config", new_name="document"),
        migrations.RenameField(
            model_name="submissionversion", old_name="document", new_name="submission"
        ),
        migrations.RenameField(
            model_name="submissionfile", old_name="document", new_name="submission"
        ),
        migrations.RenameField(
            model_name="submissionimage", old_name="document", new_name="submission"
        ),
        migrations.RenameField(model_name="review", old_name="document", new_name="submission"),
        migrations.RenameField(model_name="reviewblock", old_name="config", new_name="document"),
        migrations.AddConstraint(
            model_name="submission",
            constraint=models.UniqueConstraint(
                fields=("portal", "document"), name="rescueteamdocument_one_per_config"
            ),
        ),
        migrations.AddConstraint(
            model_name="submissionfile",
            constraint=models.UniqueConstraint(
                fields=("submission", "question_id"), name="rescuedocumentfile_one_per_question"
            ),
        ),
        migrations.AddConstraint(
            model_name="review",
            constraint=models.UniqueConstraint(
                fields=("submission", "reviewer"), name="rescuedocumentreview_one_per_reviewer"
            ),
        ),
        migrations.AddConstraint(
            model_name="reviewblock",
            constraint=models.UniqueConstraint(
                fields=("document", "client_key"), name="rescuereviewblock_one_per_key"
            ),
        ),
        migrations.AlterField(
            model_name="teamportal",
            name="team",
            field=models.OneToOneField(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="portal",
                to="core.team",
            ),
        ),
        migrations.AlterField(
            model_name="document",
            name="tournament",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="documents",
                to="core.tournament",
            ),
        ),
        migrations.AlterField(
            model_name="document",
            name="league",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="documents",
                to="core.league",
            ),
        ),
        migrations.AlterField(
            model_name="submission",
            name="portal",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="submissions",
                to="rescue.teamportal",
            ),
        ),
        migrations.AlterField(
            model_name="submission",
            name="document",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="submissions",
                to="rescue.document",
            ),
        ),
        migrations.AlterField(
            model_name="reviewer",
            name="user",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="reviewer_grants",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AlterField(
            model_name="reviewer",
            name="league",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="reviewers",
                to="core.league",
            ),
        ),
        migrations.AlterField(
            model_name="review",
            name="reviewer",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="reviews",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AlterField(
            model_name="reviewblock",
            name="league",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="review_blocks",
                to="core.league",
            ),
        ),
    ]
