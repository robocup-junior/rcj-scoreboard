"""Joins the calendar lane's ``0055_teamevent_audience`` with the step-6 merge (a workaround of
the lane branch: the integrator re-points the next step's own migration instead)."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0055_teamevent_audience"),
        ("core", "0057_merge_c2_step3_into_step6"),
    ]

    operations = []
