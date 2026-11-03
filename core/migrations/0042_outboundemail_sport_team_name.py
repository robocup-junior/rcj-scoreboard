from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0041_team_follow"),
    ]

    operations = [
        migrations.AddField(
            model_name="outboundemail",
            name="sport",
            field=models.CharField(blank=True, db_index=True, max_length=16),
        ),
        migrations.AddField(
            model_name="outboundemail",
            name="team_name",
            field=models.CharField(blank=True, max_length=200),
        ),
    ]
