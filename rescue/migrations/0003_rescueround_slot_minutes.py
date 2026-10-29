import django.core.validators
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("rescue", "0002_rescuedocumentreviewer_via_grant"),
    ]

    operations = [
        migrations.AddField(
            model_name="rescueround",
            name="slot_minutes",
            field=models.PositiveSmallIntegerField(
                default=12,
                help_text=(
                    "How long a run of this round takes on the schedule, in minutes. The "
                    "schedule generator sets it; team events use it to see whether they "
                    "overlap a run."
                ),
                validators=[
                    django.core.validators.MinValueValidator(1),
                    django.core.validators.MaxValueValidator(480),
                ],
            ),
        ),
    ]
