"""Staff grants, excluded default role keys and join link role keys live on as roles (``0082``)."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("core", "0082_grants_to_roles")]

    operations = [
        migrations.DeleteModel(name="StaffGrant"),
        migrations.RemoveField(model_name="tournament", name="default_roles_excluded"),
        migrations.RemoveField(model_name="joinlink", name="role_keys"),
    ]
