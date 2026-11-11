"""Join the independent inspection-key and referee-preference migration branches."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("soccer", "0061_referee_wants_and_preference"),
        ("soccer", "0065_inspection_measurement_key_length"),
    ]

    operations = []
