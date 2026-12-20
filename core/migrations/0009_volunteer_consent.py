"""Volunteer consent (#692): the privacy notice texts, and on ``Person`` the notice a volunteer
confirmed and their two opt-in answers."""

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

from ._delete_actions import set_delete_actions


def install_delete_actions(apps, editor):
    set_delete_actions(apps, editor, {
        "PrivacyNotice": ("created_by", "tournament"),
    })


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0008_enquiries'),
    ]

    operations = [
        migrations.AddField(
            model_name='person',
            name='answered_at',
            field=models.DateTimeField(blank=True, help_text='When they last changed their answers here: confirmed the notice, or ticked or withdrew a box. A new application elsewhere starts from the answers changed last.', null=True),
        ),
        migrations.AddField(
            model_name='person',
            name='other_events_at',
            field=models.DateTimeField(blank=True, help_text='Since when they want to hear of other RoboCup and related volunteering; empty: they do not.', null=True),
        ),
        migrations.AddField(
            model_name='person',
            name='privacy_notice_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='person',
            name='retain_data_at',
            field=models.DateTimeField(blank=True, help_text='Since when they agree that their data and volunteering record are retained for a later sign-up; empty: they do not, and archiving the tournament blanks their personal details (core.people.retention).', null=True),
        ),
        migrations.CreateModel(
            name='PrivacyNotice',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('body', models.TextField(blank=True, help_text="Plain text. A tournament's blank text means it shows the site's notice.", max_length=10000)),
                ('built_in', models.BooleanField(default=False, editable=False, help_text="The built-in text, kept when a volunteer confirmed it; any text an admin saved is the site's notice before it.")),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('created_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL)),
                ('tournament', models.ForeignKey(blank=True, help_text="Empty: the site's notice, shown by every tournament without its own text.", null=True, on_delete=django.db.models.deletion.CASCADE, related_name='privacy_notices', to='core.tournament')),
            ],
            options={
                'ordering': ['id'],
            },
        ),
        migrations.AddField(
            model_name='person',
            name='privacy_notice',
            field=models.ForeignKey(blank=True, help_text='The privacy notice text they confirmed last (core.people.consent); empty: they were not asked, or confirmed none.', null=True, on_delete=django.db.models.deletion.RESTRICT, related_name='+', to='core.privacynotice'),
        ),
        migrations.AlterField(
            model_name='mailtemplate',
            name='purpose',
            field=models.CharField(blank=True, choices=[('handin_reminder', 'Document reminder'), ('application_received', 'Application received'), ('approval_waiting', 'Waiting for the other side'), ('accepted', 'Accepted'), ('role_assigned', 'Role assigned'), ('rejected', 'Declined'), ('pending_approvals', 'Pending approvals'), ('new_comment', 'New comment'), ('draft_reminder', 'Draft reminder'), ('notice_changed', 'Privacy notice changed')], default='', max_length=24),
        ),
        migrations.RunPython(install_delete_actions, migrations.RunPython.noop),
    ]
