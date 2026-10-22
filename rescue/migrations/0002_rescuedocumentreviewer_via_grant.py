from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("rescue", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="rescuedocumentreviewer",
            name="via_grant",
            field=models.BooleanField(default=False),
        ),
    ]
