"""What the models do not describe, carried over from the migrations before the reset (#556).

- The system mail templates hosts compose with out of the box (was core 0022, with the text of
  0074). Guarded on "no system templates yet", so it never touches an existing pool.
- Two indexes on django-auditlog's table (a model of another app, so no ``Meta.indexes``): the
  Activity log by tournament (was core 0027) and by the ids an entry involves (was core 0058).
  JSON expression indexes are Postgres-only; SQLite dev databases go without.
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
            '<p><a href="${portal_url}">Open your team portal</a> for documents '
            "and files.</p>"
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
            '<p><a href="${portal_url}">Submit your documents</a></p>'
        ),
    },
    {
        "name": "General announcement",
        "subject": "${tournament_name} update",
        "html_body": (
            "<p>Hi ${team_name},</p>"
            "<p>We have an update for ${league_name} teams at ${tournament_name}. "
            "Please check your team portal for the latest details.</p>"
            '<p><a href="${portal_url}">Open your team portal</a></p>'
        ),
    },
]

LOG_INDEXES = {
    "core_logentry_tournament_ts": (
        "auditlog_logentry ((additional_data -> 'tournament_id'), \"timestamp\" DESC)"
    ),
    "core_logentry_involves_gin": (
        "auditlog_logentry USING gin ((additional_data -> 'involves') jsonb_path_ops)"
    ),
}


def seed_system_mail_templates(apps, schema_editor):
    MailTemplate = apps.get_model("core", "MailTemplate")
    if MailTemplate.objects.filter(is_system=True).exists():
        return
    MailTemplate.objects.bulk_create(
        MailTemplate(tournament=None, is_system=True, **fields) for fields in SYSTEM_TEMPLATES
    )


def create_log_indexes(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        for name, target in LOG_INDEXES.items():
            schema_editor.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {target}")


def drop_log_indexes(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        for name in LOG_INDEXES:
            schema_editor.execute(f"DROP INDEX IF EXISTS {name}")


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0002_initial"),
        ("auditlog", "0017_add_actor_email"),
    ]

    operations = [
        migrations.RunPython(seed_system_mail_templates, migrations.RunPython.noop),
        migrations.RunPython(create_log_indexes, drop_log_indexes),
    ]
