"""Fail a test whose signal-free write to an audited model leaves no change-log entry.

``QuerySet.update()``, ``bulk_create()``, ``bulk_update()`` and the delete collector's
``SET_NULL`` updates skip auditlog's signals; the code doing them must log by hand
(``core.activity.audit.log_created`` / ``log_updated`` / ``log_change``). While a test runs (fixtures included), every
such write to an auditlog-registered model is recorded with the rows it touched and the
audited fields it changed. When the test body returns, each row must have a newer entry:
a CREATE for created rows, CREATE/UPDATE entries naming every changed field for updated
ones. Writes rolled back with their transaction or savepoint are forgotten, so a helper that
rolls back on purpose (``facet``) calls ``check_before_rollback()`` first.

Token bump (FRONTEND-ARCHITECTURE section 5, the known gap): the conflict token of a model is its
``version`` if it has one, else ``updated_at``, and ``auto_now`` is not applied by
``update()``/``bulk_update()``. So an ``update()``, ``bulk_update()`` or delete-collector write
that changes a row of an audited model with an ``updated_at`` field and no ``version`` must set
``updated_at`` itself (seed context included; only ``bulk_create`` is exempt there, and it stamps
``auto_now`` on its own). The test fails with "did not bump updated_at".

Not checked: a write that changes no audited field (``version`` on Match is excluded from
its registration, so a lock bump alone needs no entry), auto-updated timestamps
(``updated_at``: the entry's own time says when, and the Activity page never shows them), a
field that is back to its old value when the test body returns (a reorder parks rows on
temporary positions), raw SQL (see ``core/tests/test_audit_write_paths.py``).

Opt out explicitly, with a reason: ``@pytest.mark.audit_unlogged("why")`` for a whole
test, ``with unlogged_writes("why"):`` for some of its writes. Code that logs one summary entry
for a bulk change says so itself, in ``core.activity.audit.summarized(reason)``.
"""

import traceback
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from django.core.exceptions import FieldDoesNotExist

_ROOT = Path(__file__).resolve().parent.parent
_HERE = Path(__file__).resolve()

#: The running test's guard; ``None`` outside a test (or for an opted-out one).
_GUARD: ContextVar[_Guard | None] = ContextVar("audit_guard", default=None)
#: Set inside ``unlogged_writes`` and inside a tracked write (bulk_update calls update()).
_SKIP: ContextVar[bool] = ContextVar("audit_guard_skip", default=False)


@contextmanager
def unlogged_writes(reason: str):
    """Writes in this block are not checked. ``reason`` says why that is fine."""
    if not isinstance(reason, str) or not reason.strip():
        raise TypeError("unlogged_writes() needs a reason")
    token = _SKIP.set(True)
    try:
        yield
    finally:
        _SKIP.reset(token)


@dataclass
class _Write:
    model: type
    kind: str  # "create" or "update"
    rows: dict  # pk -> changed field names (empty for a create)
    before: dict  # pk -> audited values before an update, by attname
    watermark: int  # newest LogEntry pk before the write
    savepoints: tuple
    generation: int
    in_atomic: bool
    site: str


@dataclass
class _Guard:
    writes: list[_Write] = field(default_factory=list)
    #: Writes that changed rows of a tokened model without setting ``updated_at``.
    unbumped: list[str] = field(default_factory=list)
    generation: int = 0

    def forget_rolled_back(self, *, savepoint=None):
        if savepoint is not None:
            self.writes = [
                w
                for w in self.writes
                if not (w.generation == self.generation and savepoint in w.savepoints)
            ]
        else:
            self.writes = [
                w for w in self.writes if not (w.generation == self.generation and w.in_atomic)
            ]


def _site() -> str:
    """The innermost project frame outside this module: where the write was made."""
    for frame in reversed(traceback.extract_stack()):
        path = Path(frame.filename).resolve()
        if path == _HERE or not path.is_relative_to(_ROOT) or ".venv" in path.parts:
            continue
        return f"{path.relative_to(_ROOT)}:{frame.lineno} in {frame.name}"
    return "<unknown>"


