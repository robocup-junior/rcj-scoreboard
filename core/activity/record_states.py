"""The whole audited record before and after an entry, reconstructed from the object's
other entries where one entry does not hold it (the Activity page's record columns)."""

import copy
import datetime
import logging
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass

from auditlog.models import LogEntry, _get_manager_from_settings
from auditlog.registry import auditlog
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db.models import Prefetch, Q
from django.utils.encoding import smart_str

from core.activity.audit import (
    LINKS_EXACT,
    RECORD_VALUE_LIMIT,
    audited_fields,
    field_name,
    record_state,
)
from core.activity.page import _blank, _display, _is_link, _label, _labelled_fields, _text_pair

logger = logging.getLogger(__name__)


def _labels(model) -> dict[str, str]:
    names = [*_names(model), *_link_names(model)]
    return {name: _label(model, model._meta.get_field(name)) for name in names}


@dataclass(frozen=True)
class RecordState:
    """The record on one side of an entry: ``(label, value, changed)`` per audited field, in
    model field order, then the many-to-many fields as the full membership. ``value`` is
    ``None`` where the log cannot account for the field, or where it is over
    ``RECORD_VALUE_LIMIT`` characters. ``reconstructed``: some values come from the object's
    other entries, not this one (a membership always does, and does not count)."""

    rows: list[tuple[str, str | None, bool]]
    reconstructed: bool

    def text(self) -> str:
        """``field: value; ...`` for the CSV."""
        values = "; ".join(f"{label}: {UNKNOWN if v is None else v}" for label, v, _ in self.rows)
        return f"(reconstructed) {values}" if self.reconstructed else values


#: How a field the log cannot account for reads.
UNKNOWN = "unknown"


def record_states(
    entries: Iterable[LogEntry], fk_names: dict | None = None, *, tz: datetime.tzinfo
) -> dict[int, tuple[RecordState | None, RecordState | None]]:
    """``entry.pk -> (before, after)``: the whole audited record around each entry.

    A create has no before and a delete no after; both record every field. So does an
    update that stores the record's other fields (``unchanged``, see ``core.activity.audit``). For
    an older update the rest is replayed from the object's other entries, forward from its
    create and backward from the row as it is now; a field neither direction accounts for,
    or on which they disagree, is unknown, and so is any value over ``RECORD_VALUE_LIMIT``
    characters, however the entry is read. A many-to-many field's membership is always replayed
    from the object's link entries (forward from its create, backward from the current
    members); a change made on the other side of the relation is not in them, so the two
    directions then disagree and the membership reads unknown, as it does before a removal
    that does not list exactly the members removed (``_link_deltas``). Queries: one for the
    histories, one per model for the current rows and one per model the foreign keys point at (plus one per nullable
    foreign key of that model), however many entries.
    """
    sides = {}
    incomplete = defaultdict(set)  # model -> object pks whose history is replayed
    for entry in entries:
        model = entry.content_type.model_class()
        if model is None or not _names(model):
            continue
        side = _Sides(entry, model, *_recorded(entry, model))
        sides[entry.pk] = side
        if side.incomplete():
            incomplete[model].add(entry.object_pk)
    replays = _replay_all(incomplete)
    for side in sides.values():
        if side.incomplete():
            replay = replays.get((side.model, side.entry.object_pk))
            side.fill(*(replay[side.entry.pk] if replay else ({}, {}, {}, {})))
    if fk_names is not None:
        _prefetch_fk_names(sides.values(), fk_names)
    return {pk: side.render(fk_names, tz=tz) for pk, side in sides.items()}


def _link_names(model) -> list[str]:
    """The audited many-to-many fields, in model order; their entries hold a delta, not a
    value, so the page replays their membership. A masked one is left out: its entries hold no
    members to replay, and the current ones are not the log's to show."""
    if not auditlog.contains(model):
        return []
    # auditlog's public ``get_model_fields`` leaves the m2m list out.
    wanted = set(auditlog._registry[model]["m2m_fields"])
    wanted -= set(auditlog.get_model_fields(model)["mask_fields"])
    return [f.name for f in model._meta.many_to_many if f.name in wanted]


def _members(names: Iterable[str]) -> str:
    return ", ".join(sorted(names)) or "None"


