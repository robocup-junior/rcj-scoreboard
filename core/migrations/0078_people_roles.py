"""People with roles (#553): a category says who its items need, and the people of a calendar
item carry their role.

- ``EventCategory.needs``: the stored ``interview`` categories get the seed's need (two
  interviewers); every other category starts with none.
- ``TeamEvent.staff_referees`` / ``staff_users`` keep their tables: the plain link tables become
  the through models ``TeamEventReferee`` / ``TeamEventUser`` (state only), which gain ``role``.
  Every existing row stays, with role "" (shown as Staff).
"""

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

from core.activity.migration_audit import summary

INTERVIEW_NEEDS = [{"role": "interviewer", "label": "Interviewer", "count": 2}]


def seed_interview_needs(apps, schema_editor):
    EventCategory = apps.get_model("core", "EventCategory")
    rows = list(EventCategory.objects.filter(key="interview"))
    for row in rows:
        if row.needs:
            continue
        row.needs = INTERVIEW_NEEDS
        row.save(update_fields=["needs"])
        summary(
            apps,
            tournament_id=row.tournament_id,
            changes={f"{row.label}: people needed": ["", "Interviewer x 2"]},
            note="Calendar item categories say who they need: interviews need two interviewers.",
            migration="core.0078_people_roles",
        )


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0077_teamevent_place_rooms"),
        ("soccer", "0069_drop_inspection_models"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="eventcategory",
            name="needs",
            field=models.JSONField(
                blank=True,
                default=list,
                help_text='Who an item of this category needs, as [{"role", "label", "count"}] '
                "(core.people.service): the role key, how it is shown, and how many.",
            ),
        ),
        migrations.RunPython(seed_interview_needs, migrations.RunPython.noop),
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.CreateModel(
                    name="TeamEventReferee",
                    fields=[
                        (
                            "id",
                            models.BigAutoField(
                                auto_created=True,
                                primary_key=True,
                                serialize=False,
                                verbose_name="ID",
                            ),
                        ),
                        (
                            "referee",
                            models.ForeignKey(
                                on_delete=django.db.models.deletion.CASCADE, to="soccer.referee"
                            ),
                        ),
                        (
                            "teamevent",
                            models.ForeignKey(
                                on_delete=django.db.models.deletion.CASCADE, to="core.teamevent"
                            ),
                        ),
                    ],
                    options={
                        "db_table": "core_teamevent_staff_referees",
                        "verbose_name": "referee on a calendar item",
                        "unique_together": {("teamevent", "referee")},
                    },
                ),
                migrations.AlterField(
                    model_name="teamevent",
                    name="staff_referees",
                    field=models.ManyToManyField(
                        blank=True,
                        help_text="Referees running this calendar item. It appears on their schedule.",
                        related_name="team_events",
                        through="core.TeamEventReferee",
                        to="soccer.referee",
                    ),
                ),
                migrations.CreateModel(
                    name="TeamEventUser",
                    fields=[
                        (
                            "id",
                            models.BigAutoField(
                                auto_created=True,
                                primary_key=True,
                                serialize=False,
                                verbose_name="ID",
                            ),
                        ),
                        (
                            "teamevent",
                            models.ForeignKey(
                                on_delete=django.db.models.deletion.CASCADE, to="core.teamevent"
                            ),
                        ),
                        (
                            "user",
                            models.ForeignKey(
                                on_delete=django.db.models.deletion.CASCADE,
                                to=settings.AUTH_USER_MODEL,
                            ),
                        ),
                    ],
                    options={
                        "db_table": "core_teamevent_staff_users",
                        "verbose_name": "person on a calendar item",
                        "unique_together": {("teamevent", "user")},
                    },
                ),
                migrations.AlterField(
                    model_name="teamevent",
                    name="staff_users",
                    field=models.ManyToManyField(
                        blank=True,
                        help_text="Other people with an account who run this calendar item. It "
                        "appears on their schedule.",
                        related_name="team_events",
                        through="core.TeamEventUser",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            database_operations=[],
        ),
        migrations.AddField(
            model_name="teameventreferee",
            name="role",
            field=models.CharField(blank=True, default="", max_length=60),
        ),
        migrations.AddField(
            model_name="teameventuser",
            name="role",
            field=models.CharField(blank=True, default="", max_length=60),
        ),
    ]
