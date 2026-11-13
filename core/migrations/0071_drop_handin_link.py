from django.db import migrations, models


def drop_handin_link(apps, schema_editor):
    """The link message is gone: its saved text goes, sent rows read as plain composed mail."""
    apps.get_model("core", "MailTemplate").objects.filter(purpose="handin_link").delete()
    apps.get_model("core", "OutboundEmail").objects.filter(kind="handin_link").update(
        kind="compose"
    )
    apps.get_model("core", "Mailing").objects.filter(purpose="handin_link").update(purpose="")


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0070_volunteer_review_fields"),
    ]

    operations = [
        migrations.RunPython(drop_handin_link, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="mailtemplate",
            name="purpose",
            field=models.CharField(
                blank=True,
                choices=[("handin_reminder", "Document reminder")],
                default="",
                max_length=24,
            ),
        ),
        migrations.AlterField(
            model_name="outboundemail",
            name="kind",
            field=models.CharField(
                choices=[
                    ("compose", "Composed by an organizer"),
                    ("welcome", "Welcome"),
                    ("reminder", "Reminder"),
                    ("change", "Change notice"),
                    ("follow_confirm", "Follow confirmation"),
                    ("handin_reminder", "Document reminder"),
                ],
                default="compose",
                max_length=20,
            ),
        ),
    ]
