import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0043_calendar_feeds_soft_blocks'),
    ]

    operations = [
        migrations.AddField(
            model_name='importedevent',
            name='public_override',
            field=models.BooleanField(blank=True, default=None, null=True),
        ),
        migrations.AddField(
            model_name='calendarsyncrun',
            name='held_plan',
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.CreateModel(
            name='HandDeletedBlock',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('date', models.DateField()),
                ('name', models.CharField(max_length=100)),
                ('starts_at', models.TimeField()),
                ('ends_at', models.TimeField()),
                ('kind', models.CharField(max_length=10)),
                ('deleted_at', models.DateTimeField(auto_now_add=True)),
                ('deleted_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL)),
                ('feed', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='hand_deleted', to='core.calendarfeed')),
                ('league', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name='+', to='core.league')),
                ('source_event', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='hand_deleted', to='core.importedevent')),
            ],
            options={
                'ordering': ['date', 'starts_at', 'id'],
                'constraints': [
                    models.UniqueConstraint(condition=models.Q(('league__isnull', False)), fields=('source_event', 'date', 'league'), name='core_handdeletedblock_event_day_league_uniq'),
                    models.UniqueConstraint(condition=models.Q(('league__isnull', True)), fields=('source_event', 'date'), name='core_handdeletedblock_event_day_uniq'),
                ],
            },
        ),
    ]
