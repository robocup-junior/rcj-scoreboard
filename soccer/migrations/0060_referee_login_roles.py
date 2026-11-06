from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("soccer", "0061_remove_module_type"),
    ]

    operations = [
        migrations.AddField(
            model_name="referee",
            name="login_roles",
            field=models.JSONField(
                blank=True,
                default=None,
                help_text=(
                    "Staff role keys the host ticked for this person; granted when the login "
                    "email links to an account. Empty (null) means the tournament's default roles."
                ),
                null=True,
            ),
        ),
    ]