def _link_deltas(entry: LogEntry, model) -> dict[str, tuple[bool, frozenset[str], bool]]:
    """``field -> (added?, member names, exact?)`` for each many-to-many change in the entry.

    An add is exact (Django logs only the rows it inserts). A removal is exact only when the
    entry says so (``core.activity.audit.LINKS_EXACT``): auditlog's own receiver logs a ``clear()`` as
    removing every row of the target model, and a ``remove()`` of a non-member as removed.
    Such a removal still leaves the right members after it, but not before it."""
    links = set(_link_names(model))
    data = entry.additional_data if isinstance(entry.additional_data, dict) else {}
    deltas = {}
    raw = entry.changes_dict if isinstance(entry.changes_dict, dict) else {}
    for key, values in raw.items():
        name = field_name(model, key)
        if name in links and _is_link(values) and isinstance(values.get("objects"), list):
            objects = frozenset(smart_str(o) for o in values["objects"])
            added = values.get("operation") == "add"
            deltas[name] = (added, objects, added or data.get(LINKS_EXACT) is True)
    return deltas


def _names(model) -> list[str]:
    """The audited fields the Before / After columns show, in model order; like the Change
    column, they leave out auto-updated timestamps."""
    return [
        f.name
        for f in audited_fields(model)
        if not f.primary_key and not getattr(f, "auto_now", False)
    ]


@dataclass
class _Sides:
    entry: LogEntry
    model: type
    before: dict | None  # field -> stored value; an unknown field is left out
    after: dict | None
    changed: set[str]
    reconstructed: bool = False

    def _missing_fields(self) -> bool:
        """An update that does not record every field on both sides."""
        if self.before is None or self.after is None:
            return False
        names = set(_names(self.model))
        return not (names <= self.before.keys() and names <= self.after.keys())

    def incomplete(self) -> bool:
        """Whether the replay has something to add: fields an update does not record, or the
        membership of a many-to-many field (never recorded)."""
        return self._missing_fields() or (self.before is not None and bool(_link_names(self.model)))

    def fill(self, fwd_before, fwd_after, bwd_before, bwd_after):
        """Take the fields this entry does not record from the replay, where it agrees."""
        rebuild = self._missing_fields()
        links = set(_link_names(self.model))

        def pick(values):
            return values if rebuild else {k: v for k, v in values.items() if k in links}

        if self.before is not None:
            self.before = _merge(self.before, pick(fwd_before), pick(bwd_before))
        if self.after is not None:
            self.after = _merge(self.after, pick(fwd_after), pick(bwd_after))
        self.reconstructed = rebuild

    def render(self, fk_names, *, tz) -> tuple[RecordState | None, RecordState | None]:
        before, after = self.before or {}, self.after or {}
        names = _names(self.model)
        links = _link_names(self.model)
        pairs = {
            name: [before.get(name) or "None", after.get(name) or "None"]
            for name in names
            if name in before or name in after
        }
        try:
            values = _display_by_name(self.entry, pairs, fk_names, tz=tz)
        except Exception:
            # One malformed entry (another writer, a removed model) must not break the page.
            logger.warning(
                "Activity: showing LogEntry %s's record raw", self.entry.pk, exc_info=True
            )
            values = {name: (_blank(old), _blank(new)) for name, (old, new) in pairs.items()}
        labels = _labels(self.model)

        def side(state, index):
            if state is None:
                return None
            rows = [
                (
                    labels.get(name, name),
                    values[name][index] if state.get(name) is not None else None,
                    name in self.changed,
                )
                for name in names
            ]
            for name in links:
                members = state.get(name)
                rows.append(
                    (
                        labels.get(name, name),
                        None if members is None else _blank(_members(members)),
                        name in self.changed,
                    )
                )
            return RecordState(rows=rows, reconstructed=self.reconstructed)

        return side(self.before, 0), side(self.after, 1)


def _recorded(entry: LogEntry, model) -> tuple[dict | None, dict | None, set[str]]:
    """``(before, after, changed fields)`` as the entry itself records them; nothing for an
    entry too malformed to read (a replay then starts afresh after it, as after a delete)."""
    try:
        return _read_recorded(entry, model)
    except Exception:
        logger.warning("Activity: cannot read LogEntry %s's record", entry.pk, exc_info=True)
        return None, None, set()


