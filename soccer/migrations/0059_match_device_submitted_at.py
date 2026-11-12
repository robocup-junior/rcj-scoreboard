from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('soccer', '0058_inspection_mode'),
    ]

    operations = [
        migrations.AddField(
            model_name='match',
            name='device_submitted_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
