"""Neutral names for the document and review models (#402): the same tables and rows, shared
by Rescue documents and the soccer materials. A pure rename: ``RenameModel`` renames the
tables and the content types, so the audit history stays linked (old entries keep the old
class names in their stored text, which is cosmetic)."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("rescue", "0006_materials_conflicts"),
    ]

    operations = [
        migrations.RenameModel(old_name="RescueDocumentConfig", new_name="DocumentConfig"),
        migrations.RenameModel(old_name="RescueTeamDocument", new_name="TeamDocument"),
        migrations.RenameModel(old_name="RescueDocumentFile", new_name="DocumentFile"),
        migrations.RenameModel(old_name="RescueDocumentAnswerImage", new_name="DocumentAnswerImage"),
        migrations.RenameModel(old_name="RescueDocumentReviewer", new_name="DocumentReviewer"),
        migrations.RenameModel(old_name="RescueDocumentReview", new_name="DocumentReview"),
        migrations.RenameModel(old_name="RescueReviewBlock", new_name="ReviewBlock"),
        migrations.RenameModel(old_name="RescueReviewQuestion", new_name="ReviewQuestion"),
        migrations.RenameModel(old_name="RescueReviewAssignment", new_name="ReviewAssignment"),
    ]
