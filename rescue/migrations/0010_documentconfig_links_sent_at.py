from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("rescue", "0009_teamdocumentversion"),
    ]

    operations = [
        migrations.AddField(
            model_name="documentconfig",
            name="links_sent_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
