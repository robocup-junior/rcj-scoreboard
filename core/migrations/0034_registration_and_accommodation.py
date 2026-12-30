import datetime
import hashlib

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

from core.activity.migration_audit import summary

MIGRATION = "core.0034_registration_and_accommodation"

#: The app's own mail texts until now, by purpose: a digest of subject and HTML.
OLD_TEXTS = {
    "cvent_registered": "ea8bbff918e36108e043",
    "accommodation_confirmed": "a873723010747f2a7522",
    "bed_waitlisted": "0f39c83e0feac68f0f7a",
    "visa_letter": "ca104b36d6cda9191b01",
    "bed_declined": "f9a756a2ea70d3e14ffc",
}
#: The purposes with no mail of their own any more.
GONE = ("bed_declined", "visa_letter")


def new_texts(apps, note):
    """A saved text nobody changed goes, so the next mail writes the new one; an edited text of
    a mail that is gone stays as an ordinary template."""
    Template = apps.get_model("core", "MailTemplate")
    for text in Template.objects.filter(purpose__in=OLD_TEXTS, tournament__archived_at=None):
        digest = hashlib.sha256(f"{text.subject}\n{text.html_body}".encode()).hexdigest()
        if digest.startswith(OLD_TEXTS[text.purpose]) and not text.translations:
            note(text.tournament_id, f"mail text {text.name}", "the old standard", "the new one")
            text.delete()
        elif text.purpose in GONE:
            note(text.tournament_id, f"mail text {text.name}", text.purpose, "a template")
            Template.objects.filter(pk=text.pk).update(purpose="", is_system=False)