def _read_recorded(entry: LogEntry, model) -> tuple[dict | None, dict | None, set[str]]:
    names = _names(model)
    links = _link_names(model)
    raw = entry.changes_dict if isinstance(entry.changes_dict, dict) else {}
    changes = {}
    for key, values in raw.items():
        name = field_name(model, key)
        if name in names and not _is_link(values):
            changes[name] = [_bounded(_canonical(model, name, v)) for v in _text_pair(values)]
    changed_links = set(_link_deltas(entry, model))
    if entry.action in (LogEntry.Action.CREATE, LogEntry.Action.DELETE):
        index = 1 if entry.action == LogEntry.Action.CREATE else 0
        # auditlog leaves out the fields that are None, so a missing field is blank if it
        # can be; a missing NOT NULL field means the entry is incomplete: unknown.
        values = {}
        for name in names:
            if name in changes:
                values[name] = changes[name][index]
            elif model._meta.get_field(name).null:
                values[name] = "None"
        if index:
            # A new row has no members yet (a form adds them after the save, as link entries).
            values.update({name: frozenset() for name in links})
        return (None, values, set()) if index else (values, None, set())
    if entry.action != LogEntry.Action.UPDATE:
        return None, None, set()
    data = entry.additional_data if isinstance(entry.additional_data, dict) else {}
    unchanged = data.get("unchanged")
    base = {}
    for key, value in (unchanged if isinstance(unchanged, dict) else {}).items():
        name = field_name(model, key)
        if name in names and isinstance(value, str):
            base[name] = _bounded(_canonical(model, name, value))
    before = {**base, **{name: old for name, (old, _) in changes.items()}}
    after = {**base, **{name: new for name, (_, new) in changes.items()}}
    return before, after, set(changes) | changed_links


def _bounded(value: str) -> str | None:
    """``None`` (unknown) for a value over ``RECORD_VALUE_LIMIT``: the page never repeats a
    long text in every row, whether the entry stores it or a replay finds it."""
    return None if len(value) > RECORD_VALUE_LIMIT else value


def _canonical(model, name, value: str) -> str:
    """A datetime as auditlog writes it (naive UTC), whoever wrote the entry."""
    if model._meta.get_field(name).get_internal_type() != "DateTimeField":
        return value
    try:
        moment = datetime.datetime.fromisoformat(value)
    except TypeError, ValueError:
        return value
    if moment.tzinfo is not None:
        moment = moment.astimezone(datetime.UTC).replace(tzinfo=None)
    return str(moment)


def _replay_all(incomplete: dict) -> dict:
    """``(model, object_pk) -> {entry.pk: (fwd_before, fwd_after, bwd_before, bwd_after)}``."""
    if not incomplete:
        return {}
    query, models = Q(), {}
    for model, pks in incomplete.items():
        content_type = ContentType.objects.get_for_model(model)
        models[content_type.pk] = model
        query |= Q(content_type_id=content_type.pk, object_pk__in=pks)
    histories = defaultdict(list)
    for entry in (
        LogEntry.objects.filter(query)
        .only(
            "action", "object_pk", "content_type_id", "changes", "changes_text", "additional_data"
        )
        .order_by("timestamp", "pk")
    ):
        histories[(models[entry.content_type_id], entry.object_pk)].append(entry)
    current = {}
    for model, pks in incomplete.items():
        ids = []
        for pk in pks:
            try:
                ids.append(model._meta.pk.to_python(pk))
            except ValidationError:
                continue
        links = _link_names(model)
        # select_related(): the linked rows are shown by name, and most names name a parent.
        linked = [
            Prefetch(
                name,
                queryset=model._meta.get_field(
                    name
                ).related_model._default_manager.select_related(),
            )
            for name in links
        ]
        rows = model._base_manager.filter(pk__in=ids).prefetch_related(*linked)
        for obj in rows:
            state = {
                name: _bounded(_canonical(model, name, value))
                for name, value in record_state(obj, limit=None).items()
            }
            for name in links:
                state[name] = frozenset(smart_str(m) for m in getattr(obj, name).all())
            current[(model, str(obj.pk))] = state
    return {key: _replay(history, key[0], current.get(key)) for key, history in histories.items()}


