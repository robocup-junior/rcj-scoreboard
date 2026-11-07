from django.db import migrations


class Migration(migrations.Migration):
    """Joins step 6's inspection leaf (0064) with step 8's (0065) the way step 8 joined its own."""

    dependencies = [
        ("soccer", "0064_inspection_checklist_archived"),
        ("soccer", "0065_labels_terminology"),
    ]

    operations = []
