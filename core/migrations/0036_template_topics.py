from django.db import migrations, models

from core.activity.migration_audit import summary

#: What 0034 noted in its audit entry of a tournament for each edited text it made a template.
MADE_BY = "core.0034_registration_and_accommodation"
TOPICS = {"bed_declined": "accommodation", "visa_letter": "registration"}


def volunteer_topics(apps, schema_editor):
    """The templates that are known to be for volunteers: a role's own acceptance email, and the
    texts 0034 made a template of (by the name it noted, while one template alone has it that no
    person made)."""
    Template = apps.get_model("core", "MailTemplate")
    changes: dict[int, dict] = {}

    def move(template, topic):
        Template.objects.filter(pk=template.pk).update(topic=topic)
        changes.setdefault(template.tournament_id, {})[f"purpose of template {template.name}"] = [
            "teams",
            topic,
        ]

    roles = apps.get_model("core", "Role").objects.exclude(acceptance_template=None)
    for template in Template.objects.filter(pk__in=roles.values("acceptance_template")):
        move(template, "applications")
    entries = apps.get_model("auditlog", "LogEntry").objects
    for entry in entries.filter(additional_data__migration=MADE_BY):
        for label, change in (entry.changes or {}).items():
            name = label.removeprefix("mail text ")
            topic = TOPICS.get(change[0])
            if name == label or topic is None or change[1] != "a template":
                continue
            made = Template.objects.filter(
                tournament_id=entry.object_id, name=name, purpose="", topic="teams", created_by=None
            )
            if len(made) == 1:
                move(made[0], topic)
    for tournament_id, change in changes.items():
        summary(
            apps,
            tournament_id=tournament_id,
            changes=change,
            note="Templates have a purpose",
            migration="core.0036_template_topics",
        )


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0035_checkin_and_no_shows'),
        ('auditlog', '0017_add_actor_email'),
    ]

    operations = [
        migrations.AddField(
            model_name='role',
            name='emails_volunteers',
            field=models.BooleanField(db_default=False, default=False, help_text='Whoever has this role writes to every accepted volunteer on the page Email volunteers. Only the organizers and the LOC can give someone a role with this ticked.', verbose_name='Can email volunteers'),
        ),
        migrations.AddField(
            model_name='mailtemplate',
            name='owner',
            field=models.CharField(blank=True, db_default='', default='', max_length=16),
        ),
        migrations.AddField(
            model_name='mailtemplate',
            name='topic',
            field=models.CharField(choices=[('teams', 'Teams and leagues'), ('applications', 'Volunteers: applications'), ('registration', 'Volunteers: registration and visa letters'), ('accommodation', 'Volunteers: accommodation'), ('onsite', 'Volunteers: check-in and on site'), ('volunteers', 'Volunteers: other')], db_default='teams', default='teams', max_length=16, verbose_name='purpose'),
        ),
        migrations.AlterField(
            model_name='mailtemplate',
            name='purpose',
            field=models.CharField(blank=True, choices=[('handin_reminder', 'Document reminder'), ('application_received', 'Application received'), ('info_needed', 'More information needed'), ('withdrawn', 'Withdrawn'), ('cvent_invited', 'Register in Cvent'), ('registration_reminder', 'Registration reminder'), ('accommodation_form', 'Confirm accommodation'), ('accommodation_reminder', 'Accommodation reminder'), ('accepted', 'Accepted'), ('role_assigned', 'Your role'), ('rejected', 'Not accepted'), ('waitlisted', 'Waiting list'), ('pending_approvals', 'Applications waiting'), ('new_comment', 'New note'), ('draft_reminder', 'Finish your application'), ('notice_changed', 'Privacy notice changed'), ('cvent_registered', 'Registered, and visa letter'), ('accommodation_confirmed', 'Accommodation confirmed'), ('bed_waitlisted', 'No bed'), ('visa_letter', 'Visa letter'), ('checkin_tomorrow', 'Check-in tomorrow'), ('checkin_missing', 'Not checked in yet'), ('volunteer_message', 'Email to volunteers')], default='', max_length=24),
        ),
        migrations.RunPython(volunteer_topics, migrations.RunPython.noop),
    ]