def _tracked(model):
    from auditlog.registry import auditlog

    from core.activity.audit import _SUMMARIZED

    guard = _GUARD.get()
    if guard is None or _SKIP.get() or _SUMMARIZED.get():
        return None
    return guard if auditlog.contains(model._meta.concrete_model) else None


def _watermark() -> int:
    from auditlog.models import LogEntry
    from django.db.models import Max

    return LogEntry.objects.aggregate(top=Max("pk"))["top"] or 0


def _attnames(model, names) -> list:
    out = []
    for name in names:
        with suppress(FieldDoesNotExist):  # Django raises its own error for the write
            out.append(model._meta.get_field(name).attname)
    return out


def _values(model, pks, extra=()) -> dict:
    from core.activity.audit import audited_fields

    attnames = list(dict.fromkeys([f.attname for f in audited_fields(model)] + list(extra)))
    rows = model._base_manager.filter(pk__in=list(pks)).values("pk", *attnames)
    return {row["pk"]: row for row in rows}


def _token_field(model):
    """The ``updated_at`` field of a model whose conflict token it is, else ``None``."""
    names = {f.name for f in model._meta.concrete_fields}
    return (
        model._meta.get_field("updated_at")
        if {"updated_at"} <= names and "version" not in names
        else None
    )


def _record(guard, model, kind, rows, watermark, before=None):
    from django.db import connection

    if not rows:
        return
    guard.writes.append(
        _Write(
            model=model,
            kind=kind,
            rows=rows,
            before=before or {},
            watermark=watermark,
            savepoints=tuple(connection.savepoint_ids),
            generation=guard.generation,
            in_atomic=connection.in_atomic_block,
            site=_site(),
        )
    )


@contextmanager
def _tracking_update(guard, model, pks_of, written):
    """Record which audited fields the wrapped write changed, per row.

    ``written`` names the fields the write sets; a changed row of a tokened model needs
    ``updated_at`` among them.
    """
    from core.activity.audit import audited_fields

    model = model._meta.concrete_model
    before = _values(model, pks_of(), extra=_attnames(model, written))
    watermark = _watermark()
    token = _SKIP.set(True)
    try:
        yield
    finally:
        _SKIP.reset(token)
    after = _values(model, before, extra=_attnames(model, written))
    _check_bump(guard, model, written, before, after)
    names = {f.attname: f.name for f in audited_fields(model) if not getattr(f, "auto_now", False)}
    rows = {}
    for pk, old in before.items():
        new = after.get(pk)
        changed = {names[a] for a in names if new is not None and old[a] != new[a]}
        if changed:
            rows[pk] = changed
    _record(guard, model, "update", rows, watermark, before)


def _check_bump(guard, model, written, before, after):
    stamp = _token_field(model)
    if stamp is None or stamp.name in written:
        return
    cols = _attnames(model, written)
    moved = [
        pk
        for pk, old in before.items()
        if pk in after and any(old[c] != after[pk][c] for c in cols)
    ]
    if moved:
        shown = ", ".join(str(pk) for pk in moved[:5])
        guard.unbumped.append(
            f"update of {model.__name__} at {_site()}: pk {shown} changed {sorted(written)} "
            "but did not bump updated_at (its conflict token): set updated_at=timezone.now() "
            "in the same write"
        )


