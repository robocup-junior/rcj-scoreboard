"""Older servers don't know to clear symposium attendance when archiving."""

from django.db import migrations

from core.activity.migration_audit import summary


TRIGGER = """
    CREATE TRIGGER core_archive_symposium
    AFTER UPDATE OF is_archived ON core_tournament
    FOR EACH ROW WHEN (NOT OLD.is_archived AND NEW.is_archived)
"""
CLEAR = """
    UPDATE core_person SET symposium_attending = FALSE
    WHERE tournament_id = NEW.id AND retain_data_at IS NULL AND symposium_attending;
"""


def install(apps, editor):
    if editor.connection.vendor == "postgresql":
        editor.execute(f"""
            CREATE FUNCTION core_archive_symposium() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                {CLEAR}
                RETURN NULL;
            END;
            $$
        """)
        editor.execute(f"{TRIGGER} EXECUTE FUNCTION core_archive_symposium()")
    elif editor.connection.vendor == "sqlite":
        editor.execute(f"{TRIGGER} BEGIN {CLEAR} END")


def remove(apps, editor):
    if editor.connection.vendor == "postgresql":
        editor.execute("DROP TRIGGER core_archive_symposium ON core_tournament")
        editor.execute("DROP FUNCTION core_archive_symposium()")
    elif editor.connection.vendor == "sqlite":
        editor.execute("DROP TRIGGER core_archive_symposium")


def repair(apps, editor):
    people = apps.get_model("core", "Person").objects.using(editor.connection.alias).filter(
        tournament__is_archived=True, retain_data_at__isnull=True, symposium_attending=True
    )
    for pk in people.order_by().values_list("tournament_id", flat=True).distinct():
        count = people.filter(tournament_id=pk).update(symposium_attending=False)
        summary(
            apps,
            tournament_id=pk,
            changes={"Symposium answers without retention consent": [str(count), "0"]},
            note="Cleared symposium attendance left after archiving.",
            migration="core.0013_archive_registration",
        )


class Migration(migrations.Migration):
    dependencies = [("core", "0012_registration_delete")]
    operations = [
        migrations.RunPython(install, remove),
        migrations.RunPython(repair, migrations.RunPython.noop),
    ]
