"""Creates the hand-in mail texts (Mail -> Templates) for every tournament that already has
documents; new ones get them when their first document is created (``documents.models``)."""

from django.db import migrations

from core.migration_audit import summary
from core.mail_texts import DEFAULTS


def _create_texts(apps, schema_editor):
    Document = apps.get_model("documents", "Document")
    MailTemplate = apps.get_model("core", "MailTemplate")
    for tournament_id in sorted(Document.objects.values_list("tournament_id", flat=True).distinct()):
        have = set(
            MailTemplate.objects.filter(tournament_id=tournament_id)
            .exclude(purpose="")
            .values_list("purpose", flat=True)
        )
        made = []
        for purpose, (name, subject, html) in DEFAULTS.items():
            if purpose not in have:
                MailTemplate.objects.create(
                    tournament_id=tournament_id,
                    name=name,
                    subject=subject,
                    html_body=html,
                    purpose=purpose,
                )
                made.append(name)
        if made:
            summary(
                apps,
                tournament_id=tournament_id,
                changes={"mail templates": ["", ", ".join(made)]},
                note=f"Added the hand-in mail text(s) to Mail > Templates: {', '.join(made)}.",
                migration="documents.0012_handin_mail_texts",
            )


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0065_qualify_override"),
        ("documents", "0011_drop_document_enabled"),
    ]

    operations = [migrations.RunPython(_create_texts, migrations.RunPython.noop)]
