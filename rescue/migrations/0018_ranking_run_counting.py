from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('rescue', '0017_drop_documents'),
    ]

    operations = [
        migrations.RemoveField(
            model_name='rescuerankingconfig',
            name='mode',
        ),
        migrations.AddField(
            model_name='rescuerankingconfig',
            name='count_mode',
            field=models.CharField(choices=[('sum', 'Sum of the best runs'), ('mean', 'Mean of the best runs, normalized per group')], default='sum', max_length=8),
        ),
    ]
