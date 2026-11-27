"""Team events written by the CatiGoal import (create, update or leave a hand edit alone)."""

from __future__ import annotations

import datetime

from core.models import Field
from core.team_events.models import TeamEvent


def import_fingerprint(name, starts_at, ends_at, where) -> str:
    """What an import last wrote into an event; a different value now means a hand edit.
    ``where`` is ``loc:<ids>`` of its locations (``fpv`` 2), or the place text (older imports)."""
    import hashlib

    utc = datetime.UTC
    text = f"{name}|{starts_at.astimezone(utc).isoformat()}|{ends_at.astimezone(utc).isoformat()}|{where}"
    return hashlib.sha1(text.encode(), usedforsecurity=False).hexdigest()[:16]


def _where(locations) -> str:
    return "loc:" + ",".join(str(pk) for pk in sorted(f.pk for f in locations))


def _same_place(a: str, b: str) -> bool:
    return " ".join(a.split()).lower() == " ".join(b.split()).lower()


def write_imported_event(
    tournament, *, number, name, starts_at, ends_at, place, leagues, teams, ref
) -> str:
    """Create or update the event of CatiGoal entry ``number``; one of ``created``, ``updated``,
    ``conflict`` (hand-edited since the last import, left alone) or ``unchanged``.

    The caller holds the tournament lock (the import's own transaction). New events are
    internal drafts (kind interview); an update touches only name, time and location, never the
    audience or visibility, so teams a host attached stay. ``place`` names a location: an
    existing one of that name, else a new room (``core.fields.locations.room``), made only when the
    entry is created or updated.
    """
    from core.fields.locations import room

    wanted = " ".join(place.split())
    found = (
        Field.objects.filter(tournament=tournament, name__iexact=wanted).order_by("pk").first()
        if wanted
        else None
    )
    existing = next(
        (
            e
            for e in TeamEvent.objects.filter(tournament=tournament)
            if (e.external_ref or {}).get("catigoal", {}).get("number") == number
        ),
        None,
    )

    def written(locations):
        fp = import_fingerprint(name, starts_at, ends_at, _where(locations))
        return {"catigoal": {**ref, "number": number, "fp": fp, "fpv": 2}}

    locations = [found] if found else []
    if existing is None:
        locations = [room(tournament, wanted)] if wanted else []
        event = TeamEvent.objects.create(
            tournament=tournament,
            name=name,
            starts_at=starts_at,
            ends_at=ends_at,
            external_ref=written(locations),
            # An imported entry that names no league and no team would otherwise be read as
            # an event for the whole competition: it stays a note until a host sets its scope.
            scheduling="" if (leagues or teams) else "info",
        )
        event.fields.set(locations)
        event.leagues.set(leagues)
        event.teams.set(teams)
        return "created"
    old = existing.external_ref["catigoal"]
    held = list(existing.fields.all())
    if old.get("fpv") == 2:
        untouched = old.get("fp") == import_fingerprint(
            existing.name, existing.starts_at, existing.ends_at, _where(held)
        )
    else:
        # Older imports hashed the place text; the migration made it a location whose name may
        # differ in case or spaces only, which is no hand edit.
        label = existing.place_label
        texts = {label, *([place] if _same_place(place, label) else [])}
        untouched = old.get("fp") in {
            import_fingerprint(existing.name, existing.starts_at, existing.ends_at, t)
            for t in texts
        }
    if not untouched:
        return "conflict"
    same = (
        (existing.name, existing.starts_at, existing.ends_at) == (name, starts_at, ends_at)
        and (bool(found) or not wanted)
        and [f.pk for f in held] == [f.pk for f in locations]
    )
    if same:
        if old.get("last_published") != ref.get("last_published") or old.get("fpv") != 2:
            existing.external_ref = written(held)
            existing.save(update_fields=["external_ref", "updated_at"])
        return "unchanged"
    if wanted and not found:
        locations = [room(tournament, wanted)]
    existing.name, existing.starts_at, existing.ends_at = name, starts_at, ends_at
    existing.external_ref = written(locations)
    existing.save()
    existing.fields.set(locations)
    return "updated"
