from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0023_organizer_translations'),
    ]

    operations = [
        migrations.AddField(
            model_name='mailtemplate',
            name='translations',
            field=models.JSONField(blank=True, db_default={}, default=dict),
        ),
        migrations.AddField(
            model_name='mailing',
            name='translations',
            field=models.JSONField(blank=True, db_default={}, default=dict),
        ),
        migrations.AddField(
            model_name='calendarexportlink',
            name='language',
            field=models.CharField(blank=True, db_default='', default='', max_length=20),
        ),
    ]
