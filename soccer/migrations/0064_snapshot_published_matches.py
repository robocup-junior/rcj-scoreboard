"""Data step for the published snapshot (2026-11-04).

First, every match without an explicit duration gets the effective default of its league (league
override, else the tournament's schedule template) as of now, so nothing shifts and later
changes to a default no longer move existing matches (decision P-2, 2026-11-04).

Then every match that is published now gets a snapshot of its current values, so nothing reads as
"changed" after the migration. The snapshot is written inline (a migration must not depend on
app code that may change): keep it in step with ``soccer.publish.snapshot.snapshot_of`` as it is
here. Forward-only; the reverse is a no-op (the column is dropped by 0063's reverse).
"""

import datetime as dt
from collections import Counter

from django.db import migrations

from core.activity.migration_audit import summary

BATCH = 500


def fix_durations(apps, schema_editor):
    Match = apps.get_model("soccer", "Match")
    League = apps.get_model("core", "League")
    Overrides = apps.get_model("soccer", "LeagueScheduleOverrides")
    Template = apps.get_model("soccer", "ScheduleTemplate")
    fixed_by_tournament = Counter()
    league_ids = (
        Match.objects.filter(duration__isnull=True).values_list("stage__league_id", flat=True)
    ).distinct()
    for league in League.objects.filter(pk__in=list(league_ids)):
        default = (
            Overrides.objects.filter(league=league)
            .exclude(match_duration__isnull=True)
            .values_list("match_duration", flat=True)
            .first()
        )
        if default is None:
            default = (
                Template.objects.filter(tournament_id=league.tournament_id)
                .values_list("default_match_duration", flat=True)
                .first()
            )
        if default is not None:
            fixed = Match.objects.filter(stage__league=league, duration__isnull=True).update(
                duration=default
            )
            fixed_by_tournament[league.tournament_id] += fixed
    # ``update()`` bypasses the audit layer: one summary entry per tournament (B3). The
    # snapshot below is derived from values already saved, so it gets no entry.
    for tournament_id, count in sorted(fixed_by_tournament.items()):
        if count:
            summary(
                apps,
                tournament_id=tournament_id,
                changes={"match length": [f"{count} blank", "the league's default length"]},
                note=f"{count} match(es) without a length took the default of their league.",
                migration="soccer.0064_snapshot_published_matches",
            )


def snapshot_published_matches(apps, schema_editor):
    Match = apps.get_model("soccer", "Match")
    MatchReferee = apps.get_model("soccer", "MatchReferee")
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
            "referees": sorted(
                [referee_id, role]
                for referee_id, role in MatchReferee.objects.filter(match=match).values_list(
                    "referee_id", "role"
                )
            ),
        }
        batch.append(match)
        if len(batch) >= BATCH:
            Match.objects.bulk_update(batch, ["published_snapshot"])
            batch = []
    if batch:
        Match.objects.bulk_update(batch, ["published_snapshot"])


class Migration(migrations.Migration):
    dependencies = [
        ("soccer", "0063_match_published_snapshot"),
        ("auditlog", "0017_add_actor_email"),
        ("contenttypes", "0002_remove_content_type_name"),
    ]

    operations = [
        migrations.RunPython(fix_durations, migrations.RunPython.noop),
        migrations.RunPython(snapshot_published_matches, migrations.RunPython.noop),
    ]
