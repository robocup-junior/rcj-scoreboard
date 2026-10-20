"""Tie every auditlog entry to its tournament via ``additional_data["tournament_id"]``.

Each audited model declares the FK path to its tournament with ``audit_scope``. The
installed ``get_additional_data`` hook stamps signal-written entries; ``log_change``
stamps hand-written ones. A ``pre_save`` guard on ``LogEntry`` refuses anything else.
"""

import copy
from collections.abc import Callable, Iterable

from auditlog.diff import model_instance_diff
from auditlog.models import LogEntry
from auditlog.registry import auditlog
from django.core.exceptions import ImproperlyConfigured
from django.db.models import Model
from django.db.models.signals import pre_delete, pre_save
from django.dispatch import receiver

_SCOPES: dict[type[Model], str] = {}

# Models deliberately left out of the audit log (``app_label.model_name``): personal UI
# state, not tournament data. test_audit_scope checks each names a live, unaudited model.
AUDIT_EXEMPT: tuple[str, ...] = ("core.userpreference",)


class AuditScopeError(Exception):
    """An audit entry or object could not be tied to a single tournament."""


def scoped_models() -> dict[type[Model], str]:
    return dict(_SCOPES)


def tournament_id_for(obj) -> int:
    """Walk the model's scope path; the last hop reads ``<fk>_id`` without a query."""
    path = _SCOPES.get(type(obj))
    if path is None:
        raise AuditScopeError(f"{type(obj).__name__} has no audit scope")
    if path == "self":
        tournament_id = obj.pk
    else:
        *hops, last = path.split("__")
        target = obj
        for hop in hops:
            target = getattr(target, hop)
            if target is None:
                break
        tournament_id = getattr(target, f"{last}_id", None)
    if tournament_id is None:
        raise AuditScopeError(f"{type(obj).__name__} {obj.pk} has no tournament")
    return tournament_id


def _get_additional_data(self) -> dict:
    # pre_delete caches the id while the parent rows of a cascade still exist.
    tournament_id = getattr(self, "_audit_tournament_id", None)
    return {
        "tournament_id": tournament_id if tournament_id is not None else tournament_id_for(self)
    }


def _cache_tournament_id(sender, instance, **kwargs):
    instance._audit_tournament_id = tournament_id_for(instance)


def _refuse_tournament_move(sender, instance, raw=False, **kwargs):
    """A row keeps its tournament for life, so its audit trail never splits."""
    path = _SCOPES[sender]
    if raw or instance.pk is None or path == "self":
        return
    attname = sender._meta.get_field(path.split("__")[0]).attname
    stored = sender._base_manager.filter(pk=instance.pk).values_list(attname, path).first()
    if stored is None or stored[0] == getattr(instance, attname):
        return
    if stored[1] != tournament_id_for(instance):
        raise AuditScopeError(f"{sender.__name__} {instance.pk} cannot move tournaments")


def audit_scope(model: type[Model], *, tournament: str) -> None:
    """Record ``model``'s path to its tournament (``"self"`` or e.g. ``"league__tournament"``)."""
    if model in _SCOPES or hasattr(model, "get_additional_data"):
        raise ImproperlyConfigured(f"{model.__name__} is already audit-scoped")
    _SCOPES[model] = tournament
    model.get_additional_data = _get_additional_data
    # Per-sender, not global: a global receiver would disable fast deletes everywhere.
    pre_delete.connect(_cache_tournament_id, sender=model, dispatch_uid=f"audit_scope_{model}")
    pre_save.connect(_refuse_tournament_move, sender=model, dispatch_uid=f"audit_move_{model}")


def audit_register(model: type[Model], *, tournament: str, **auditlog_kwargs) -> None:
    audit_scope(model, tournament=tournament)
    auditlog.register(model, **auditlog_kwargs)


def log_change(obj, *, action: int, actor=None, changes: dict, extra: dict | None = None):
    """Hand-written ``LogEntry`` for writes that skip the auditlog signals."""
    extra = extra or {}
    if "tournament_id" in extra:
        raise AuditScopeError("tournament_id is derived from the object, not passed in")
    return LogEntry.objects.log_create(
        obj,
        action=action,
        actor=actor,
        # auditlog fills ``actor_email`` only for the request-bound actor, not an explicit
        # one; without it Activity reads "System" once the account is deleted.
        actor_email=getattr(actor, "email", None),
        changes=changes,
        additional_data={**extra, "tournament_id": tournament_id_for(obj)},
    )


def created_changes(obj) -> dict:
    """What auditlog would record for a fresh row: every field moving from ``"None"``."""
    return model_instance_diff(None, obj)


def updated_changes(obj, **new_values) -> dict:
    """auditlog's diff for ``obj`` as if ``new_values`` had been saved (``update()`` skips signals)."""
    new = copy.copy(obj)
    for name, value in new_values.items():
        setattr(new, name, value)
    return model_instance_diff(obj, new, fields_to_check=list(new_values)) or {}


def log_bulk(
    objs: Iterable[Model],
    *,
    action: int,
    actor=None,
    changes_for: Callable[[Model], dict],
    extra: dict | None = None,
) -> list[LogEntry]:
    """One ``log_change`` entry per row for ``update()``/``bulk_create()`` writes.

    Per-row entries keep per-object filters working. ``objs`` need primary keys; after a
    ``bulk_create(ignore_conflicts=True)`` the pks are unset, so re-fetch the rows first.
    """
    entries = []
    for obj in objs:
        if obj.pk is None:
            raise ValueError(f"{type(obj).__name__} has no primary key to log against")
        entries.append(
            log_change(obj, action=action, actor=actor, changes=changes_for(obj), extra=extra)
        )
    return entries


@receiver(pre_save, sender=LogEntry, dispatch_uid="audit_require_tournament")
def _require_tournament(sender, instance, **kwargs):
    if instance.pk:
        return
    data = instance.additional_data
    if not isinstance(data, dict) or not isinstance(data.get("tournament_id"), int):
        raise AuditScopeError(f"Audit entry for {instance.object_repr!r} has no tournament_id")
