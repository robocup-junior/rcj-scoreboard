"""Database writes of an iCal sync (#411). Every write goes through the ORM under
``audit_context(source="ical")``, so each changed block has its own audit entry (#400).
Callers hold the tournament lock (``core.archive.lock_tournament``).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import zoneinfo

from auditlog.models import LogEntry

from core.audit import audit_context, log_change
from core.ical_models import CalendarFeed, HandDeletedBlock, ImportedEvent
from core.models import EventBlock

UPSTREAM_CHANGED = "changed upstream, kept yours"
UPSTREAM_REMOVED = "removed upstream, kept yours"
_BLOCKING = ("blocked", "soft")
_END_OF_DAY = dt.time(23, 59)


def source_hash(parsed) -> str:
    """Hash of everything a block shows: title, times, place."""
    raw = "\x1f".join(
        (
            parsed.summary,
            parsed.starts_at.isoformat(),
            parsed.ends_at.isoformat(),
            parsed.location,
            "1" if parsed.all_day else "0",
        )
    )
    return hashlib.sha1(raw.encode(), usedforsecurity=False).hexdigest()


def resolve_kind(parsed, *, override: str, rules, default: str) -> str:
    """The host's per-event choice, else the first matching rule, else the feed default."""
    if override:
        return override
    for rule in rules:
        needle = rule.contains.lower()
        haystack = {
            "summary": parsed.summary,
            "category": " ".join(parsed.categories),
            "location": parsed.location,
        }[rule.field].lower()
        if needle and needle in haystack:
            return rule.kind
    return default


def day_spans(starts_at, ends_at, *, tz, first, last):
    """``[(date, start_time, end_time)]``, one per tournament day the occurrence touches.

    A block is a single day with naive wall-clock times: a multi-day event gives several, an
    all-day event gives 00:00-23:59 on each day. Days outside ``[first, last]`` are skipped.
    """
    start, end = starts_at.astimezone(tz), ends_at.astimezone(tz)
    spans = []
    day = start.date()
    while True:
        day_start = dt.datetime.combine(day, dt.time.min, tzinfo=tz)
        day_end = day_start + dt.timedelta(days=1)
        if day_start >= end:
            break
        if first <= day <= last:
            s = max(start, day_start)
            e = min(end, day_end)
            s_time = s.timetz().replace(tzinfo=None, second=0, microsecond=0)
            e_time = _END_OF_DAY if e >= day_end else e.timetz().replace(tzinfo=None, microsecond=0)
            if e_time > s_time:
                spans.append((day, s_time, e_time))
        day += dt.timedelta(days=1)
        if day > last:
            break
    return spans


def touches_tournament(starts_at, ends_at, *, tz, first, last) -> bool:
    return bool(day_spans(starts_at, ends_at, tz=tz, first=first, last=last))


def event_public(event: ImportedEvent, feed: CalendarFeed) -> bool:
    """Public or staff-only: the host's choice for this event, else the feed's setting."""
    return feed.show_public if event.public_override is None else event.public_override


def desired_blocks(event: ImportedEvent, feed: CalendarFeed, *, league_ids) -> dict:
    """``{(date, league_id): dict of block fields}`` the event should have right now."""
    if event.kind == "hidden":
        return {}
    tournament = feed.tournament
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    name = (event.summary or feed.name)[:100]
    out = {}
    for day, s, e in day_spans(
        event.starts_at,
        event.ends_at,
        tz=tz,
        first=tournament.start_date,
        last=tournament.end_date,
    ):
        for league_id in league_ids or [None]:
            out[(day, league_id)] = {
                "name": name,
                "date": day,
                "starts_at": s,
                "ends_at": e,
                "kind": event.kind,
                "league_id": league_id,
                "grid_after": "restart" if event.kind == "blocked" else "",
                "public": event_public(event, feed),
            }
    return out


class Counters:
    def __init__(self):
        self.added = self.updated = self.removed = self.unchanged = 0
        self.hidden = self.outside_dates = self.flagged = 0
        self.touched_blocks: set[int] = set()  # blocks that are new or moved: clash candidates


