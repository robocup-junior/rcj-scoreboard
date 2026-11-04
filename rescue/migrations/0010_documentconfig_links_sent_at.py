from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("rescue", "0009_teamdocument_on_time_snapshot"),
    ]

    operations = [
        migrations.AddField(
            model_name="documentconfig",
            name="links_sent_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
