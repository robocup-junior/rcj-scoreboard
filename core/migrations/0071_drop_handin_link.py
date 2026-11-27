from django.db import migrations, models


def drop_handin_link(apps, schema_editor):
    """The link message is gone: its saved text goes, sent rows read as plain composed mail."""
    from collections import Counter

    from core.activity import migration_audit

    templates = apps.get_model("core", "MailTemplate").objects.filter(purpose="handin_link")
    texts = Counter(t for t in templates.values_list("tournament_id", flat=True) if t)
    templates.delete()
    sent = apps.get_model("core", "OutboundEmail").objects.filter(kind="handin_link")
    messages = Counter(sent.values_list("tournament_id", flat=True))
    sent.update(kind="compose")
    apps.get_model("core", "Mailing").objects.filter(purpose="handin_link").update(purpose="")
    for tournament_id in sorted(set(texts) | set(messages)):
        migration_audit.summary(
            apps,
            tournament_id=tournament_id,
            changes={
                "handin_link_saved_texts": [texts[tournament_id], 0],
                "handin_link_messages_now_composed": [messages[tournament_id], 0],
            },
            note="The hand-in link message was removed: its saved text was deleted and its "
            "sent messages now read as composed messages",
            migration="core.0071_drop_handin_link",
        )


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