def answered_beds(apps, schema_editor):
    """What the accommodation form and the registration page start from:

    - a volunteer who asked for a bed has said that they need it, for the nights they asked for;
    - the mail texts nobody changed are the new ones.
    """
    if schema_editor.connection.vendor == "postgresql":
        # Later steps alter these tables, which a waiting foreign key check would refuse.
        schema_editor.execute("SET CONSTRAINTS ALL IMMEDIATE")
    Bed = apps.get_model("core", "AccommodationRequest")
    changes: dict[int, dict] = {}

    def note(tournament_id, label, before, after):
        changes.setdefault(tournament_id, {})[label] = [str(before), str(after)]

    beds: dict[int, int] = {}
    for bed in Bed.objects.select_related("person"):
        nights = sorted(datetime.date.fromisoformat(day) for day in bed.nights)
        values = {"answer": "needed", "answered_at": bed.created_at, "opened_at": bed.created_at}
        if nights:
            values["arrives_on"] = nights[0]
            values["leaves_on"] = nights[-1] + datetime.timedelta(days=1)
        Bed.objects.filter(pk=bed.pk).update(**values)
        beds[bed.person.tournament_id] = beds.get(bed.person.tournament_id, 0) + 1
    for tournament_id, count in beds.items():
        note(tournament_id, "bed requests answered as needed", 0, count)
    new_texts(apps, note)
    for tournament_id, change in changes.items():
        summary(
            apps,
            tournament_id=tournament_id,
            changes=change,
            note="The accommodation form and Cvent registration",
            migration=MIGRATION,
        )


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ('core', '0033_volunteer_profile'),
    ]

    operations = [
        migrations.AddField(
            model_name='accommodationblock',
            name='address',
            field=models.TextField(blank=True, db_default='', default='', verbose_name='Name, address and contact details'),
        ),
        migrations.AddField(
            model_name='accommodationblock',
            name='details',
            field=models.TextField(blank=True, db_default='', default='', verbose_name='Room and shuttle details'),
        ),
        migrations.AddField(
            model_name='accommodationrequest',
            name='answer',
            field=models.CharField(blank=True, choices=[('needed', 'I am coming and need accommodation'), ('not_needed', "I am coming and don't need accommodation"), ('not_coming', 'I can no longer come')], db_default='', default='', max_length=10),
        ),
        migrations.AddField(
            model_name='accommodationrequest',
            name='answered_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='accommodationrequest',
            name='arrives_on',
            field=models.DateField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='accommodationrequest',
            name='consented_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='accommodationrequest',
            name='due_on',
            field=models.DateField(blank=True, help_text='Answer the form by this day.', null=True),
        ),
        migrations.AddField(
            model_name='accommodationrequest',
            name='leaves_on',
            field=models.DateField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='accommodationrequest',
            name='opened_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='accommodationrequest',
            name='opened_by',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL),
        ),
        migrations.AddField(
            model_name='accommodationrequest',
            name='reminded_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='accommodationrequest',
            name='room',
            field=models.CharField(blank=True, choices=[('female', 'Female only'), ('male', 'Male only'), ('any', "Doesn't matter")], db_default='', default='', max_length=6),
        ),
        migrations.AddField(
            model_name='accommodationrequest',
            name='travel_mode',
            field=models.CharField(blank=True, choices=[('flight', 'Flight'), ('train', 'Train'), ('bus', 'Bus or coach'), ('car', 'Car'), ('local', 'I live nearby'), ('other', 'Other')], db_default='', default='', max_length=8),
        ),
        migrations.AddField(
            model_name='registrationcase',
            name='due_on',
            field=models.DateField(blank=True, help_text="More time than the tournament's deadline.", null=True),
        ),
        migrations.AddField(
            model_name='registrationcase',
            name='problem',
            field=models.CharField(blank=True, db_default='', default='', max_length=300),
        ),
        migrations.AddField(
            model_name='registrationcase',
            name='reminded_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='tournament',
            name='accommodation_reminder_days',
            field=models.PositiveSmallIntegerField(blank=True, help_text='Empty: only when someone sends it.', null=True, verbose_name='Accommodation reminder: days before the deadline'),
        ),
        migrations.AddField(
            model_name='tournament',
            name='cvent_due_on',
            field=models.DateField(blank=True, help_text='The last day to register. Nobody is withdrawn automatically after it.', null=True, verbose_name='Register by'),
        ),
        migrations.AddField(
            model_name='tournament',
            name='registration_reminder_days',
            field=models.PositiveSmallIntegerField(blank=True, help_text='Empty: only when someone sends it.', null=True, verbose_name='Registration reminder: days before the deadline'),
        ),
        migrations.RunPython(answered_beds, migrations.RunPython.noop),
        migrations.RemoveField(
            model_name='person',
            name='registration_support',
        ),
        migrations.RemoveField(
            model_name='registrationcase',
            name='added_by',
        ),
        migrations.AlterField(
            model_name='accommodationrequest',
            name='decided_by',
            field=models.ForeignKey(blank=True, help_text='Who confirmed, released, sent back or put it on the waiting list.', null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL),
        ),
        migrations.AlterField(
            model_name='accommodationrequest',
            name='state',
            field=models.CharField(choices=[('form', 'Form open'), ('asked', 'To confirm'), ('confirmed', 'Confirmed'), ('waitlist', 'Waiting list'), ('rework', 'Sent back'), ('declined', 'No bed'), ('not_needed', 'Not needed')], default='asked', max_length=13),
        ),
        migrations.AlterField(
            model_name='mailtemplate',
            name='purpose',
            field=models.CharField(blank=True, choices=[('handin_reminder', 'Document reminder'), ('application_received', 'Application received'), ('info_needed', 'More information needed'), ('withdrawn', 'Withdrawn'), ('cvent_invited', 'Register in Cvent'), ('registration_reminder', 'Registration reminder'), ('accommodation_form', 'Confirm accommodation'), ('accommodation_reminder', 'Accommodation reminder'), ('accepted', 'Accepted'), ('role_assigned', 'Your role'), ('rejected', 'Not accepted'), ('waitlisted', 'Waiting list'), ('pending_approvals', 'Applications waiting'), ('new_comment', 'New note'), ('draft_reminder', 'Finish your application'), ('notice_changed', 'Privacy notice changed'), ('cvent_registered', 'Registered, and visa letter'), ('accommodation_confirmed', 'Accommodation confirmed'), ('bed_waitlisted', 'No bed'), ('visa_letter', 'Visa letter')], default='', max_length=24),
        ),
        migrations.AlterField(
            model_name='registrationcase',
            name='state',
            field=models.CharField(choices=[('requested', 'Not started'), ('sent', 'In Cvent'), ('registered', 'Registered'), ('problem', 'Problem'), ('not_needed', 'Not needed')], default='requested', max_length=10),
        ),
    ]
