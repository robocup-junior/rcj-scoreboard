from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("soccer", "0058_inspection_mode"),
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
