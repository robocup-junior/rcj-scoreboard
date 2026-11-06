from django.db import migrations


class Migration(migrations.Migration):
    """Joins the match-number migration (step 1) to the step-6 leaf; the integrator may fold it."""

    dependencies = [
        ("soccer", "0055_match_number"),
        ("soccer", "0059_match_device_submitted_at"),
    ]

    operations = []
