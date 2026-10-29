from django.db import migrations

INDEX = "core_logentry_involves_gin"


def create_index(apps, schema_editor):
    # A JSON expression GIN index is Postgres-only; SQLite dev databases go without.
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
        # Only ``involves`` is indexed (not the whole field, which would also index the
        # ``unchanged`` record of every update entry).
        schema_editor.execute(
            f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {INDEX} ON auditlog_logentry "
            "USING gin ((additional_data -> 'involves') jsonb_path_ops)"
        )


def drop_index(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")


class Migration(migrations.Migration):
    """Index the ids an Activity entry involves, for the league / team / referee / field
    filters (#399). CONCURRENTLY keeps the log table writable while the index builds."""

    atomic = False

    dependencies = [
        ("core", "0046_teamcontact_messaging"),
        ("auditlog", "0017_add_actor_email"),
    ]

    operations = [migrations.RunPython(create_index, drop_index)]
