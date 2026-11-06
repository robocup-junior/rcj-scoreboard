"""Events have no lead time of their own any more (P-C16): rules exist, so an event's own
"N minutes before" becomes its item rule (``event:<pk>``) and the column goes."""

from django.db import migrations


def lead_to_item_rules(apps, schema_editor):
    TeamEvent = apps.get_model("core", "TeamEvent")
    ReminderRule = apps.get_model("core", "ReminderRule")
    for event in TeamEvent.objects.exclude(reminder_lead_minutes__isnull=True).iterator():
        ReminderRule.objects.update_or_create(
            tournament_id=event.tournament_id,
            category="",
            discipline="",
            league=None,
            team=None,
            item_key=f"event:{event.pk}",
            defaults={"reminders": [{"before": event.reminder_lead_minutes}], "minimum": []},
        )


def item_rules_to_lead(apps, schema_editor):
    TeamEvent = apps.get_model("core", "TeamEvent")
    ReminderRule = apps.get_model("core", "ReminderRule")
    for rule in ReminderRule.objects.filter(item_key__startswith="event:"):
        befores = [e["before"] for e in rule.reminders if "before" in e]
        pk = rule.item_key.partition(":")[2]
        if befores and pk.isdigit():
            TeamEvent.objects.filter(pk=int(pk)).update(reminder_lead_minutes=max(befores))


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0053_teamevent_publish_state"),
    ]

    operations = [
        migrations.RunPython(lead_to_item_rules, item_rules_to_lead),
        migrations.RemoveField(model_name="teamevent", name="reminder_lead_minutes"),
    ]
