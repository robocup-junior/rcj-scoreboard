"""An archive by a pre-onsite worker must not leave dietary requirements behind.

Both archive paths save the tournament last. A current worker has already cleared the
fields through audited saves, so the trigger then updates no rows.
"""

from django.db import migrations

from core.activity.migration_audit import summary


TRIGGER = """
    CREATE TRIGGER core_archive_diet
    AFTER UPDATE OF is_archived ON core_tournament
    FOR EACH ROW WHEN (NOT OLD.is_archived AND NEW.is_archived)
"""
CLEAR_DIET = """
    UPDATE core_person SET dietary = '[]', dietary_note = ''
    WHERE tournament_id = NEW.id AND retain_data_at IS NULL
      AND (dietary <> '[]' OR dietary_note <> '');
"""


def install_guard(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute(f"""
            CREATE FUNCTION core_archive_diet() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                {CLEAR_DIET}
                RETURN NULL;
            END;
            $$
        """)
        schema_editor.execute(f"{TRIGGER} EXECUTE FUNCTION core_archive_diet()")
    elif schema_editor.connection.vendor == "sqlite":
        schema_editor.execute(f"{TRIGGER} BEGIN {CLEAR_DIET} END")


def remove_guard(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute("DROP TRIGGER core_archive_diet ON core_tournament")
        schema_editor.execute("DROP FUNCTION core_archive_diet()")
    elif schema_editor.connection.vendor == "sqlite":
        schema_editor.execute("DROP TRIGGER core_archive_diet")


def repair_archives(apps, schema_editor):
    Person = apps.get_model("core", "Person")
    leftovers = (
        Person.objects.using(schema_editor.connection.alias)
        .filter(tournament__is_archived=True, retain_data_at__isnull=True)
        .exclude(dietary=[], dietary_note="")
    )
    for tournament_id in leftovers.order_by().values_list("tournament_id", flat=True).distinct():
        count = leftovers.filter(tournament_id=tournament_id).update(dietary=[], dietary_note="")
        summary(
            apps,
            tournament_id=tournament_id,
            changes={"Volunteers with dietary data but no retention consent": [str(count), "0"]},
            note="Cleared dietary requirements and notes left after archiving.",
            migration="core.0011_archive_diet",
        )


class Migration(migrations.Migration):
    dependencies = [("core", "0010_onsite")]

    # Install first so an archive cannot slip between the repair and the guard.
    operations = [
        migrations.RunPython(install_guard, remove_guard),
        migrations.RunPython(repair_archives, migrations.RunPython.noop),
    ]
