"""How one entry reads on the Activity page and in its CSV. The whole record around an entry is
reconstructed in ``core.activity.record_states``."""

import copy
import datetime
import logging

from auditlog.models import LogEntry
from auditlog.registry import auditlog
from django.core.exceptions import FieldDoesNotExist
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
DATETIME_FORMAT = "D j M H:i T"
#: How many of a created object's values the Change column shows.
SUMMARY_FIELDS = 3
#: Values that say nothing about a created / deleted object (empty JSON included).
_EMPTY_VALUES = frozenset({BLANK, "{}", "[]", "null"})
#: The generator records the queue date, not the outcome of delivery.
DIGEST_LABEL = "Daily approval digest queued"
_TOURNAMENT_AUTO = frozenset(
    field.name for field in Tournament._meta.concrete_fields if getattr(field, "auto_now", False)
)


def who_label(entry: LogEntry) -> str:
    """The actor's email; if the account is gone, the email auditlog stored with the entry."""
    email = entry.actor.email if entry.actor is not None else entry.actor_email
    data = entry.additional_data or {}
    if portal := data.get("via_portal"):
        # The signed-in contact, or the staff member viewing as the team, is named too.
        team = portal.get("name") or f"team {portal.get('team')}"
        return f"{email} (team portal of {team})" if email else f"Team portal ({team})"
    if not email:
        return "System"
    via = data.get("via_token")
    if via:
        return f"Referee app link for {via['match']} (issued by {email})"
    return email


def is_digest_entry(entry: LogEntry) -> bool:
    """Whether ``entry`` is a :data:`DIGEST_LABEL` entry: an update of its tournament that
    changes ``pending_digest_sent_on`` and, apart from auto timestamps, nothing else."""
    if entry.action != LogEntry.Action.UPDATE or entry.content_type.model_class() is not Tournament:
        return False
    changes = entry.changes_dict
    return isinstance(changes, dict) and set(changes) - _TOURNAMENT_AUTO == {
        "pending_digest_sent_on"
    }


def removed_with_label(entry: LogEntry) -> str:
    """ "removed with the robot" (team, match, run) for a row deleted along with that parent,
    as its entry's ``removed_with`` marker says (inspection/removal.py); "" otherwise."""
    data = entry.additional_data if isinstance(entry.additional_data, dict) else {}
    kind = data.get("removed_with")
    return f"removed with the {kind}" if isinstance(kind, str) and kind else ""


def change_rows(
    entry: LogEntry, fk_names: dict, *, tz: datetime.tzinfo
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


def _display(entry: LogEntry, fk_names: dict, *, tz: datetime.tzinfo) -> dict:
    """auditlog's ``changes_display_dict`` (label -> values), FK names memoised in
    ``fk_names`` and datetimes in ``tz``."""
    resolve = entry._get_changes_display_for_fk_field

    def cached(field, value):
        key = (field.related_model, value)
        if key not in fk_names:
            fk_names[key] = resolve(field, value)
        return fk_names[key]

    entry._get_changes_display_for_fk_field = cached
    display = entry.changes_display_dict
    # A masked value is no choice, so auditlog's choices lookup turns it into "None" and a
    # set value would read as blank; show what was stored ("[redacted]", "" or "None").
    model = entry.content_type.model_class()
    masked = auditlog.get_model_fields(model)["mask_fields"] if auditlog.contains(model) else []
    for field, label, values in _labelled_fields(entry):
        if field.name in masked and label in display and not _is_link(values):
            display[label] = list(values)
    # auditlog renders datetimes in settings.TIME_ZONE (UTC); redo them from the raw values.
    for label, values in _datetime_changes(entry):
        if label in display:
            display[label] = [_local_datetime(value, tz) for value in values]
    # A daily hour has no zone: drop the blank TIME_FORMAT leaves in its place.
    for field, label, _ in _labelled_fields(entry):
        if field.get_internal_type() == "TimeField" and label in display:
            display[label] = [value.rstrip() for value in display[label]]
    return display


def _change_rows(
    entry: LogEntry, fk_names: dict, *, tz: datetime.tzinfo
) -> list[tuple[str, str, str]]:
    display = _display(entry, fk_names, tz=tz)
    # Auto-updated timestamps move on every save and only bury the real change.
    for field, label, _ in _labelled_fields(entry):
        if getattr(field, "auto_now", False):
            display.pop(label, None)
    # Link (m2m) changes are stored as {"type", "operation", "objects"}, not as an old/new
    # pair, and changes_display_dict flattens that dict into its keys; read them raw.
    links = {label: values for _, label, values in _labelled_fields(entry) if _is_link(values)}
    raw = {label: values for _, label, values in _labelled_fields(entry)}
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
            stored = raw.get(label)
            rows.append(
                (label, _blank(_untruncated(old, stored, 0)), _blank(_untruncated(new, stored, 1)))
            )
    return rows


def _untruncated(shown: str, stored, side: int) -> str:
    """The stored text when auditlog cut ``shown`` for display (a long team answer): the old
    full text must stay readable, especially after a deadline. The Activity page folds long
    values (``activity/list.html``)."""
    if isinstance(shown, str) and shown.endswith("...") and isinstance(stored, list | tuple):
        full = stored[side] if len(stored) == 2 else None
        if isinstance(full, str) and full.startswith(shown[:-3]):
            return full
    return shown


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


def snapshot_rows(entry: LogEntry, fk_names: dict, *, tz: datetime.tzinfo) -> list[tuple[str, str]]:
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
    for name, values in entry.changes_dict.items():
        try:
            field = model._meta.get_field(name)
        except FieldDoesNotExist:
            continue
        yield field, _label(model, field), values


def _label(model, field) -> str:
    mapping = auditlog.get_model_fields(model)["mapping_fields"] if auditlog.contains(model) else {}
    return mapping.get(field.name, getattr(field, "verbose_name", field.name))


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
