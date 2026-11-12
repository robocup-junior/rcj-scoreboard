import logging

from django.db import OperationalError, migrations

logger = logging.getLogger(__name__)

INDEX = "core_logentry_involves_gin"
# A start must never hang on this index (it runs inside ``migrate`` before gunicorn): waiting
# for a lock or building for longer than this gives up. The index only speeds the Activity
# filters up; the page works without it. See docs/deploy.md for building it by hand.
LOCK_TIMEOUT = "5s"
BUILD_TIMEOUT = "180s"


def _build(schema_editor):
    execute = schema_editor.execute
    # A failed concurrent build leaves an invalid index that IF NOT EXISTS would keep.
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            "SELECT 1 FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
            "WHERE c.relname = %s AND NOT i.indisvalid",
            [INDEX],
        )
        if cursor.fetchone():
            execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
    # Only ``involves`` is indexed (not the whole field, which would also index the
    # ``unchanged`` record of every update entry).
    execute(
        f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {INDEX} ON auditlog_logentry "
        "USING gin ((additional_data -> 'involves') jsonb_path_ops)"
    )


def create_index(apps, schema_editor):
    # A JSON expression GIN index is Postgres-only; SQLite dev databases go without.
    if schema_editor.connection.vendor != "postgresql":
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(f"SET lock_timeout = '{LOCK_TIMEOUT}'")
        cursor.execute(f"SET statement_timeout = '{BUILD_TIMEOUT}'")
    try:
        _build(schema_editor)
    except OperationalError as exc:
        logger.warning(
            "core 0058: the %s index was not built (%s); start continues without it. "
            "Build it by hand, see docs/deploy.md.",
            INDEX,
            exc,
        )
        try:  # an unfinished concurrent build leaves an invalid index behind
            schema_editor.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
        except OperationalError:
            pass
    finally:
        with schema_editor.connection.cursor() as cursor:
            cursor.execute("RESET lock_timeout")
            cursor.execute("RESET statement_timeout")


def drop_index(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")


class Migration(migrations.Migration):
    """Index the ids an Activity entry involves, for the league / team / referee / field
    filters (#399). CONCURRENTLY keeps the log table writable while the index builds."""

    atomic = False

    dependencies = [
        ("core", "0057_teamcontact_messaging"),
        ("auditlog", "0017_add_actor_email"),
    ]

    operations = [migrations.RunPython(create_index, drop_index)]
