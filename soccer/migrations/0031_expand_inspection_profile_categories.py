from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("soccer", "0030_scheduletemplate_default_half_time_duration_and_more"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="leagueinspectionprofile",
            name="soccer_inspectionprofile_category_valid",
        ),
        migrations.AlterField(
            model_name="leagueinspectionprofile",
            name="category",
            field=models.CharField(
                choices=[
                    ("vision", "Soccer Vision"),
                    ("infrared", "Soccer Infrared"),
                    ("rescue", "Rescue"),
                    ("onstage", "OnStage"),
                ],
                max_length=16,
            ),
        ),
        migrations.AddConstraint(
            model_name="leagueinspectionprofile",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("category__in", ["vision", "infrared", "rescue", "onstage"])
                ),
                name="soccer_inspectionprofile_category_valid",
            ),
        ),
    ]
