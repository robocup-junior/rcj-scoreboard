"""The type library: a site library and tournament copies. 0009 drops ``template_key``, a
separate step because Postgres refuses schema changes in the transaction that updated the table
(pending trigger events). The site library itself ships as ``documents/library/rcj-templates.json``."""

import django.core.validators
import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0065_qualify_override'),
        ('documents', '0006_drop_kind_and_points'),
    ]

    operations = [
        migrations.CreateModel(
            name='DocumentType',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(max_length=120)),
                ('description', models.TextField(blank=True, default='')),
                ('hand_in', models.CharField(choices=[('file', 'File upload'), ('link', 'Link'), ('form', 'Online form')], default='form', max_length=8)),
                ('formats', models.JSONField(blank=True, default=list)),
                ('max_file_mb', models.PositiveIntegerField(blank=True, null=True)),
                ('blocks', models.JSONField(default=list)),
                ('requirement', models.CharField(choices=[('required', 'Required'), ('optional', 'Optional'), ('off', 'Off')], default='optional', max_length=10)),
                ('counts_toward_ranking', models.BooleanField(default=False)),
                ('unscored', models.BooleanField(default=False)),
                ('scope', models.CharField(choices=[('league', 'One league'), ('everyone', 'Everyone')], default='league', max_length=10)),
                ('rubric', models.JSONField(blank=True, default=list)),
                ('scoring', models.JSONField(blank=True, default=dict)),
                ('score_mode', models.CharField(choices=[('normalized', "Normalized against the league's best"), ('absolute', 'Absolute points')], default='absolute', max_length=10)),
                ('late_policy', models.CharField(choices=[('closed', 'Closed at the deadline'), ('accept_late', 'Accept late, marked late')], default='accept_late', max_length=12)),
                ('late_penalty_percent', models.PositiveSmallIntegerField(default=0, validators=[django.core.validators.MaxValueValidator(100)])),
                ('deadline_zone', models.CharField(blank=True, default='', max_length=64)),
                ('sport', models.CharField(blank=True, default='', max_length=16)),
                ('year', models.PositiveSmallIntegerField(blank=True, null=True)),
                ('source', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='copies', to='documents.documenttype')),
                ('tournament', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name='document_types', to='core.tournament')),
            ],
            options={
                'ordering': ['tournament_id', 'name', 'id'],
            },
        ),
        migrations.AddField(
            model_name='document',
            name='type',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='documents', to='documents.documenttype'),
        ),
    ]
