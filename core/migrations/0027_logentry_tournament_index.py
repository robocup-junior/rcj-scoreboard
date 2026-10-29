from django.db import migrations

INDEX = "core_logentry_tournament_ts"


def create_index(apps, schema_editor):
    # JSON expression indexes are Postgres-only; SQLite dev databases go without.
    if schema_editor.connection.vendor == "postgresql":
        # A failed concurrent build leaves an invalid index that IF NOT EXISTS would keep.
        with schema_editor.connection.cursor() as cursor:
            cursor.execute(
                "SELECT 1 FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
                "WHERE c.relname = %s AND NOT i.indisvalid",
                [INDEX],
            )
            if cursor.fetchone():
                schema_editor.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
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
        ("core", "0026_remove_editor_membership"),
        ("auditlog", "0017_add_actor_email"),
    ]

    operations = [migrations.RunPython(create_index, drop_index)]
