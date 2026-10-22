"""Seed a small pool of system MailTemplate rows (migration plan Phase 4/5
§E) so hosts have something to compose with out of the box.

Deliberately minimal -- 3 templates referencing ``${team_name}``/
``${portal_url}``, not a verbatim port of the source's 10-file template
pool (6 system-triggered + 4 compose-time picks). Guarded on "no system
templates exist yet", so it is a no-op on any database that has already
been seeded (or where a host has since edited the pool -- these rows are
plain data after creation, not re-synced).
"""

from django.db import migrations

SYSTEM_TEMPLATES = [
    {
        "name": "Team registration confirmation",
        "subject": "You're registered — ${tournament_name}",
        "html_body": (
            "<p>Hi ${team_name},</p>"
            "<p>Your team is registered for <strong>${tournament_name}</strong> "
            "(${league_name}). We'll be in touch with schedule and venue details "
            "closer to the event.</p>"
            "<p><a href=\"${portal_url}\">Open your team portal</a> for documents, "
            "surveys, and file uploads.</p>"
        ),
    },
    {
        "name": "Document submission reminder",
        "subject": "Reminder: documents due soon — ${tournament_name}",
        "html_body": (
            "<p>Hi ${team_name},</p>"
            "<p>This is a reminder that your required document submissions for "
            "${tournament_name} are due soon. Please submit them via your team "
            "portal as soon as possible.</p>"
            "<p><a href=\"${portal_url}\">Submit your documents</a></p>"
        ),
    },
    {
        "name": "General announcement",
        "subject": "${tournament_name} update",
        "html_body": (
            "<p>Hi ${team_name},</p>"
            "<p>We have an update for ${league_name} teams at ${tournament_name}. "
            "Please check your team portal for the latest details.</p>"
            "<p><a href=\"${portal_url}\">Open your team portal</a></p>"
        ),
    },
]


def seed_system_mail_templates(apps, schema_editor):
    MailTemplate = apps.get_model("core", "MailTemplate")
    if MailTemplate.objects.filter(is_system=True).exists():
        return
    MailTemplate.objects.bulk_create(
        MailTemplate(tournament=None, is_system=True, **fields) for fields in SYSTEM_TEMPLATES
    )


def unseed_system_mail_templates(apps, schema_editor):
    MailTemplate = apps.get_model("core", "MailTemplate")
    MailTemplate.objects.filter(
        is_system=True, name__in=[t["name"] for t in SYSTEM_TEMPLATES]
    ).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0021_mailtemplate_outboundemail"),
    ]

    operations = [
        migrations.RunPython(seed_system_mail_templates, unseed_system_mail_templates),
    ]
