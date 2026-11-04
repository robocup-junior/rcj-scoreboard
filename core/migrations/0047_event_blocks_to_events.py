"""One calendar event model, step 2 of 3: carry both old tables' rows into ``TeamEvent``.

* Every ``EventBlock`` becomes a ``TeamEvent`` of the same kind. Its date and wall-clock times
  become aware datetimes in the tournament's time zone; its leagues become the event's leagues
  (none: the whole competition, the event's empty scope). A note (``info``) is "info only".
  Visibility keeps what the old flags decided: a public block is public, a staff-only one is a
  draft, and a soft block is a draft whatever its flag (soft blocks never reached a feed).
  The old id is kept in ``external_ref["event_block_id"]`` so calendar feeds keep their UIDs.
* Every ``TeamEvent`` that named no league and no team (an event "for nobody", only ever a draft)
  becomes info only: with nothing selected the scope is now the whole competition, and such an
  event must keep having no effect.
"""

import datetime
import zoneinfo

from django.db import migrations


def blocks_to_events(apps, schema_editor):
    EventBlock = apps.get_model("core", "EventBlock")
    TeamEvent = apps.get_model("core", "TeamEvent")
    for event in TeamEvent.objects.filter(leagues__isnull=True, teams__isnull=True):
        event.info_only = True
        event.save(update_fields=["info_only"])
    for block in EventBlock.objects.select_related("tournament").prefetch_related("leagues"):
        tz = zoneinfo.ZoneInfo(block.tournament.timezone)

        def at(time, day=block.date, tz=tz):
            return datetime.datetime.combine(day, time, tzinfo=tz)

        visible = block.public and block.kind != "soft"
        event = TeamEvent.objects.create(
            tournament_id=block.tournament_id,
            name=block.name,
            kind=block.kind,
            starts_at=at(block.starts_at),
            ends_at=at(block.ends_at),
            info_only=block.kind == "info",
            grid_after=block.grid_after,
            custom_start=at(block.custom_start) if block.custom_start else None,
            visibility="public" if visible else "draft",
            external_ref={"event_block_id": block.pk},
        )
        event.leagues.set(block.leagues.all())
        TeamEvent.objects.filter(pk=event.pk).update(created_at=block.created_at)


def events_to_blocks(apps, schema_editor):
    """Back again: the venue kinds become blocks; their disciplines turn into leagues."""
    EventBlock = apps.get_model("core", "EventBlock")
    TeamEvent = apps.get_model("core", "TeamEvent")
    for event in TeamEvent.objects.filter(
        kind__in=["blocked", "lunch", "soft", "info"]
    ).select_related("tournament"):
        tz = zoneinfo.ZoneInfo(event.tournament.timezone)
        start, end = event.starts_at.astimezone(tz), event.ends_at.astimezone(tz)
        custom = event.custom_start.astimezone(tz).time() if event.custom_start else None
        block = EventBlock.objects.create(
            tournament_id=event.tournament_id,
            name=event.name[:100],
            date=start.date(),
            starts_at=start.time(),
            ends_at=end.time(),
            kind=event.kind,
            grid_after=event.grid_after,
            custom_start=custom,
            public=event.visibility == "public",
        )
        leagues = set(event.leagues.values_list("pk", flat=True))
        wanted = [d for d in event.disciplines.split(",") if d]
        if wanted:
            leagues |= set(
                event.tournament.leagues.filter(league_type__in=wanted).values_list("pk", flat=True)
            )
        block.leagues.set(leagues)
        event.delete()


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0046_calendar_event_scope"),
    ]

    operations = [
        migrations.RunPython(blocks_to_events, events_to_blocks),
    ]
