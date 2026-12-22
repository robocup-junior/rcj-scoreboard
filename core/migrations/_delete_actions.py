"""Give older application versions the same delete semantics as Django's collector.

Only for new relations unknown to the older collector. This does not run Django signals.
"""

from django.db import models


def set_delete_actions(apps, editor, relations, *, restore=False):
    if editor.connection.vendor != "postgresql":
        return
    # CreateModel defers its foreign keys until the end of the migration. Install them
    # before looking up the constraint names in this same migration.
    for sql in editor.deferred_sql:
        editor.execute(sql)
    editor.deferred_sql.clear()
    quote = editor.quote_name
    actions = {models.CASCADE: "CASCADE", models.SET_NULL: "SET NULL"}
    for model_name, fields in relations.items():
        model = apps.get_model("core", model_name)
        table = model._meta.db_table
        with editor.connection.cursor() as cursor:
            constraints = editor.connection.introspection.get_constraints(cursor, table)
        changes = []
        for name in fields:
            field = model._meta.get_field(name)
            (key,) = (
                key for key, info in constraints.items()
                if info["columns"] == [field.column] and info["foreign_key"]
            )
            target, column = constraints[key]["foreign_key"]
            action = "NO ACTION" if restore else actions[field.remote_field.on_delete]
            changes.append(
                f"DROP CONSTRAINT {quote(key)}, ADD CONSTRAINT {quote(key)} "
                f"FOREIGN KEY ({quote(field.column)}) REFERENCES {quote(target)} ({quote(column)}) "
                f"ON DELETE {action} DEFERRABLE INITIALLY DEFERRED"
            )
        editor.execute(f"ALTER TABLE {quote(table)} " + ", ".join(changes))
