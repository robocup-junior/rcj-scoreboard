from django.db import migrations, models


class Migration(migrations.Migration):
    """W3-C2: deleting a checklist hides it (``archived``) and keeps its versions for the records;
    the name is unique among the checklists still listed."""

    dependencies = [("soccer", "0063_inspection_profile_from_points")]

    operations = [
        migrations.AddField(
            model_name="inspectionchecklist",
            name="archived",
            field=models.BooleanField(default=False),
        ),
        migrations.RemoveConstraint(
            model_name="inspectionchecklist", name="soccer_inspectionchecklist_name_uniq"
        ),
        migrations.AddConstraint(
            model_name="inspectionchecklist",
            constraint=models.UniqueConstraint(
                condition=models.Q(("archived", False)),
                fields=("tournament", "name"),
                name="soccer_inspectionchecklist_name_uniq",
            ),
        ),
    ]
