"""The seeded "Team registration confirmation" text no longer mentions surveys.

Migration 0022 was edited after it ran on existing databases, so their system row still
reads "for documents, surveys, and file uploads". Update only a row whose text is still the
old default; a host's own edit stays.
"""

from django.db import migrations

OLD = (
    '<p><a href="${portal_url}">Open your team portal</a> for documents, '
    "surveys, and file uploads.</p>"
)
NEW = '<p><a href="${portal_url}">Open your team portal</a> for documents and files.</p>'


def _swap(old, new):
    def run(apps, schema_editor):
        MailTemplate = apps.get_model("core", "MailTemplate")
        for template in MailTemplate.objects.filter(is_system=True, html_body__contains=old):
            template.html_body = template.html_body.replace(old, new)
            template.save(update_fields=["html_body"])

    return run


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0073_outboundemail_review_digest_kind"),
    ]

    operations = [
        migrations.RunPython(_swap(OLD, NEW), _swap(NEW, OLD)),
    ]
