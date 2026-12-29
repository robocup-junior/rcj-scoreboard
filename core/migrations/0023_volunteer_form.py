"""The volunteer form asks for the journey, a visa letter and other limitations. Arrival and
departure move from the bed request to the volunteer, and a trigger clears the travel answers and
the limitations at the archive."""

import django.core.validators
from django.db import migrations, models

from . import _archive_guards

TIMES = ("arrival_at", "departure_at")
TRIGGER = """
    CREATE TRIGGER core_archive_application
    AFTER UPDATE OF is_archived ON core_tournament
    FOR EACH ROW WHEN (
        NOT OLD.is_archived AND NEW.is_archived AND NOT NEW.archived_without_deletion
    )
"""
CLEAR = """
    UPDATE core_person SET availability_note = '', travelling_with_team = FALSE,
        team_name = '', visa_letter = FALSE, staying_with_team = NULL,
        arrival_at = NULL, departure_at = NULL,
        arrival_unknown = FALSE, departure_unknown = FALSE,
        other_limitations = ''
    WHERE tournament_id = NEW.id AND retain_data_at IS NULL
        AND (availability_note <> '' OR travelling_with_team OR team_name <> '' OR visa_letter
            OR staying_with_team IS NOT NULL OR arrival_at IS NOT NULL
            OR departure_at IS NOT NULL OR arrival_unknown OR departure_unknown
            OR other_limitations <> '');
"""


def install(apps, editor):
    if editor.connection.vendor == "postgresql":
        editor.execute(f"""
            CREATE FUNCTION core_archive_application() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                {CLEAR}
                RETURN NULL;
            END;
            $$
        """)
        editor.execute(f"{TRIGGER} EXECUTE FUNCTION core_archive_application()")
    elif editor.connection.vendor == "sqlite":
        editor.execute(f"{TRIGGER} BEGIN {CLEAR} END")


def remove(apps, editor):
    if editor.connection.vendor == "postgresql":
        editor.execute("DROP TRIGGER core_archive_application ON core_tournament")
        editor.execute("DROP FUNCTION core_archive_application()")
    elif editor.connection.vendor == "sqlite":
        editor.execute("DROP TRIGGER core_archive_application")


def _copy(source, target, key, target_key):
    for row in source.exclude(arrival_at=None, departure_at=None).values(key, *TIMES):
        target.filter(**{target_key: row[key]}).update(**{name: row[name] for name in TIMES})


def to_person(apps, editor):
    requests = apps.get_model("core", "AccommodationRequest").objects
    _copy(requests, apps.get_model("core", "Person").objects, "person_id", "pk")


def to_request(apps, editor):
    """Back: only a volunteer who asked for a bed has a place for the times."""
    requests = apps.get_model("core", "AccommodationRequest").objects
    people = apps.get_model("core", "Person").objects.filter(accommodation__isnull=False)
    _copy(people, requests, "pk", "person_id")


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0022_languages"),
    ]

    operations = [
        migrations.RunPython(_archive_guards.suspend, _archive_guards.restore),
        migrations.AddField(
            model_name="person",
            name="availability_note",
            field=models.TextField(
                blank=True,
                db_default="",
                default="",
                help_text="What they wrote about their days, on the volunteer form.",
                max_length=500,
                validators=[django.core.validators.MaxLengthValidator(500)],
            ),
        ),
        migrations.AddField(
            model_name="person",
            name="travelling_with_team",
            field=models.BooleanField(db_default=False, default=False),
        ),
        migrations.AddField(
            model_name="person",
            name="team_name",
            field=models.CharField(
                blank=True,
                db_default="",
                default="",
                help_text="The competing team they travel with, as they typed it.",
                max_length=100,
            ),
        ),
        migrations.AddField(
            model_name="person",
            name="visa_letter",
            field=models.BooleanField(
                db_default=False,
                default=False,
                help_text="They need a visa invitation letter (international tournaments).",
            ),
        ),
        migrations.AlterField(
            model_name="person",
            name="gender",
            field=models.CharField(
                blank=True,
                choices=[("male", "Male"), ("female", "Female"), ("unisex", "Other")],
                default="",
                max_length=10,
            ),
        ),
        migrations.AddField(
            model_name="person",
            name="staying_with_team",
            field=models.BooleanField(
                blank=True,
                help_text="Whether they stay in the same place as that team; empty: not answered.",
                null=True,
            ),
        ),
        migrations.AddField(
            model_name="person",
            name="arrival_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="person",
            name="departure_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="person",
            name="arrival_unknown",
            field=models.BooleanField(
                db_default=False,
                default=False,
                help_text="They said they do not know yet when they arrive.",
            ),
        ),
        migrations.AddField(
            model_name="person",
            name="departure_unknown",
            field=models.BooleanField(
                db_default=False,
                default=False,
                help_text="They said they do not know yet when they leave.",
            ),
        ),
        migrations.AddField(
            model_name='person',
            name='application_changed_at',
            field=models.DateTimeField(blank=True, help_text='When the volunteer last sent their application again with something changed.', null=True),
        ),
        migrations.AddField(
            model_name='person',
            name='application_changed_parts',
            field=models.JSONField(blank=True, db_default=models.Value([], models.JSONField()), default=list, help_text='The parts that change touched (core.people.updates.PARTS), without their values.'),
        ),
        migrations.AddField(
            model_name='person',
            name='other_limitations',
            field=models.TextField(blank=True, db_default='', default='', help_text='Limitations besides food (mobility, hearing, vision), asked with the diet.', max_length=500, validators=[django.core.validators.MaxLengthValidator(500)]),
        ),
        migrations.AlterField(
            model_name='person',
            name='dietary_note',
            field=models.CharField(blank=True, db_default='', default='', help_text='What they added to the list, separated by commas.', max_length=200, verbose_name='Own dietary entries'),
        ),
        migrations.AlterField(
            model_name='tournament',
            name='asks_dietary',
            field=models.BooleanField(db_default=False, default=False, help_text='On: the volunteer form asks for them. Only the organizers and those who manage the volunteers see them; the caterer gets counts of the dietary requirements without names.', verbose_name='Ask for dietary requirements and other limitations'),
        ),
        migrations.AlterField(
            model_name='applicationdecision',
            name='action',
            field=models.CharField(choices=[('approve', 'Approved'), ('confirm', 'Confirmed'), ('peer_approve', 'Approved by a volunteer'), ('veto', 'Vetoed'), ('lift_veto', 'Veto lifted'), ('hold_expired', 'Hold expired'), ('changed', 'Changed by the volunteer, the hold ended')], max_length=12),
        ),
        migrations.RunPython(to_person, to_request),
        migrations.RemoveField(model_name="accommodationrequest", name="arrival_at"),
        migrations.RemoveField(model_name="accommodationrequest", name="departure_at"),
        migrations.RunPython(_archive_guards.restore, _archive_guards.suspend),
        migrations.RunPython(install, remove),
    ]
