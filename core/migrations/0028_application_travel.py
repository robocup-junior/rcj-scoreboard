"""What the volunteer form asks about travel, and the trigger that clears it at the archive."""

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
CLEAR = """
    UPDATE core_person SET availability_note = '', travelling_with_team = FALSE,
        team_name = '', visa_letter = FALSE
    WHERE tournament_id = NEW.id AND retain_data_at IS NULL
        AND (availability_note <> '' OR travelling_with_team OR team_name <> '' OR visa_letter);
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


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0027_calendar_link_language"),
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
        migrations.RunPython(_archive_guards.restore, _archive_guards.suspend),
        migrations.RunPython(install, remove),
    ]
