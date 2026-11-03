"""Publishing model (2026-11-03): team events use the two-level vocabulary.

Team events were draft / teams / public. Now internal / published: ``draft`` becomes
``internal``; ``teams`` and ``public`` both become ``published`` (the public schedule is
reached only while the tournament is public).
"""

from django.db import migrations, models


def to_two_levels(apps, schema_editor):
    TeamEvent = apps.get_model("core", "TeamEvent")
    TeamEvent.objects.filter(visibility="draft").update(visibility="internal")
    TeamEvent.objects.filter(visibility__in=["teams", "public"]).update(visibility="published")


def to_three_levels(apps, schema_editor):
    TeamEvent = apps.get_model("core", "TeamEvent")
    TeamEvent.objects.filter(visibility="internal").update(visibility="draft")
    TeamEvent.objects.filter(visibility="published").update(visibility="public")


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0059_referees_may_decide_requests"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="teamevent",
            name="core_teamevent_visibility_valid",
        ),
        migrations.AlterField(
            model_name="teamevent",
            name="visibility",
            field=models.CharField(
                choices=[
                    ("internal", "Internal (staff only)"),
                    (
                        "published",
                        "Published (teams, notifications, calendars, public schedule)",
                    ),
                ],
                default="internal",
                max_length=10,
            ),
        ),
        migrations.RunPython(to_two_levels, to_three_levels),
        migrations.AddConstraint(
            model_name="teamevent",
            constraint=models.CheckConstraint(
                condition=models.Q(visibility__in=["internal", "published"]),
                name="core_teamevent_visibility_valid",
            ),
        ),
    ]
