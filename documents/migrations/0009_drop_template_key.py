"""Drops ``template_key``: ``Document.type`` replaced it (0008). Reverse brings the column back
empty; 0008's reverse fills it from the linked type."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("documents", "0008_seed_document_types")]

    operations = [
        migrations.RemoveField(model_name="document", name="template_key"),
    ]
