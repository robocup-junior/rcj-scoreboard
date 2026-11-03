import django.core.validators
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("soccer", "0045_referee_staffing_pins_plan_settings"),
    ]

    operations = [
        migrations.AddField(
            model_name="match",
            name="importance_override",
            field=models.FloatField(
                blank=True,
                help_text=(
                    "How important the match is, 0 to 1, set by hand. Blank works it out from "
                    "the stage and the standings; 0.5 or more counts as important "
                    "(soccer.importance)."
                ),
                null=True,
                validators=[
                    django.core.validators.MinValueValidator(0.0),
                    django.core.validators.MaxValueValidator(1.0),
                ],
            ),
        ),
    ]
