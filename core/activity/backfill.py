"""Re-tag old Activity entries up to the current ``TAG_VERSION`` (#399, D-ACT-2).

Entries are tagged when they are written (``core.activity.audit``). Entries written under an older
version of the rules, or before there were any, are brought up to date here by the
``backfill_activity_tags`` command, run at deploy. The tagger is the write-time one: this
module only finds the ids an old entry involves, from its own recorded values and, for the
rows it points at, the current database (or, for a deleted row, that row's own log entries).
``core.activity.audit.tag_data`` then classifies the entry exactly as it would be today.

Approximations, because an old entry cannot be replayed exactly:

- An entry written before imports and command-line runs were marked reads as ``web`` (or
  ``system`` with no address).
- A match entry names the referees assigned NOW, not those assigned when it was written.
- A module entry cannot say which match was in progress; it gets no match.
- Rows a hop needs that are gone and have no entries of their own leave that id out, and the
  entry is counted as unresolved in the report.

``involves`` already on an entry (written under an older version) is kept and added to.
"""

from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from typing import Any

from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Model, Q

from core.activity.audit import SITE_SCOPE, field_name, tag_data
from core.activity.tags import (
    DELETE,
    TAG_VERSION,
    UPDATE,
    Tags,
    _ids,
    involvement,
    merge_involves,
    read_path,
    write_context_of,
)

#: Markers the audit layer derives; everything else on an entry (``via_token``, ``import``,
#: ``unchanged``, ...) is kept. ``event`` and ``source`` are re-derived unless they can only
#: have been set by a marker (below).
_DERIVED = ("category", "tag_v")
#: Events and sources a marker sets; the rules cannot derive them, so they are kept.
_MARKER_EVENTS = frozenset({"match_reopen"})
_MARKER_SOURCES = frozenset({"import", "cli", "portal"})
#: Write contexts that depend on the moment of the write ("a match is in progress now").
_TIME_DEPENDENT_CONTEXTS = frozenset({"soccer.activity_context:module_context"})


def pending(*, tournament_id: int | None = None):
    """Tournament entries whose tags are missing or older than ``TAG_VERSION``.

    Site entries never carry tournament tags and are left alone.
    """
    entries = LogEntry.objects.filter(additional_data__tournament_id__isnull=False).filter(
        Q(additional_data__tag_v__isnull=True) | Q(additional_data__tag_v__lt=TAG_VERSION)
    )
    if tournament_id is not None:
        entries = entries.filter(additional_data__tournament_id=tournament_id)
    return entries


def batches(entries, size: int) -> Iterator[list[LogEntry]]:
    """``entries`` in lists of ``size``, oldest first, by primary key (so a dry run, which
    changes nothing, walks the same way as a real one)."""
    last = 0
    while True:
        batch = list(
            entries.filter(pk__gt=last).select_related("content_type").order_by("pk")[:size]
        )
        if not batch:
            return
        last = batch[-1].pk
        yield batch


@dataclass
class Report:
    """What a run did, per model label."""

    tagged: Counter = field(default_factory=Counter)
    unresolved: Counter = field(default_factory=Counter)
    skipped: Counter = field(default_factory=Counter)  # no tags for the model / no model

    @property
    def total(self) -> int:
        return sum(self.tagged.values())


@dataclass
class _Row:
    """A row an entry points at: the live object, and/or the values its entries recorded."""

    model: type[Model]
    pk: Any
    obj: Model | None = None
    recorded: dict = field(default_factory=dict)  # attname -> raw value

    def attr(self, attname: str):
        if attname in self.recorded:
            return self.recorded[attname]
        return getattr(self.obj, attname, None) if self.obj is not None else None


def _recorded_values(entry: LogEntry, model) -> dict:
    """``attname -> value`` from an entry's own recorded values: the changes (the new side,
    or for a delete the old side) over, for an update, the ``unchanged`` record."""
    data = entry.additional_data if isinstance(entry.additional_data, dict) else {}
    named = dict(data.get("unchanged") or {}) if entry.action == UPDATE else {}
    changes = entry.changes if isinstance(entry.changes, dict) else {}
    for key, pair in changes.items():
        if isinstance(pair, list | tuple) and len(pair) >= 2:
            named[field_name(model, key)] = pair[0] if entry.action == DELETE else pair[1]
    out = {}
    for name, value in named.items():
        try:
            out[model._meta.get_field(name).attname] = value
        except Exception:
            continue
    return out


