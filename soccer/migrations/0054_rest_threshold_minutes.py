import django.core.validators
from django.db import migrations, models


def slots_to_minutes(apps, schema_editor):
    """Keep what each tournament had: its free slots, as the minutes of its default slot."""
    ScheduleTemplate = apps.get_model("soccer", "ScheduleTemplate")
    for template in ScheduleTemplate.objects.all():
        slot_minutes = round(template.default_match_duration.total_seconds() / 60)
        template.rest_threshold_minutes = min(template.rest_free_slots * slot_minutes, 240)
        template.save(update_fields=["rest_threshold_minutes"])


def minutes_to_slots(apps, schema_editor):
    ScheduleTemplate = apps.get_model("soccer", "ScheduleTemplate")
    for template in ScheduleTemplate.objects.all():
        slot_minutes = max(round(template.default_match_duration.total_seconds() / 60), 1)
        template.rest_free_slots = min(round(template.rest_threshold_minutes / slot_minutes), 5)
        template.save(update_fields=["rest_free_slots"])


class Migration(migrations.Migration):

    dependencies = [
        ("soccer", "0053_swiss_auto_pair_minimum_rest_labels"),
    ]

    operations = [
        migrations.AddField(
            model_name="scheduletemplate",
            name="rest_threshold_minutes",
            field=models.PositiveSmallIntegerField(
                default=30,
                help_text="Warn when a team would play two matches less than this many minutes apart, or when a match is created or moved to start less than this many minutes from now. Auto-place keeps teams this far apart. A warning never refuses anything: you confirm it with \"anyway\". 0 turns both warnings off.",
                validators=[django.core.validators.MaxValueValidator(240)],
                verbose_name="Dangerously close scheduling warning threshold (minutes)",
            ),
        ),
        migrations.RunPython(slots_to_minutes, minutes_to_slots),
        migrations.RemoveField(model_name="scheduletemplate", name="rest_free_slots"),
        migrations.AlterField(
            model_name="scheduletemplate",
            name="rest_suggest_candidates",
            field=models.BooleanField(default=True, help_text="When a match only fits by breaking a team's rest, list several slots to choose from, not just the earliest.", verbose_name="Suggest other slots when a match is dangerously close to another"),
        ),
        migrations.AlterField(
            model_name="scheduletemplate",
            name="rest_spread_evenly",
            field=models.BooleanField(default=True, help_text="Prefer the slot that hits teams with the fewest back-to-back matches so far.", verbose_name="Spread dangerously close matches evenly"),
        ),
    ]
