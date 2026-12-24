from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("rescue", "0009_judge_screens"),
    ]

    operations = [
        # The default is for going back: the column returns to rows that exist.
        migrations.AlterField(
            model_name="rescuetiledesign",
            name="kind",
            field=models.CharField(
                choices=[("drawing", "Drawing")], default="drawing", max_length=10
            ),
        ),
        migrations.RemoveField(model_name="rescuetiledesign", name="kind"),
    ]
