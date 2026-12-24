"""SQLite rebuilds tables to add fields. A trigger on the tournament can block the
rename of the new person table, and rebuilding the tournament drops its triggers.
Bracket the rebuilds in one migration so reversal restores the same guards too.
"""

def suspend(apps, editor):
    if editor.connection.vendor != "sqlite":
        return
    with editor.connection.cursor() as cursor:
        cursor.execute(
            "SELECT name, sql FROM sqlite_master WHERE type = 'trigger' "
            "AND name IN ('core_archive_diet', 'core_archive_symposium', "
            "'core_archive_application')"
        )
        editor.archive_guards = cursor.fetchall()
    for name, _ in editor.archive_guards:
        editor.execute(f"DROP TRIGGER {editor.quote_name(name)}")


def restore(apps, editor):
    if editor.connection.vendor == "sqlite":
        for _, sql in editor.archive_guards:
            editor.execute(sql)
