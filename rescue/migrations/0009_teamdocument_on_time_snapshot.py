from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("rescue", "0008_rename_document_models"),
    ]

    operations = [
        migrations.AddField(
            model_name="teamdocument",
            name="on_time_snapshot",
            field=models.JSONField(blank=True, default=None, null=True),
        ),
    ]