class Resolver:
    """Finds the ids a batch of entries involves, with a cache of the rows it reads."""

    def __init__(self):
        self._rows: dict[tuple, _Row | None] = {}
        self.unresolved = False

    # --- rows -----------------------------------------------------------------------

    def preload(self, model: type[Model], pks: Iterable) -> None:
        """Fetch ``model`` rows for ``pks`` in one query and cache them."""
        wanted = {pk for pk in pks if (model, pk) not in self._rows}
        for obj in model._base_manager.filter(pk__in=wanted):
            self._rows[(model, obj.pk)] = _Row(model, obj.pk, obj=obj)

    def row(self, model: type[Model], pk) -> _Row | None:
        """The live row, else what its own log entries recorded, else ``None``."""
        key = (model, pk)
        if key not in self._rows:
            self.preload(model, [pk])
        if self._rows.get(key) is None:
            self._rows[key] = self._from_history(model, pk)
        return self._rows[key]

    def _from_history(self, model: type[Model], pk) -> _Row | None:
        history = LogEntry.objects.filter(
            content_type=ContentType.objects.get_for_model(model), object_pk=str(pk)
        ).order_by("timestamp", "pk")
        recorded: dict = {}
        for entry in history:
            recorded.update(_recorded_values(entry, model))
        return _Row(model, pk, recorded=recorded) if recorded else None

    # --- paths ----------------------------------------------------------------------

    def value(self, row: _Row, path: str):
        """The value at ``path`` from ``row``: an id, a list of them, or ``None``."""
        head, _, rest = path.partition("__")
        if head == "pk":
            return row.pk
        field_ = row.model._meta.get_field(head)  # also finds a column by its attname
        if not field_.concrete or field_.many_to_many:  # a reverse link (one to many, one to one)
            if row.obj is None:
                self.unresolved = True  # a deleted row's related rows are not recoverable
                return []
            return read_path(row.obj, path)
        if not rest:
            return row.attr(field_.attname)
        pks = _ids([row.attr(field_.attname)])
        if not pks:
            return None
        target = self.row(field_.related_model, pks[0])
        if target is None:
            self.unresolved = True
            return None
        return self.value(target, rest)

    def involves(self, entry: LogEntry, model, tags: Tags) -> dict:
        own = self.row(model, model._meta.pk.to_python(entry.object_pk))
        row = _Row(model, own.pk if own else entry.object_pk, obj=own.obj if own else None)
        if own is not None:
            row.recorded = dict(own.recorded)
        row.recorded.update(_recorded_values(entry, model))
        values = {path: self.value(row, path) for path in tags.paths(entry.action)}
        return involvement(tags, values)


def _clean(data: dict) -> dict:
    """``data`` minus the keys the write-time rules derive again."""
    data = {k: v for k, v in data.items() if k not in _DERIVED}
    if data.get("event") not in _MARKER_EVENTS:
        data.pop("event", None)
    if data.get("source") not in _MARKER_SOURCES:
        data.pop("source", None)
    return data


def retag(entry: LogEntry, resolver: Resolver, tags: Tags, model) -> dict:
    """``entry``'s new ``additional_data``: its old data re-tagged by the write-time rules."""
    data = _clean(dict(entry.additional_data))
    resolver.unresolved = False
    computed = resolver.involves(entry, model, tags)
    data["involves"] = merge_involves(computed, data.get("involves") or {})
    if (
        tags.write_context
        and tags.write_context not in _TIME_DEPENDENT_CONTEXTS
        and "context" not in data
    ):
        live = resolver.row(model, model._meta.pk.to_python(entry.object_pk))
        if live is not None and live.obj is not None:
            data.update(write_context_of(live.obj))
    tag_data(entry, data, web=bool(entry.remote_addr))
    return data


def _stamp_skipped(entry: LogEntry) -> LogEntry | None:
    """A skipped entry marked as handled at this version, so it stops counting as pending.

    The tags themselves stay as they are (``involves`` is only added, empty); a bump of
    ``TAG_VERSION`` makes the entry a candidate again. Entries without a dict are left alone.
    """
    if not isinstance(entry.additional_data, dict):
        return None
    data = dict(entry.additional_data)
    data["tag_v"] = TAG_VERSION
    data.setdefault("involves", {})
    entry.additional_data = data
    return entry


def retag_batch(batch: list[LogEntry], report: Report, *, apply: bool) -> int:
    """Re-tag one batch in a transaction; return how many entries changed.

    Only ``additional_data`` of ``LogEntry`` rows is written, and ``LogEntry`` is not
    audit-registered (an audit entry is not itself audited), so the audit guard has nothing
    to log for it. Nothing is written without ``apply``.
    """
    from core.activity.tags import TAGS

    resolver = Resolver()
    by_model: dict[type[Model], list[LogEntry]] = {}
    stamped: list[LogEntry] = []
    for entry in batch:
        data = entry.additional_data
        model = entry.content_type.model_class()
        label = model._meta.label if model else f"{entry.content_type.app_label}.?"
        if (
            model is None
            or label not in TAGS
            or not isinstance(data, dict)
            or data.get("scope") == SITE_SCOPE
        ):
            report.skipped[label] += 1
            if isinstance(data, dict) and data.get("scope") != SITE_SCOPE:
                stamped.append(entry)
            continue
        by_model.setdefault(model, []).append(entry)
    changed = []
    for model, entries in by_model.items():
        pks = []
        for entry in entries:
            try:
                pks.append(model._meta.pk.to_python(entry.object_pk))
            except ValidationError, TypeError, ValueError:
                continue
        resolver.preload(model, pks)
        for entry in entries:
            try:
                entry.additional_data = retag(entry, resolver, TAGS[model._meta.label], model)
            except ValidationError, TypeError, ValueError:
                report.skipped[model._meta.label] += 1
                stamped.append(entry)
                continue
            report.tagged[model._meta.label] += 1
            if resolver.unresolved:
                report.unresolved[model._meta.label] += 1
            changed.append(entry)
    if apply and (changed or stamped):
        stamped = [done for entry in stamped if (done := _stamp_skipped(entry)) is not None]
        with transaction.atomic():
            LogEntry.objects.bulk_update([*changed, *stamped], ["additional_data"])
    return len(changed)
