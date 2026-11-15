import django.db.models.deletion
from django.db import migrations, models


def fill_tournament(apps, schema_editor):
    Photo = apps.get_model("inspection", "Photo")
    for photo in Photo.objects.select_related("robot__team__league", "team__league"):
        team = photo.robot.team if photo.robot_id else photo.team
        photo.tournament_id = team.league.tournament_id
        photo.save(update_fields=["tournament"])


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0074_system_mail_template_drop_surveys"),
        ("inspection", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="photo",
            name="tournament",
            field=models.ForeignKey(
                null=True,
                editable=False,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="+",
                to="core.tournament",
            ),
        ),
        migrations.RunPython(fill_tournament, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="photo",
            name="tournament",
            field=models.ForeignKey(
                editable=False,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="+",
                to="core.tournament",
            ),
        ),
    ]
