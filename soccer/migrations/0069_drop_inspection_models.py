"""The inspection tables move to the ``inspection`` app, from a clean slate.

Nothing is copied: inspections, robots, photos and checklists recorded so far are dropped with
their tables, and the new ``inspection_*`` tables start empty. ``Module`` stays in soccer; its
robot link is dropped and re-pointed at ``inspection.Robot`` (every module becomes unassigned).
"""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("inspection", "0001_initial"),
        ("soccer", "0068_delete_inspectioncustomitem"),
    ]

    operations = [
        migrations.RemoveField(model_name="module", name="robot"),
        migrations.AddField(
            model_name="module",
            name="robot",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="modules",
                to="inspection.robot",
            ),
        ),
        migrations.DeleteModel(name="InspectionCondition"),
        migrations.DeleteModel(name="InspectionMeasurement"),
        migrations.DeleteModel(name="RobotPhoto"),
        migrations.DeleteModel(name="Inspection"),
        migrations.DeleteModel(name="InspectionPoint"),
        migrations.DeleteModel(name="InspectionChecklistItem"),
        migrations.DeleteModel(name="InspectionChecklistVersion"),
        migrations.DeleteModel(name="InspectionChecklist"),
        migrations.DeleteModel(name="LeagueInspectionProfile"),
        migrations.DeleteModel(name="Robot"),
    ]
