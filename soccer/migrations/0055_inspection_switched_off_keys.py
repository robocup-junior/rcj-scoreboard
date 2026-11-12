from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('soccer', '0054_inspection_custom_items'),
    ]

    operations = [
        migrations.AddField(
            model_name='leagueinspectionprofile',
            name='switched_off_keys',
            field=models.JSONField(blank=True, default=list),
        ),
    ]
