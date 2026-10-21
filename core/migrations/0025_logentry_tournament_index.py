from django.db import migrations

INDEX = "core_logentry_tournament_ts"


def create_index(apps, schema_editor):
    # JSON expression indexes are Postgres-only; SQLite dev databases go without.
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute(
            f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {INDEX} ON auditlog_logentry "
            "((additional_data -> 'tournament_id'), \"timestamp\" DESC)"
        )


def drop_index(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")


class Migration(migrations.Migration):
    """Index audit entries by tournament for the host Activity log.

    CONCURRENTLY keeps the log table writable while the index builds, so score saves
    don't wait on the deploy. It can't run inside a transaction, hence ``atomic = False``.
    """

    atomic = False

    dependencies = [
        ("core", "0024_rename_venue_to_field"),
        ("auditlog", "0017_add_actor_email"),
    ]

    operations = [migrations.RunPython(create_index, drop_index)]
