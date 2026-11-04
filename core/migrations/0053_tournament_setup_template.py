from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0052_volunteer_requests'),
    ]

    operations = [
        migrations.AddField(
            model_name='tournament',
            name='setup_template',
            field=models.CharField(blank=True, default='', editable=False, max_length=210),
        ),
    ]
