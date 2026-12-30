from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("core", "0030_screenconfig_language")]

    operations = [
        migrations.AddField(
            model_name="screen",
            name="last_seen_at",
            field=models.DateTimeField(blank=True, editable=False, null=True),
        ),
    ]