def _install(monkeypatch):
    from django.db.backends.base.base import BaseDatabaseWrapper
    from django.db.models import Max, QuerySet
    from django.db.models.sql.subqueries import UpdateQuery

    real_update = QuerySet.update
    real_bulk_create = QuerySet.bulk_create
    real_bulk_update = QuerySet.bulk_update
    real_update_batch = UpdateQuery.update_batch
    real_savepoint_rollback = BaseDatabaseWrapper.savepoint_rollback
    real_rollback = BaseDatabaseWrapper.rollback
    real_commit = BaseDatabaseWrapper.commit

    def update(self, **kwargs):
        guard = _tracked(self.model)
        if guard is None:
            return real_update(self, **kwargs)
        with _tracking_update(
            guard, self.model, lambda: self.values_list("pk", flat=True), set(kwargs)
        ):
            return real_update(self, **kwargs)

    def bulk_update(self, objs, fields, *args, **kwargs):
        guard = _tracked(self.model)
        if guard is None:
            return real_bulk_update(self, objs, fields, *args, **kwargs)
        objs = list(objs)
        with _tracking_update(guard, self.model, lambda: [o.pk for o in objs], set(fields)):
            return real_bulk_update(self, objs, fields, *args, **kwargs)

    def update_batch(self, pk_list, values, using):
        guard = _tracked(self.model)
        if guard is None:
            return real_update_batch(self, pk_list, values, using)
        written = {f.name for f, _model, _value in self.values}
        with _tracking_update(guard, self.model, lambda: pk_list, written):
            return real_update_batch(self, pk_list, values, using)

    def bulk_create(self, objs, *args, **kwargs):
        from core.activity.audit import _MARKERS

        guard = _tracked(self.model)
        # A seed (the rows a tournament starts with) writes its own CREATE entries inside
        # ``core.activity.audit.seed_context``; its own tests check them. Many tests clear the log.
        if guard is None or (_MARKERS.get() or {}).get("seed"):
            return real_bulk_create(self, objs, *args, **kwargs)
        model = self.model._meta.concrete_model
        objs = list(objs)
        # New rows are the ones above the old top pk: that also finds rows written with
        # ignore_conflicts, which come back without pks.
        top = model._base_manager.aggregate(top=Max("pk"))["top"] or 0
        watermark = _watermark()
        token = _SKIP.set(True)
        try:
            result = real_bulk_create(self, objs, *args, **kwargs)
        finally:
            _SKIP.reset(token)
        new = model._base_manager.filter(pk__gt=top).values_list("pk", flat=True)
        _record(guard, model, "create", {pk: set() for pk in new}, watermark)
        if kwargs.get("update_conflicts"):
            # Upserted rows: which fields moved is unknown, so any newer entry will do.
            old = {o.pk: set() for o in objs if o.pk is not None and o.pk <= top}
            _record(guard, model, "update", old, watermark)
        return result

    def savepoint_rollback(self, sid):
        if (guard := _GUARD.get()) is not None:
            guard.forget_rolled_back(savepoint=sid)
        return real_savepoint_rollback(self, sid)

    def rollback(self):
        if (guard := _GUARD.get()) is not None:
            guard.forget_rolled_back()
            guard.generation += 1
        return real_rollback(self)

    def commit(self):
        if (guard := _GUARD.get()) is not None:
            guard.generation += 1
        return real_commit(self)

    monkeypatch.setattr(QuerySet, "update", update)
    monkeypatch.setattr(QuerySet, "bulk_update", bulk_update)
    monkeypatch.setattr(QuerySet, "bulk_create", bulk_create)
    monkeypatch.setattr(UpdateQuery, "update_batch", update_batch)
    monkeypatch.setattr(BaseDatabaseWrapper, "savepoint_rollback", savepoint_rollback)
    monkeypatch.setattr(BaseDatabaseWrapper, "rollback", rollback)
    monkeypatch.setattr(BaseDatabaseWrapper, "commit", commit)


