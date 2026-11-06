"""Joins the calendar lane's step-3 migrations (0050-0054) with step 6's leaf. A workaround of the
lane branch: the integrator re-points the next step's own migration to the new leaf instead."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0054_teamevent_reminder_rules"),
        ("core", "0056_league_tiebreak_order"),
    ]

    operations = []
