"""Arrival and departure move from the bed request to the volunteer, with an answer of their own
for "I don't know yet"; the archive trigger clears them with the other travel answers."""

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
CLEAR_BEFORE = """
    UPDATE core_person SET availability_note = '', travelling_with_team = FALSE,
        team_name = '', visa_letter = FALSE
    WHERE tournament_id = NEW.id AND retain_data_at IS NULL
        AND (availability_note <> '' OR travelling_with_team OR team_name <> '' OR visa_letter);
"""
CLEAR = """
    UPDATE core_person SET availability_note = '', travelling_with_team = FALSE,
        team_name = '', visa_letter = FALSE, staying_with_team = NULL,
        arrival_at = NULL, departure_at = NULL,
        arrival_unknown = FALSE, departure_unknown = FALSE
    WHERE tournament_id = NEW.id AND retain_data_at IS NULL
        AND (availability_note <> '' OR travelling_with_team OR team_name <> '' OR visa_letter
            OR staying_with_team IS NOT NULL OR arrival_at IS NOT NULL
            OR departure_at IS NOT NULL OR arrival_unknown OR departure_unknown);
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
        ("core", "0028_application_travel"),
    ]

    operations = [
        migrations.RunPython(remove, install_before),
        migrations.RunPython(_archive_guards.suspend, _archive_guards.restore),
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
        migrations.RunPython(to_person, to_request),
        migrations.RemoveField(model_name="accommodationrequest", name="arrival_at"),
        migrations.RemoveField(model_name="accommodationrequest", name="departure_at"),
        migrations.RunPython(_archive_guards.restore, _archive_guards.suspend),
        migrations.RunPython(install, remove),
    ]