def _replay(history: list[LogEntry], model, current: dict | None) -> dict:
    """Each entry's sides as the entries before it (forward) and after it plus the current
    row (backward) leave them."""
    recorded = []
    for entry in history:
        before, after = _recorded(entry, model)[:2]
        recorded.append((entry.pk, *_with_omissions(entry, model, before, after)))
        deltas = _link_deltas(entry, model)
        recorded[-1] += (deltas,)
    forward, state = {}, {}
    for pk, before, after, deltas in recorded:
        state = {} if before is None else {**state, **before}
        state_before = state
        state = {} if after is None else {**state, **after}
        state = _apply(state, deltas)
        forward[pk] = (state_before, state)
    backward, state = {}, dict(current or {})
    for pk, before, after, deltas in reversed(recorded):
        state = {} if after is None else {**state, **after}
        state_after = state
        state = _apply(state, deltas, undo=True)
        state = {} if before is None else {**state, **before}
        backward[pk] = (state, state_after)
    return {pk: (*forward[pk], *backward[pk]) for pk, *_ in recorded}


def _apply(state: dict, deltas: dict, *, undo: bool = False) -> dict:
    """``state`` after the link changes (or before them, with ``undo``). Undoing a removal
    that is not exact leaves the membership unknown: it may list rows that were never in."""
    for name, (added, objects, exact) in deltas.items():
        if state.get(name) is None:
            continue
        if undo and not exact:
            state = {**state, name: None}
            continue
        members = state[name]
        state = {**state, name: members | objects if added != undo else members - objects}
    return state


def _with_omissions(entry: LogEntry, model, before, after):
    """An update that stores its record leaves out a field it cannot hold (too long): that
    field is unknown there, not what an earlier entry left it as."""
    data = entry.additional_data
    if before is None or after is None or not isinstance(data, dict) or "unchanged" not in data:
        return before, after
    omitted = {name: None for name in _names(model) if name not in before}
    return {**omitted, **before}, {**omitted, **after}


_MISSING = object()


def _merge(recorded: dict, forward: dict, backward: dict) -> dict:
    """The entry's own values, plus each other field where the replays that know it agree."""
    merged = dict(recorded)
    for name in forward.keys() | backward.keys():
        if name in merged:
            continue
        ahead, behind = forward.get(name, _MISSING), backward.get(name, _MISSING)
        if ahead is _MISSING or behind is _MISSING or ahead == behind:
            merged[name] = behind if ahead is _MISSING else ahead
    return merged


def _prefetch_fk_names(sides: Iterable[_Sides], fk_names: dict) -> None:
    """Fill ``fk_names`` (as ``change_rows`` reads it) with one query per related model,
    plus one per nullable foreign key of it."""
    wanted = defaultdict(set)
    for side in sides:
        relations = {f.name: f for f in audited_fields(side.model) if f.is_relation}
        for values in (side.before or {}, side.after or {}):
            for name, value in values.items():
                field = relations.get(name)
                key = (field.related_model, value) if field is not None else None
                if key is not None and value != "None" and key not in fk_names:
                    wanted[field.related_model].add(value)
    for related, values in wanted.items():
        pks = {}
        for value in values:
            try:
                pks[value] = related._meta.pk.to_python(value)
            except ValidationError:
                continue  # auditlog shows such a value as stored
        # select_related(): most __str__ methods name a parent (a stage's league, ...). It
        # skips nullable foreign keys, so those come in one prefetch each (a volunteer
        # role's league) rather than one query per object.
        nullable = [
            Prefetch(f.name, queryset=_get_manager_from_settings(f.related_model).select_related())
            for f in related._meta.concrete_fields
            if f.many_to_one and f.null
        ]
        manager = _get_manager_from_settings(related)
        found = manager.select_related().prefetch_related(*nullable).in_bulk(list(pks.values()))
        for value, pk in pks.items():
            obj = found.get(pk)
            fk_names[(related, value)] = (
                smart_str(obj) if obj is not None else f"Deleted '{related.__name__}' ({value})"
            )


def _display_by_name(entry, pairs, fk_names, *, tz) -> dict:
    """``name -> (old, new)`` as the Change column shows ``pairs``."""
    synthetic = copy.copy(entry)  # the caller's entry keeps what was stored
    synthetic.changes, synthetic.changes_text = pairs, ""
    display = _display(synthetic, fk_names, tz=tz) if pairs else {}
    values = {}
    for field, label, raw in _labelled_fields(synthetic):
        old, new = display.get(label, raw)
        values[field.name] = (_blank(old), _blank(new))
    return values
