import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0059_referees_may_decide_requests'),
    ]

    operations = [
        migrations.CreateModel(
            name='JoinLink',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('label', models.CharField(help_text='Tells the links apart, e.g. "Referees" or "Helpers Saturday".', max_length=100)),
                ('code', models.CharField(editable=False, max_length=8, unique=True)),
                ('role_keys', models.JSONField(blank=True, default=list, help_text='The roles pre-ticked when the request is approved. Never includes host.')),
                ('auto_approve', models.BooleanField(default=False, help_text='Risky: anyone who opens this link is added at once, with the roles above and no approval, so anyone the link reaches gets them. Leave it off unless the link is only shared with people you already trust.', verbose_name='Auto-approve')),
                ('active', models.BooleanField(default=True, help_text='Off: the link and its QR code stop working.')),
                ('revoked_at', models.DateTimeField(blank=True, null=True, help_text='Set when the code was deactivated for good; the code is kept for the audit.')),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('created_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL)),
                ('tournament', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='join_links', to='core.tournament')),
            ],
            options={
                'ordering': ['created_at', 'id'],
            },
        ),
        migrations.AddField(
            model_name='volunteerrequest',
            name='can_leagues',
            field=models.ManyToManyField(blank=True, help_text='Leagues they can referee but do not especially want to (R32).', related_name='+', to='core.league'),
        ),
        migrations.AddField(
            model_name='volunteerrequest',
            name='join_link',
            field=models.ForeignKey(blank=True, help_text='The join link they came through, if any.', null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='volunteer_requests', to='core.joinlink'),
        ),
        migrations.RemoveField(
            model_name='tournament',
            name='join_code',
        ),
    ]
