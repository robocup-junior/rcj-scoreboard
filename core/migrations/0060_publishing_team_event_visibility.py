"""Publishing model (2026-11-03): team events used to move to the two-level vocabulary here.

Since the calendar lane's publish state (step 3, core 0053_teamevent_publish_state) team events
have no ``visibility`` column any more: ``published_at`` and the ``public`` tick replace it. This
migration keeps its name and place in the graph (step 8's later migrations depend on it) and
changes nothing.
"""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0061_team_country_to_regions"),
    ]

    operations = []
