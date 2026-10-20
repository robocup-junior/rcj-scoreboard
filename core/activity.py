"""Query, filter and render helpers behind the host Activity page and its CSV."""

import datetime
from dataclasses import dataclass
from zoneinfo import ZoneInfo

from auditlog.models import LogEntry
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.db.models import QuerySet

from core.models import Tournament

#: action -> (label, pill class)
ACTIONS = {
    LogEntry.Action.CREATE: ("created", "ok"),
    LogEntry.Action.UPDATE: ("updated", "mute"),
    LogEntry.Action.DELETE: ("deleted", "warn"),
}


def tournament_entries(tournament: Tournament) -> QuerySet[LogEntry]:
    """Entries stamped with this tournament; pre-launch rows carry no stamp and stay hidden."""
    return LogEntry.objects.filter(additional_data__tournament_id=tournament.pk)


def _int_or_none(value) -> int | None:
    try:
        return int(value)
    except TypeError, ValueError:
        return None


def _date_or_none(value) -> datetime.date | None:
    try:
        return datetime.date.fromisoformat(value)
    except TypeError, ValueError:
        return None


@dataclass(frozen=True)
class ActivityFilter:
    actor_id: int | None = None
    kind: int | None = None  # ContentType pk
    date_from: datetime.date | None = None
    date_to: datetime.date | None = None

    @classmethod
    def from_query(cls, query, tournament: Tournament) -> ActivityFilter:
        """Parse ``who``/``what``/``from``/``to``; anything invalid or foreign is dropped."""
        entries = tournament_entries(tournament)
        actor_id = _int_or_none(query.get("who"))
        if actor_id is not None and not entries.filter(actor_id=actor_id).exists():
            actor_id = None
        kind = _int_or_none(query.get("what"))
        if kind is not None and not entries.filter(content_type_id=kind).exists():
            kind = None
        return cls(
            actor_id=actor_id,
            kind=kind,
            date_from=_date_or_none(query.get("from")),
            date_to=_date_or_none(query.get("to")),
        )

    def query_params(self) -> dict[str, str]:
        """The active filters as querystring parameters (for the CSV link)."""
        params = {
            "who": self.actor_id,
            "what": self.kind,
            "from": self.date_from,
            "to": self.date_to,
        }
        return {key: str(value) for key, value in params.items() if value is not None}


def activity_queryset(tournament: Tournament, flt: ActivityFilter) -> QuerySet[LogEntry]:
    qs = tournament_entries(tournament)
    if flt.actor_id is not None:
        qs = qs.filter(actor_id=flt.actor_id)
    if flt.kind is not None:
        qs = qs.filter(content_type_id=flt.kind)
    tz = ZoneInfo(tournament.timezone)
    if flt.date_from is not None:
        qs = qs.filter(timestamp__gte=datetime.datetime.combine(flt.date_from, datetime.time(), tz))
    if flt.date_to is not None:
        end = flt.date_to + datetime.timedelta(days=1)
        qs = qs.filter(timestamp__lt=datetime.datetime.combine(end, datetime.time(), tz))
    return qs.select_related("actor", "content_type").order_by("-timestamp", "-pk")


def who_label(entry: LogEntry) -> str:
    if entry.actor is None:
        return "System"
    via = (entry.additional_data or {}).get("via_token")
    if via:
        return f"Referee app link for {via['match']} (issued by {entry.actor.email})"
    return entry.actor.email


def change_rows(entry: LogEntry, fk_names: dict | None = None) -> list[tuple[str, str, str]]:
    """(field label, old, new) per changed field.

    auditlog resolves every foreign-key value with its own query. Pass one shared
    ``fk_names`` dict across entries to resolve each (model, pk) only once.
    """
    if fk_names is not None:
        resolve = entry._get_changes_display_for_fk_field

        def cached(field, value):
            key = (field.related_model, value)
            if key not in fk_names:
                fk_names[key] = resolve(field, value)
            return fk_names[key]

        entry._get_changes_display_for_fk_field = cached
    return [(field, old, new) for field, (old, new) in entry.changes_display_dict.items()]


def filter_choices(tournament: Tournament) -> dict:
    entries = tournament_entries(tournament)
    actors = get_user_model().objects.filter(pk__in=entries.values("actor_id")).order_by("email")
    kinds = ContentType.objects.filter(pk__in=entries.values("content_type_id"))
    return {
        "actors": list(actors),
        "kinds": sorted(((kind.pk, kind.name) for kind in kinds), key=lambda pair: pair[1]),
    }
