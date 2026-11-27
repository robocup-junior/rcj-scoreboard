import datetime
import zoneinfo

from django.db import migrations, models


def robot_photo_thumb_path(instance, filename):
    team = instance.robot.team
    return f"robots/{team.league.tournament_id}/{team.pk}/thumbs/{filename}"


def backfill_photo_date(apps, schema_editor):
    """Each existing photo belongs to the tournament-local day it was uploaded."""
    RobotPhoto = apps.get_model("soccer", "RobotPhoto")
    photos = RobotPhoto.objects.select_related("robot__team__league__tournament")
    for photo in photos.iterator():
        name = photo.robot.team.league.tournament.timezone or "UTC"
        try:
            tz = zoneinfo.ZoneInfo(name)
        except zoneinfo.ZoneInfoNotFoundError, ValueError:
            tz = datetime.timezone.utc
        RobotPhoto.objects.filter(pk=photo.pk).update(
            photo_date=photo.created_at.astimezone(tz).date()
        )


class Migration(migrations.Migration):
    dependencies = [
        ("soccer", "0039_inspection_entry_categories"),
    ]

    operations = [
        migrations.AddField(
            model_name="robotphoto",
            name="slot",
            field=models.CharField(
                choices=[
                    ("top", "Top"),
                    ("front", "Front"),
                    ("bottom", "Bottom"),
                    ("other", "Other"),
                ],
                default="other",
                max_length=8,
            ),
        ),
        migrations.AddField(
            model_name="robotphoto",
            name="thumbnail",
            field=models.ImageField(
                blank=True, upload_to=robot_photo_thumb_path
            ),
        ),
        migrations.AddField(
            model_name="robotphoto",
            name="photo_date",
            field=models.DateField(null=True),
        ),
        migrations.RunPython(backfill_photo_date, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="robotphoto",
            name="photo_date",
            field=models.DateField(),
        ),
        migrations.AddConstraint(
            model_name="robotphoto",
            constraint=models.UniqueConstraint(
                condition=models.Q(("slot", "other"), _negated=True),
                fields=("robot", "photo_date", "slot"),
                name="soccer_robotphoto_slot_day_uniq",
            ),
        ),
    ]
