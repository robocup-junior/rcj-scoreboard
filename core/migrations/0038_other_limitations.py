"""A volunteer's other limitations; the archive trigger clears them with the travel answers."""

import django.core.validators
from django.db import migrations, models

from . import _archive_guards

TRIGGER = """
    CREATE TRIGGER core_archive_application
    AFTER UPDATE OF is_archived ON core_tournament
    FOR EACH ROW WHEN (
        NOT OLD.is_archived AND NEW.is_archived AND NOT NEW.archived_without_deletion
    )
"""
CLEAR_BEFORE = """
    UPDATE core_person SET availability_note = '', travelling_with_team = FALSE,
        team_name = '', visa_letter = FALSE, staying_with_team = NULL,
        arrival_at = NULL, departure_at = NULL,
        arrival_unknown = FALSE, departure_unknown = FALSE
    WHERE tournament_id = NEW.id AND retain_data_at IS NULL
        AND (availability_note <> '' OR travelling_with_team OR team_name <> '' OR visa_letter
            OR staying_with_team IS NOT NULL OR arrival_at IS NOT NULL
            OR departure_at IS NOT NULL OR arrival_unknown OR departure_unknown);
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


def _install(editor, clear):
    if editor.connection.vendor == "postgresql":
        editor.execute(f"""
            CREATE FUNCTION core_archive_application() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                {clear}
                RETURN NULL;
            END;
            $$
        """)
        editor.execute(f"{TRIGGER} EXECUTE FUNCTION core_archive_application()")
    elif editor.connection.vendor == "sqlite":
        editor.execute(f"{TRIGGER} BEGIN {clear} END")


def install(apps, editor):
    _install(editor, CLEAR)


def install_before(apps, editor):
    _install(editor, CLEAR_BEFORE)


def remove(apps, editor):
    if editor.connection.vendor == "postgresql":
        editor.execute("DROP TRIGGER core_archive_application ON core_tournament")
        editor.execute("DROP FUNCTION core_archive_application()")
    elif editor.connection.vendor == "sqlite":
        editor.execute("DROP TRIGGER core_archive_application")


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0037_visa_letters"),
    ]

    operations = [
        migrations.RunPython(remove, install_before),
        migrations.RunPython(_archive_guards.suspend, _archive_guards.restore),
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
        migrations.RunPython(_archive_guards.restore, _archive_guards.suspend),
        migrations.RunPython(install, remove),
    ]
