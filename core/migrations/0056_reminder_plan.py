from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0055_tournament_setup_wizard"),
    ]

    operations = [
        migrations.AddField(
            model_name="notificationsettings",
            name="reminder_plan",
            field=models.JSONField(blank=True, default=dict, editable=False),
        ),
        migrations.AddField(
            model_name="notifieditemstate",
            name="reminded_points",
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.AddField(
            model_name="team",
            name="reminder_minutes",
            field=models.JSONField(blank=True, editable=False, null=True),
        ),
    ]
