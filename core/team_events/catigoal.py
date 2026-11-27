"""Team events written by the CatiGoal import (create, update or leave a hand edit alone)."""

from __future__ import annotations

import datetime

from core.team_events.models import TeamEvent


def import_fingerprint(name, starts_at, ends_at, place) -> str:
    """What an import last wrote into an event; a different value now means a hand edit."""
    import hashlib

    utc = datetime.UTC
    text = f"{name}|{starts_at.astimezone(utc).isoformat()}|{ends_at.astimezone(utc).isoformat()}|{place}"
    return hashlib.sha1(text.encode(), usedforsecurity=False).hexdigest()[:16]


def write_imported_event(
    tournament, *, number, name, starts_at, ends_at, place, leagues, teams, ref
) -> str:
    """Create or update the event of CatiGoal entry ``number``; one of ``created``, ``updated``,
    ``conflict`` (hand-edited since the last import, left alone) or ``unchanged``.

    The caller holds the tournament lock (the import's own transaction). New events are
    internal drafts (kind interview); an update touches only name, time and place, never the audience or visibility,
    so teams a host attached stay.
    """
    fingerprint = import_fingerprint(name, starts_at, ends_at, place)
    existing = next(
        (
            e
            for e in TeamEvent.objects.filter(tournament=tournament)
            if (e.external_ref or {}).get("catigoal", {}).get("number") == number
        ),
        None,
    )
    new_ref = {"catigoal": {**ref, "number": number, "fp": fingerprint}}
    if existing is None:
        event = TeamEvent.objects.create(
            tournament=tournament,
            name=name,
            starts_at=starts_at,
            ends_at=ends_at,
            place=place,
            external_ref=new_ref,
            # An imported entry that names no league and no team would otherwise be read as
            # an event for the whole competition: it stays a note until a host sets its scope.
            scheduling="" if (leagues or teams) else "info",
        )
        event.leagues.set(leagues)
        event.teams.set(teams)
        return "created"
    old = existing.external_ref["catigoal"]
    current = import_fingerprint(
        existing.name, existing.starts_at, existing.ends_at, existing.place
    )
    if old.get("fp") != current:
        return "conflict"
    if old.get("fp") == fingerprint:
        if old.get("last_published") != ref.get("last_published"):
            existing.external_ref = new_ref
            existing.save(update_fields=["external_ref", "updated_at"])
        return "unchanged"
    existing.name, existing.starts_at, existing.ends_at, existing.place = (
        name,
        starts_at,
        ends_at,
        place,
    )
    existing.external_ref = new_ref
    existing.save()
    return "updated"
