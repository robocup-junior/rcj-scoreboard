"""Query, filter and render helpers behind the host Activity page and its CSV."""

import copy
import datetime
import logging
from dataclasses import dataclass
from zoneinfo import ZoneInfo

from auditlog.models import LogEntry
from auditlog.registry import auditlog
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import FieldDoesNotExist
from django.db.models import QuerySet
from django.utils import dateformat

from core.models import Tournament

logger = logging.getLogger(__name__)

#: action -> (label, pill class)
ACTIONS = {
    LogEntry.Action.CREATE: ("created", "ok"),
    LogEntry.Action.UPDATE: ("updated", "mute"),
    LogEntry.Action.DELETE: ("deleted", "warn"),
}

#: How an unset value (``None``, stored as ``"None"``, or blank) reads in a diff.
BLANK = "—"
#: Same format as the When column on the Activity page.
DATETIME_FORMAT = "D j M H:i"
#: How many of a created object's values the Change column shows.
SUMMARY_FIELDS = 3
#: Values that say nothing about a created / deleted object (empty JSON included).
_EMPTY_VALUES = frozenset({BLANK, "{}", "[]"})


def tournament_entries(tournament: Tournament) -> QuerySet[LogEntry]:
    """Entries stamped with this tournament; pre-launch rows carry no stamp and stay hidden."""
    return LogEntry.objects.filter(additional_data__tournament_id=tournament.pk)


_MAX_DB_INT = 2**63 - 1  # larger ids overflow the database's integer binding


def _int_or_none(value) -> int | None:
    try:
        number = int(value)
    except TypeError, ValueError:
        return None
    return number if 0 < number <= _MAX_DB_INT else None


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


def _midnight(day: datetime.date, tz, *, days_after: int = 0) -> datetime.datetime | None:
    """Start of ``day`` (+ ``days_after``) in ``tz`` as UTC; ``None`` (no bound) when that
    falls outside what ``datetime`` can hold, e.g. ``?to=9999-12-31``."""
    try:
        day += datetime.timedelta(days=days_after)
        return datetime.datetime.combine(day, datetime.time(), tz).astimezone(datetime.UTC)
    except OverflowError:
        return None


def activity_queryset(tournament: Tournament, flt: ActivityFilter) -> QuerySet[LogEntry]:
    qs = tournament_entries(tournament)
    if flt.actor_id is not None:
        qs = qs.filter(actor_id=flt.actor_id)
    if flt.kind is not None:
        qs = qs.filter(content_type_id=flt.kind)
    tz = ZoneInfo(tournament.timezone)
    if flt.date_from is not None and (start := _midnight(flt.date_from, tz)) is not None:
        qs = qs.filter(timestamp__gte=start)
    if flt.date_to is not None and (end := _midnight(flt.date_to, tz, days_after=1)) is not None:
        qs = qs.filter(timestamp__lt=end)
    return qs.select_related("actor", "content_type").order_by("-timestamp", "-pk")


def who_label(entry: LogEntry) -> str:
    """The actor's email; if the account is gone, the email auditlog stored with the entry."""
    email = entry.actor.email if entry.actor is not None else entry.actor_email
    if not email:
        # The break-glass management commands (core/break_glass.py) run with no account.
        if (entry.additional_data or {}).get("via") == "cli":
            return "Server command line"
        return "System"
    via = (entry.additional_data or {}).get("via_token")
    if via:
        return f"Referee app link for {via['match']} (issued by {email})"
    return email


def change_rows(
    entry: LogEntry, fk_names: dict | None = None, *, tz: datetime.tzinfo
) -> list[tuple[str, str, str]]:
    """(field label, old, new) per changed field; times in ``tz``, unset values as ``BLANK``.

    auditlog resolves every foreign-key value with its own query. Pass one shared
    ``fk_names`` dict across entries to resolve each (model, pk) only once. An entry
    auditlog cannot display still gets rows, with its values as stored.
    """
    try:
        return _change_rows(_with_text_values(entry), fk_names, tz=tz)
    except Exception:
        # One malformed entry (another writer, a removed model) must not break the page.
        logger.warning("Activity: showing LogEntry %s raw", entry.pk, exc_info=True)
        return _raw_rows(entry)


def _change_rows(
    entry: LogEntry, fk_names: dict | None, *, tz: datetime.tzinfo
) -> list[tuple[str, str, str]]:
    if fk_names is not None:
        resolve = entry._get_changes_display_for_fk_field

        def cached(field, value):
            key = (field.related_model, value)
            if key not in fk_names:
                fk_names[key] = resolve(field, value)
            return fk_names[key]

        entry._get_changes_display_for_fk_field = cached
    display = entry.changes_display_dict
    # auditlog renders datetimes in settings.TIME_ZONE (UTC); redo them from the raw values.
    for label, values in _datetime_changes(entry):
        if label in display:
            display[label] = [_local_datetime(value, tz) for value in values]
    # Auto-updated timestamps move on every save and only bury the real change.
    for field, label, _ in _labelled_fields(entry):
        if getattr(field, "auto_now", False):
            display.pop(label, None)
    # Link (m2m) changes are stored as {"type", "operation", "objects"}, not as an old/new
    # pair, and changes_display_dict flattens that dict into its keys; read them raw.
    links = {label: values for _, label, values in _labelled_fields(entry) if _is_link(values)}
    # PostgreSQL's jsonb does not keep key order, so sort by model field order (fields the
    # model no longer has go last, by name) to show the same order on every database.
    model = entry.content_type.model_class()
    fields = list(model._meta.get_fields()) if model is not None else []
    position = {label: fields.index(field) for field, label, _ in _labelled_fields(entry)}
    display = dict(
        sorted(display.items(), key=lambda item: (position.get(item[0], len(fields)), item[0]))
    )
    rows = []
    for label, values in display.items():
        # A reverse-side add (``league.fields.add(field)``) is logged on the League under
        # the Field's ``leagues`` name, so no League field labels it; its value stays raw.
        link = links.get(label) or (values if _is_link(values) else None)
        if link is not None:
            verb = "added" if link.get("operation") == "add" else "removed"
            rows.append((label, BLANK, f"{verb} {', '.join(link.get('objects', []))}"))
        else:
            old, new = values
            rows.append((label, _blank(old), _blank(new)))
    return rows