def _flag(block, note, counters):
    if block.source_note != note:
        block.source_note = note
        block.save(update_fields=["source_note"])
    counters.flagged += 1


def sync_event_blocks(event, feed, *, league_ids, counters, upstream_changed: bool):
    """Bring the event's blocks in line with ``desired_blocks``. A block a host edited is kept
    and flagged (decision 3) when the feed changed it. Returns True if anything was written."""
    wanted = desired_blocks(event, feed, league_ids=league_ids)
    existing = {(b.date, b.league_id): b for b in event.blocks.all()}
    # Blocks a person deleted by hand stay deleted until they are restored from the feed page.
    deleted_by_hand = {(h.date, h.league_id) for h in event.hand_deleted.all()}
    wrote = False
    for key, fields in wanted.items():
        block = existing.pop(key, None)
        if block is None:
            if key in deleted_by_hand:
                continue
            created = EventBlock.objects.create(
                tournament=feed.tournament, source=feed, source_event=event, **fields
            )
            counters.touched_blocks.add(created.pk)
            wrote = True
            continue
        if block.locally_edited:
            if upstream_changed:
                _flag(block, UPSTREAM_CHANGED, counters)
            continue
        changed = [name for name, value in fields.items() if getattr(block, name) != value]
        if changed:
            for name in changed:
                setattr(block, name, fields[name])
            if block.source_note:
                block.source_note = ""
                changed.append("source_note")
            block.save(update_fields=changed)
            if {"date", "starts_at", "ends_at", "kind", "league_id"} & set(changed):
                counters.touched_blocks.add(block.pk)
            wrote = True
    for block in existing.values():  # days the event no longer covers
        if block.locally_edited:
            if upstream_changed:
                _flag(block, UPSTREAM_CHANGED, counters)
        else:
            block.delete()
            wrote = True
    return wrote


def remove_event(event, counters):
    """The occurrence is gone upstream: its blocks go, except hand-edited ones (kept, flagged)."""
    for block in list(event.blocks.all()):
        if block.locally_edited:
            block.source_event = None
            block.source_note = UPSTREAM_REMOVED
            block.save(update_fields=["source_event", "source_note"])
            counters.flagged += 1
        else:
            block.delete()
    event.delete()


def log_summary(feed, counters, *, actor, trigger):
    """One entry on the feed for a sync that changed something."""
    parts = [
        f"{label} {value}"
        for label, value in (
            ("added", counters.added),
            ("updated", counters.updated),
            ("removed", counters.removed),
            ("flagged", counters.flagged),
        )
        if value
    ]
    if not parts:
        return
    log_change(
        feed,
        action=LogEntry.Action.UPDATE,
        actor=actor,
        changes={"sync": ["", ", ".join(parts)]},
        extra={"source": "ical"},
    )


def ical_context(actor):
    return (
        audit_context(actor=actor, additional_data={"source": "ical"})
        if actor
        else audit_context(additional_data={"source": "ical"})
    )


# --- single-event and single-block actions from the feed page -------------------------------


def set_event_kind(event: ImportedEvent, kind: str, *, actor) -> None:
    """A host's per-event choice (``""`` clears it back to the rules): survives syncs."""
    feed = event.feed
    league_ids = list(feed.leagues.values_list("pk", flat=True))
    counters = Counters()
    with ical_context(actor):
        event.kind_override = kind
        event.kind = kind or _kind_from_rules(event)
        event.save(update_fields=["kind_override", "kind"])
        sync_event_blocks(
            event, feed, league_ids=league_ids, counters=counters, upstream_changed=False
        )


def _kind_from_rules(event) -> str:
    feed = event.feed

    class _P:  # the stored occurrence, shaped like a parsed one for ``resolve_kind``
        summary = event.summary
        location = event.location
        categories = tuple(c for c in event.categories.split("|") if c)

    return resolve_kind(_P, override="", rules=list(feed.rules.all()), default=feed.default_kind)