def unlogged(guard: _Guard) -> list[str]:
    """One line per write whose rows lack the entries described in the module docstring."""
    from auditlog.models import LogEntry
    from django.contrib.contenttypes.models import ContentType

    from core.activity.audit import audited_fields, field_name

    # Each row's values before its first recorded write: only what still differs from them
    # counts, so a row parked on a temporary value and put back needs no entry.
    origin = {}
    for write in guard.writes:
        for pk, values in write.before.items():
            origin.setdefault((write.model, pk), values)
    problems = []
    for write in guard.writes:
        if write.kind == "update" and write.before:
            names = {f.name: f.attname for f in audited_fields(write.model)}
            now = _values(write.model, write.rows)
            for pk, fields in write.rows.items():
                if pk in now:
                    first = origin[(write.model, pk)]
                    fields -= {f for f in fields if now[pk][names[f]] == first[names[f]]}
            write.rows = {pk: fields for pk, fields in write.rows.items() if fields}
            if not write.rows:
                continue
        entries = LogEntry.objects.filter(
            content_type=ContentType.objects.get_for_model(write.model),
            object_pk__in=[str(pk) for pk in write.rows],
            pk__gt=write.watermark,
        ).values_list("object_pk", "action", "changes")
        created, named = set(), {}
        for object_pk, action, changes in entries:
            if action == LogEntry.Action.CREATE:
                created.add(object_pk)
            if action in (LogEntry.Action.CREATE, LogEntry.Action.UPDATE):
                # Hand-written entries may name a foreign key by its attname (``x_id``).
                named.setdefault(object_pk, set()).update(
                    field_name(write.model, key)
                    for key in (changes if isinstance(changes, dict) else ())
                )
        missing = {}
        for pk, fields in write.rows.items():
            key = str(pk)
            if write.kind == "create":
                if key not in created:
                    missing[pk] = "no CREATE entry"
            elif key not in named:
                missing[pk] = "no entry"
            elif fields - named[key]:
                missing[pk] = f"entry lacks {sorted(fields - named[key])}"
        if missing:
            shown = ", ".join(f"pk {pk}: {why}" for pk, why in list(missing.items())[:5])
            more = f" (+{len(missing) - 5} more)" if len(missing) > 5 else ""
            problems.append(
                f"{write.kind} of {write.model.__name__} at {write.site}: {shown}{more}"
            )
    return problems


def _failure(guard: _Guard) -> str | None:
    """Why the guard's writes fail the test, if they do."""
    if guard.unbumped:
        return (
            "Bulk writes to a tokened model without bumping updated_at (see tests/audit_guard.py):"
            "\n  " + "\n  ".join(guard.unbumped)
        )
    if guard.writes and (problems := unlogged(guard)):
        return (
            "Bulk writes to audited models without change-log entries (log them with "
            "core.activity.audit.log_created / log_updated, or opt out with a reason, see tests/audit_guard.py):\n  "
            + "\n  ".join(problems)
        )
    return None


def check_before_rollback():
    """Check the writes of the innermost savepoint, which the caller is about to roll back."""
    from django.db import connection

    guard = _GUARD.get()
    if guard is None:
        return
    # Only these: an outer write may still be logged later in the test.
    sid = connection.savepoint_ids[-1] if connection.savepoint_ids else None
    scope = _Guard(
        writes=[
            w
            for w in guard.writes
            if w.generation == guard.generation and (sid is None or sid in w.savepoints)
        ],
        unbumped=guard.unbumped,
    )
    guard.unbumped = []  # reported once
    if message := _failure(scope):
        raise AssertionError(message)  # not pytest.fail: a facet puts its name on it


def forget_unbumped():
    """Drop the unbumped writes of a facet that failed before its check."""
    if (guard := _GUARD.get()) is not None:
        guard.unbumped = []


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "audit_unlogged(reason): this test's bulk writes to audited models need no "
        "change-log entries (see tests/audit_guard.py)",
    )


@pytest.fixture(autouse=True)
def _audit_guard(request, monkeypatch):
    marker = request.node.get_closest_marker("audit_unlogged")
    if marker is not None:
        reason = marker.args[0] if marker.args else marker.kwargs.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            pytest.fail("@pytest.mark.audit_unlogged needs a reason", pytrace=False)
        yield
        return
    _install(monkeypatch)
    guard = _Guard()
    token = _GUARD.set(guard)
    request.node._audit_guard = guard
    try:
        yield
    finally:
        _GUARD.reset(token)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item):
    result = yield  # a failing test raises here and is reported as it is
    guard = getattr(item, "_audit_guard", None)
    if guard is not None and (message := _failure(guard)):
        pytest.fail(message, pytrace=False)
    return result
