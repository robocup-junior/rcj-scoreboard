from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0042_calendar_export_link'),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name='eventblock',
            name='core_eventblock_kind_valid',
        ),
        migrations.AddField(
            model_name='eventblock',
            name='public',
            field=models.BooleanField(default=True, help_text='Public blocks may show on team calendars and public pages; turn off to keep this one staff-only.'),
        ),
        migrations.AlterField(
            model_name='eventblock',
            name='kind',
            field=models.CharField(choices=[('blocked', 'Blocked (nothing is placed)'), ('lunch', 'Lunch (soft window)'), ('info', 'Info (a note, no effect)'), ('soft', 'Soft (avoided, may be used with a warning)')], default='blocked', max_length=10),
        ),
        migrations.AddConstraint(
            model_name='eventblock',
            constraint=models.CheckConstraint(condition=models.Q(('kind__in', ['blocked', 'lunch', 'info', 'soft'])), name='core_eventblock_kind_valid'),
        ),
    ]