def resync_block(block: EventBlock, *, actor) -> str:
    """ "Re-sync this block": drop the host's edit and follow the feed again. A block whose
    event is gone upstream is removed. Returns a message."""
    feed = block.source
    with ical_context(actor):
        if block.source_event_id is None:
            block.delete()
            return "That block was removed upstream, so it was removed here too."
        event = block.source_event
        block.locally_edited = False
        block.source_note = ""
        block.save(update_fields=["locally_edited", "source_note"])
        league_ids = list(feed.leagues.values_list("pk", flat=True))
        sync_event_blocks(
            event, feed, league_ids=league_ids, counters=Counters(), upstream_changed=False
        )
    return "The block follows the feed again."


def set_event_public(event: ImportedEvent, value: bool | None, *, actor) -> None:
    """A host's per-event public / not-public choice (``None`` follows the feed): survives syncs.
    A block a host edited by hand keeps its own choice."""
    feed = event.feed
    league_ids = list(feed.leagues.values_list("pk", flat=True))
    with ical_context(actor):
        event.public_override = value
        event.save(update_fields=["public_override"])
        sync_event_blocks(
            event, feed, league_ids=league_ids, counters=Counters(), upstream_changed=False
        )


def reapply_feed_public(feed: CalendarFeed, *, actor) -> None:
    """The feed's public setting changed: bring every event that follows it in line now (a sync
    that finds an unchanged calendar would not)."""
    league_ids = list(feed.leagues.values_list("pk", flat=True))
    with ical_context(actor):
        for event in feed.events.filter(public_override__isnull=True):
            sync_event_blocks(
                event, feed, league_ids=league_ids, counters=Counters(), upstream_changed=False
            )


def record_hand_deletion(block: EventBlock, *, actor) -> HandDeletedBlock | None:
    """Call just before a person deletes ``block``: an imported block is remembered so the next
    sync does not bring it back. Blocks not tied to an imported event need nothing."""
    if block.source_id is None or block.source_event_id is None:
        return None
    with ical_context(actor):
        marker, _ = HandDeletedBlock.objects.get_or_create(
            source_event_id=block.source_event_id,
            date=block.date,
            league_id=block.league_id,
            defaults={
                "feed_id": block.source_id,
                "name": block.name,
                "starts_at": block.starts_at,
                "ends_at": block.ends_at,
                "kind": block.kind,
                "deleted_by": actor if getattr(actor, "pk", None) else None,
            },
        )
    return marker


def _add_clashes(feed: CalendarFeed, block: EventBlock) -> None:
    """A restored blocked or soft block may clash with placed matches, like a new one: list them
    with the feed's latest synced clashes. Nothing is moved."""
    from core.ical.sync import MAX_CLASHES, clash_rows
    from core.ical_models import CalendarSyncRun

    rows = clash_rows(feed.tournament, [block.pk])
    run = feed.runs.filter(status=CalendarSyncRun.Status.OK).first()
    if not rows or run is None:
        return
    known = {(c["match_code"], c.get("block_id")) for c in run.clashes}
    run.clashes = (
        run.clashes + [r for r in rows if (r["match_code"], r["block_id"]) not in known]
    )[:MAX_CLASHES]
    run.save(update_fields=["clashes"])


def restore_hand_deleted(marker: HandDeletedBlock, *, actor) -> str:
    """Bring a hand-deleted imported block back, as the feed describes it now."""
    event, feed = marker.source_event, marker.feed
    league_ids = list(feed.leagues.values_list("pk", flat=True))
    key = (marker.date, marker.league_id)
    name = marker.name
    with ical_context(actor):
        marker.delete()
        sync_event_blocks(
            event, feed, league_ids=league_ids, counters=Counters(), upstream_changed=False
        )
        block = event.blocks.filter(date=key[0], league_id=key[1]).first()
        restored = block is not None
        if block is not None and block.kind in _BLOCKING:
            _add_clashes(feed, block)
        log_change(
            feed,
            action=LogEntry.Action.UPDATE,
            actor=actor,
            changes={"restored block": ["", name]},
            extra={"source": "ical"},
        )
    if restored:
        return f"Restored “{name}”. It follows the calendar again."
    return f"“{name}” is no longer part of the calendar, so there was nothing to bring back."
