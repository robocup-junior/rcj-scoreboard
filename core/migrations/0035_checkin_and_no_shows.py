"""Check-in: its reminders and the no-shows."""

import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0034_registration_and_accommodation"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name='tournament',
            name='checkin_reminder_at',
            field=models.TimeField(blank=True, help_text="On each day they said they help, in the tournament's time zone. Someone who starts later gets it half an hour after their start. Empty: no email.", null=True, verbose_name='Email volunteers who are not checked in at'),
        ),
        migrations.AddField(
            model_name='tournament',
            name='checkin_reminder_before',
            field=models.BooleanField(db_default=True, default=True, help_text='Says where and when to check in. Only while check-in is on.', verbose_name='Email volunteers the day before they first check in'),
        ),
        migrations.AddField(
            model_name='role',
            name='checks_in',
            field=models.BooleanField(db_default=False, default=False, help_text='Whoever has this role opens the page Check-in, checks volunteers in and gives them their food vouchers. They see no contact details.', verbose_name='Can check volunteers in'),
        ),
        migrations.AlterField(
            model_name='mailtemplate',
            name='purpose',
            field=models.CharField(blank=True, choices=[('handin_reminder', 'Document reminder'), ('application_received', 'Application received'), ('info_needed', 'More information needed'), ('withdrawn', 'Withdrawn'), ('cvent_invited', 'Register in Cvent'), ('registration_reminder', 'Registration reminder'), ('accommodation_form', 'Confirm accommodation'), ('accommodation_reminder', 'Accommodation reminder'), ('accepted', 'Accepted'), ('role_assigned', 'Your role'), ('rejected', 'Not accepted'), ('waitlisted', 'Waiting list'), ('pending_approvals', 'Applications waiting'), ('new_comment', 'New note'), ('draft_reminder', 'Finish your application'), ('notice_changed', 'Privacy notice changed'), ('cvent_registered', 'Registered, and visa letter'), ('accommodation_confirmed', 'Accommodation confirmed'), ('bed_waitlisted', 'No bed'), ('visa_letter', 'Visa letter'), ('checkin_tomorrow', 'Check-in tomorrow'), ('checkin_missing', 'Not checked in yet')], default='', max_length=24),
        ),
        migrations.AlterField(
            model_name='tournament',
            name='vouchers_enabled',
            field=models.BooleanField(db_default=False, default=False, help_text='On: the page Check-in records who collected their food voucher on each day.', verbose_name='Food vouchers'),
        ),
        migrations.CreateModel(
            name='NoShow',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('reason', models.TextField(max_length=1000)),
                ('told_us', models.BooleanField(verbose_name='Told us in advance')),
                ('had_account', models.BooleanField(default=False, help_text='Without one it stays at this tournament, also once they have an account.')),
                ('at', models.DateTimeField(default=django.utils.timezone.now)),
                ('role_ids', models.JSONField(blank=True, default=list)),
                ('by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL)),
                ('person', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name='no_show', to='core.person')),
            ],
            options={
                'verbose_name': 'no-show',
                'ordering': ['-at', '-pk'],
            },
        ),
    ]
