"""Drops ``template_key``: ``Document.type`` replaced it (0007). Reverse brings the column back
empty."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("documents", "0007_document_types")]

    operations = [
        migrations.RemoveField(model_name="document", name="template_key"),
    ]
