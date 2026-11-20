"""``VolunteerRequest`` goes: 0077 folded every request into a ``Person``."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0077_requests_to_people"),
    ]

    operations = [
        migrations.DeleteModel(name="VolunteerRequest"),
    ]
