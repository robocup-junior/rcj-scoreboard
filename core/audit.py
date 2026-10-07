"""Audit-trail helpers: context layering, and entries for writes that skip auditlog's signals.

``bulk_create``, ``bulk_update`` and ``QuerySet.update()`` send no model signals, so a
write through them on a registered model logs explicitly via ``log_created`` or
``log_row_changes``. ``core/tests/test_audit_coverage.py`` fails on any such call that
neither does this nor is allowlisted with a reason.
"""

from contextlib import contextmanager, nullcontext

from auditlog.context import auditlog_disabled, auditlog_value, set_extra_data
from auditlog.diff import model_instance_diff
from auditlog.models import LogEntry
from auditlog.registry import auditlog
from django.conf import settings
from django.db.models.signals import pre_save


@contextmanager
def audit_context(**extra):
    """auditlog ``set_extra_data`` layered on the active context, which is restored on exit.

    auditlog's own context managers replace the request's context (dropping its remote
    address) and never restore it, stranding the middleware's ``pre_save`` receiver.
    A context left behind by an exited block is not inherited. A nested
    ``additional_data`` merges into the outer one; ``None`` leaves it as is. The
    context's value replaces any ``additional_data=`` passed to ``log_create``, so explicit
    markers go through here.
    """
    outer = auditlog_value.get(None)
    inherited = dict(outer) if _is_live(outer) else {}
    if extra.get("additional_data") is None:
        extra.pop("additional_data", None)
    elif inherited.get("additional_data"):
        extra["additional_data"] = {**inherited["additional_data"], **extra["additional_data"]}
    reset = auditlog_value.set(outer)
    try:
        with set_extra_data({**inherited, **extra}):
            yield
    finally:
        auditlog_value.reset(reset)


def _is_live(context):
    """Whether ``context``'s block is still open.

    auditlog never resets its ContextVar, so a finished request's actor and address stay
    readable afterwards. Its block disconnects its ``pre_save`` receiver on exit, which
    tells a live context from a leftover one.
    """
    duid = (context or {}).get("signal_duid")
    return duid is not None and any(key[0] == duid for key, *_ in pre_save.receivers)


def actor_context(actor, **additional_data):
    """``audit_context`` attributing writes to ``actor`` and tagging them with ``additional_data``.

    Either part is skipped when empty (``actor=None`` keeps the request's actor); a no-op
    context when both are.
    """
    extra = {}
    if actor is not None:
        extra["actor"] = actor
    if additional_data:
        extra["additional_data"] = additional_data
    return audit_context(**extra) if extra else nullcontext()


def _log(instance, action, old, new):
    if auditlog_disabled.get() or not auditlog.contains(type(instance)):
        return
    changes = model_instance_diff(
        old, new, use_json_for_changes=settings.AUDITLOG_STORE_JSON_CHANGES
    )
    if changes:
        LogEntry.objects.log_create(instance, action=action, changes=changes)


def log_created(objs):
    """A CREATE entry per row a ``bulk_create`` inserted, as the ``post_save`` signal would."""
    for obj in objs:
        if obj.pk is None:
            # ignore_conflicts leaves pks unset; re-read the rows and pass those instead.
            raise ValueError(f"Cannot audit an unsaved {type(obj).__name__}: its pk is unset.")
        _log(obj, LogEntry.Action.CREATE, None, obj)


@contextmanager
def log_row_changes(queryset):
    """An UPDATE entry per row of ``queryset`` that the block changed.

    Wraps a ``QuerySet.update()`` or ``bulk_update`` on those rows. Rows are re-read by pk,
    so an update that moves them out of ``queryset``'s filter is still logged.
    """
    before = {obj.pk: obj for obj in queryset}
    yield
    if before:
        manager = queryset.model._default_manager
        for obj in manager.filter(pk__in=before).order_by("pk"):
            _log(obj, LogEntry.Action.UPDATE, before[obj.pk], obj)


def audited_update(queryset, **values):
    """``queryset.update(**values)``, plus an UPDATE entry per changed row."""
    with log_row_changes(queryset):
        return queryset.update(**values)
