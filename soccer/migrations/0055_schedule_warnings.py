import django.core.validators
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("soccer", "0054_rest_threshold_minutes"),
    ]

    operations = [
        migrations.AddField(
            model_name="scheduletemplate",
            name="short_notice_minutes",
            field=models.PositiveSmallIntegerField(
                default=60,
                help_text="Warn when an item is created, moved or published to start within this many minutes from now. A change to something that starts this soon is also sent to the teams at once instead of waiting for the batching window. 0 turns it off.",
                validators=[django.core.validators.MaxValueValidator(1440)],
                verbose_name="Short-notice warning (minutes)",
            ),
        ),
        migrations.AddField(
            model_name="scheduletemplate",
            name="transition_minutes",
            field=models.PositiveSmallIntegerField(
                default=15,
                help_text="Warn when a team's non-match items (a briefing, an interview, a shift) leave less than this many minutes between them. 0 turns the warning off.",
                validators=[django.core.validators.MaxValueValidator(240)],
                verbose_name="Transition between a team's other items (minutes)",
            ),
        ),
        migrations.AlterField(
            model_name="scheduletemplate",
            name="rest_threshold_minutes",
            field=models.PositiveSmallIntegerField(
                default=30,
                help_text="Warn when a team would play two matches less than this many minutes apart. Auto-place keeps teams this far apart. A warning never refuses anything: you confirm it with \"anyway\". 0 turns the warning off.",
                validators=[django.core.validators.MaxValueValidator(240)],
                verbose_name="Rest between a team's matches (minutes)",
            ),
        ),
    ]
