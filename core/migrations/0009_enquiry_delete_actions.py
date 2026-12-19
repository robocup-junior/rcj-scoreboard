"""Let workers predating enquiries delete parents without collecting the new relations."""

from django.db import migrations, models


def _replace_foreign_keys(apps, schema_editor, *, restore=False):
    connection = schema_editor.connection
    if connection.vendor != "postgresql":
        return

    quote = schema_editor.quote_name
    actions = {models.CASCADE: "CASCADE", models.SET_NULL: "SET NULL"}
    with connection.cursor() as cursor:
        for name in ("Enquiry", "EnquiryMailbox", "EnquiryMessage"):
            model = apps.get_model("core", name)
            table = model._meta.db_table
            constraints = connection.introspection.get_constraints(cursor, table)
            foreign_keys = {
                info["columns"][0]: key for key, info in constraints.items() if info["foreign_key"]
            }
            for field in model._meta.local_fields:
                if not isinstance(field, models.ForeignKey):
                    continue
                constraint = quote(foreign_keys[field.column])
                target = field.target_field
                action = "NO ACTION" if restore else actions[field.remote_field.on_delete]
                schema_editor.execute(
                    f"ALTER TABLE {quote(table)} DROP CONSTRAINT {constraint}, "
                    f"ADD CONSTRAINT {constraint} FOREIGN KEY ({quote(field.column)}) "
                    f"REFERENCES {quote(target.model._meta.db_table)} ({quote(target.column)}) "
                    f"ON DELETE {action} DEFERRABLE INITIALLY DEFERRED"
                )


def restore_django_constraints(apps, schema_editor):
    _replace_foreign_keys(apps, schema_editor, restore=True)


class Migration(migrations.Migration):
    dependencies = [("core", "0008_enquiries")]
    operations = [migrations.RunPython(_replace_foreign_keys, restore_django_constraints)]
