"""One "Minimum rest before match" setting (ST-03, Q-THRESHOLD a).

``rest_threshold_minutes`` now also drives what ``short_notice_minutes`` did; the second setting
goes. A tournament that changed one of the two from its default keeps that number (the larger
when it changed both); one that changed neither keeps the new default of 30 (not the old short-
notice default of 60). One audit summary entry per tournament whose number changed."""

from django.db import migrations

REST_DEFAULT = 30
NOTICE_DEFAULT = 60


def merge_settings(apps, schema_editor):
    from core.activity import migration_audit

    ScheduleTemplate = apps.get_model("soccer", "ScheduleTemplate")
    for template in ScheduleTemplate.objects.all():
        changed = [
            value
            for value, default in (
                (template.rest_threshold_minutes, REST_DEFAULT),
                (template.short_notice_minutes, NOTICE_DEFAULT),
            )
            if value != default
        ]
        keep = max(changed) if changed else REST_DEFAULT
        if keep == template.rest_threshold_minutes:
            continue
        before = template.rest_threshold_minutes
        template.rest_threshold_minutes = keep
        template.save(update_fields=["rest_threshold_minutes"])
        migration_audit.summary(
            apps,
            tournament_id=template.tournament_id,
            changes={"minimum_rest_before_match": [str(before), str(keep)]},
            note=f"Minimum rest before match {before} to {keep} minutes (short-notice warning merged in)",
            migration="soccer.0056_one_rest_threshold",
        )


class Migration(migrations.Migration):

    dependencies = [
        ("soccer", "0055_schedule_warnings"),
        ("core", "0044_outboundemail_types"),
        ("auditlog", "0017_add_actor_email"),
        ("contenttypes", "0002_remove_content_type_name"),
    ]

    operations = [
        migrations.RunPython(merge_settings, migrations.RunPython.noop),
        migrations.RemoveField(model_name="scheduletemplate", name="short_notice_minutes"),
    ]
