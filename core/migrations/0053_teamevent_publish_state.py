"""Events get the publish state matches have (P-C19): ``published_at``, ``published_snapshot`` and
a ``public`` tick replace ``visibility`` (draft / teams / public)."""

import datetime

from django.db import migrations, models


def _snapshot(event):
    return {
        "name": event.name,
        "start": event.starts_at.astimezone(datetime.UTC).isoformat(),
        "end": event.ends_at.astimezone(datetime.UTC).isoformat(),
        "place": event.place,
        "tables": sorted(f.pk for f in event.fields.all()),
        "status": event.status,
        "scope": {
            "disciplines": [d for d in event.disciplines.split(",") if d],
            "leagues": sorted(lg.pk for lg in event.leagues.all()),
            "teams": sorted(t.pk for t in event.teams.all()),
        },
        "people": {
            "referees": sorted(r.pk for r in event.staff_referees.all()),
            "users": sorted(u.pk for u in event.staff_users.all()),
        },
        "public": event.visibility == "public",
    }


def visibility_to_publish_state(apps, schema_editor):
    """Draft stays draft; "teams" and "public" are published as they stand (a snapshot of the
    saved values), and "public" also ticks Public."""
    TeamEvent = apps.get_model("core", "TeamEvent")
    for event in TeamEvent.objects.exclude(visibility="draft").iterator():
        event.published_at = event.updated_at
        event.published_snapshot = _snapshot(event)
        event.public = event.visibility == "public"
        event.save(update_fields=["published_at", "published_snapshot", "public"])


def publish_state_to_visibility(apps, schema_editor):
    TeamEvent = apps.get_model("core", "TeamEvent")
    TeamEvent.objects.filter(published_at__isnull=False, public=True).update(visibility="public")
    TeamEvent.objects.filter(published_at__isnull=False, public=False).update(visibility="teams")


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0052_teamevent_fields"),
    ]

    operations = [
        migrations.AddField(
            model_name="teamevent",
            name="published_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="teamevent",
            name="published_snapshot",
            field=models.JSONField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="teamevent",
            name="public",
            field=models.BooleanField(
                default=False,
                help_text="Also shown on the public calendar and the tournament home page. The first category gives the default.",
            ),
        ),
        migrations.RunPython(visibility_to_publish_state, publish_state_to_visibility),
        migrations.RemoveConstraint(model_name="teamevent", name="core_teamevent_visibility_valid"),
        migrations.RemoveField(model_name="teamevent", name="visibility"),
    ]
