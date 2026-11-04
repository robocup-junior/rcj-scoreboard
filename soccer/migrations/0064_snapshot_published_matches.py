"""Data step for the published snapshot (2026-11-04).

Every match that is published now gets a snapshot of its current values, so nothing reads as
"changed" after the migration. The snapshot is written inline (a migration must not depend on
app code that may change): keep it in step with ``soccer.published.snapshot_of`` as it is
here. Forward-only; the reverse is a no-op (the column is dropped by 0063's reverse).
"""

import datetime as dt

from django.db import migrations

BATCH = 500


def snapshot_published_matches(apps, schema_editor):
    Match = apps.get_model("soccer", "Match")
    rows = Match.objects.filter(visibility="published", published_snapshot__isnull=True)
    batch = []
    for match in rows.iterator(chunk_size=BATCH):
        start = match.scheduled_start
        match.published_snapshot = {
            "start": start.astimezone(dt.UTC).isoformat() if start else None,
            "duration": match.duration.total_seconds() if match.duration is not None else None,
            "field": match.field_id,
            "home_team": match.home_team_id,
            "away_team": match.away_team_id,
            "home_placeholder": match.home_placeholder,
            "away_placeholder": match.away_placeholder,
            "hide_placeholders": bool(match.hide_placeholders),
            "cancelled": match.status == "cancelled",
        }
        batch.append(match)
        if len(batch) >= BATCH:
            Match.objects.bulk_update(batch, ["published_snapshot"])
            batch = []
    if batch:
        Match.objects.bulk_update(batch, ["published_snapshot"])


class Migration(migrations.Migration):
    dependencies = [("soccer", "0063_match_published_snapshot")]

    operations = [migrations.RunPython(snapshot_published_matches, migrations.RunPython.noop)]