def _is_link(values) -> bool:
    return isinstance(values, dict) and values.get("type") == "m2m"


def _with_text_values(entry: LogEntry) -> LogEntry:
    """``entry``, or a copy of it whose old/new values are text as auditlog writes them.

    Hand-written entries can hold ints, dicts or lists (``"version": [2, 3]``), which
    ``changes_display_dict`` cannot truncate; link changes are left as they are.
    """
    changes = entry.changes_dict
    text = {name: v if _is_link(v) else _text_pair(v) for name, v in changes.items()}
    if text == changes:
        return entry
    entry = copy.copy(entry)  # the caller's entry keeps what was stored
    entry.changes = text
    return entry


def _text_pair(values) -> list[str]:
    if isinstance(values, list | tuple) and len(values) == 2:
        return [_text(value) for value in values]
    return ["None", _text(values)]  # not an old/new pair: show it as the new value


def _text(value) -> str:
    """A stored value as text: ``{"1": "main"}`` reads ``1: main``, a list its items."""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return ", ".join(f"{key}: {_text(item)}" for key, item in value.items())
    if isinstance(value, list | tuple):
        return ", ".join(_text(item) for item in value)
    return str(value)  # None reads "None", which shows as BLANK like auditlog's own


def _raw_rows(entry: LogEntry) -> list[tuple[str, str, str]]:
    changes = entry.changes_dict
    if not isinstance(changes, dict):
        return [("changes", BLANK, _blank(_text(changes)))]
    rows = []
    for name, values in changes.items():
        old, new = _text_pair(values)
        rows.append((str(name), _blank(old), _blank(new)))
    return rows


def snapshot_rows(
    entry: LogEntry, fk_names: dict | None = None, *, tz: datetime.tzinfo
) -> list[tuple[str, str]]:
    """(field label, value) for a created or deleted entry: the object's own values, in model
    field order, humanised like ``change_rows``.

    Leaves out what says nothing about the object: the primary key, auto timestamps, reverse
    relations (auditlog records them as e.g. ``core.StageEntry.None``), the tournament the
    page is already scoped to, and blank values.
    """
    side = 2 if entry.action == LogEntry.Action.CREATE else 1  # the value that exists
    fields = {label: field for field, label, _ in _labelled_fields(entry)}
    model = entry.content_type.model_class()
    order = {f: i for i, f in enumerate(model._meta.get_fields())} if model is not None else {}
    kept = []
    for row in change_rows(entry, fk_names, tz=tz):
        label, value = row[0], row[side]
        field = fields.get(label)
        if value in _EMPTY_VALUES or (field is not None and _says_nothing(field)):
            continue
        kept.append((order.get(field, len(order)), label, value))
    return [(label, value) for _, label, value in sorted(kept, key=lambda item: item[0])]


def _says_nothing(field) -> bool:
    if not field.concrete or field.primary_key:
        return True
    if getattr(field, "auto_now", False) or getattr(field, "auto_now_add", False):
        return True
    return field.is_relation and field.related_model is Tournament


def _labelled_fields(entry: LogEntry):
    """(model field, display label, raw values) per field in the entry, labelled as
    auditlog labels it in ``changes_display_dict``; fields the model no longer has are skipped."""
    model = entry.content_type.model_class()
    if model is None:
        return
    mapping = auditlog.get_model_fields(model)["mapping_fields"] if auditlog.contains(model) else {}
    for name, values in entry.changes_dict.items():
        try:
            field = model._meta.get_field(name)
        except FieldDoesNotExist:
            continue
        yield field, mapping.get(field.name, getattr(field, "verbose_name", field.name)), values


def _datetime_changes(entry: LogEntry):
    """(display label, raw values) for each DateTimeField in the entry."""
    for field, label, values in _labelled_fields(entry):
        if getattr(field, "choices", None) or field.get_internal_type() != "DateTimeField":
            continue
        yield label, values


def _local_datetime(value, tz) -> str:
    try:
        moment = datetime.datetime.fromisoformat(value)
    except TypeError, ValueError:
        return value  # "None", blank, or not a timestamp: shown as stored
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=datetime.UTC)
    return dateformat.format(moment.astimezone(tz), DATETIME_FORMAT)


def _blank(value):
    return BLANK if value is None or value in ("None", "") else value


def filter_choices(tournament: Tournament) -> dict:
    entries = tournament_entries(tournament)
    actors = get_user_model().objects.filter(pk__in=entries.values("actor_id")).order_by("email")
    kinds = ContentType.objects.filter(pk__in=entries.values("content_type_id"))
    return {
        "actors": list(actors),
        "kinds": sorted(((kind.pk, kind.name) for kind in kinds), key=lambda pair: pair[1]),
    }
