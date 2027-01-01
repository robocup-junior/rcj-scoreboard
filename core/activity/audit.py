"""Tie every auditlog entry to its tournament via ``additional_data["tournament_id"]``.

Each audited model declares the FK path to its tournament with ``audit_scope``. The
installed ``get_additional_data`` hook stamps signal-written entries; ``log_change``
stamps hand-written ones. A ``pre_save`` guard on ``LogEntry`` refuses anything else.
``audit_context`` adds markers (and an actor) to every entry written inside it, either way.

The one exception is ``SITE_MODELS``: a short, fixed list of records that sit above any
tournament (accounts, region-admin grants, organizer requests, short links, the site settings,
backup runs, the regions of the ``regional`` app with their people, institutions and votes) or
that its organizers must not see (unconfirmed applications). Their entries carry
``"scope": "site"`` instead of a tournament, never appear on a tournament's Activity page, and are
read with ``site_entries()``. Any other entry without a tournament is still refused.

Update entries also carry ``additional_data["unchanged"]``: the record's other audited
fields as they stood, so the Activity page can show the whole row before and after.

Many-to-many entries list the members a write really added or removed and carry
``additional_data["links_exact"]``. auditlog's own receiver logs a ``clear()`` as removing
every row of the target model, and a ``remove()`` of a non-member as a removal; an entry
without the flag is such an entry (or predates this), and its removal is not a true delta.

Tournament entries are also tagged for the Activity filters (``core.activity.tags``): the
object's ``involves`` ids are read when the entry is written (cached at ``pre_delete`` for a
delete), and ``_tag_entry`` adds ``category``, ``event``, ``source`` and ``tag_v``.
"""

import copy
from collections.abc import Callable, Iterable
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps

from auditlog.context import auditlog_value, set_extra_data
from auditlog.diff import model_instance_diff
from auditlog.models import LogEntry, _get_manager_from_settings
from auditlog.receivers import check_disable
from auditlog.registry import auditlog
from auditlog.signals import post_log, pre_log
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import FieldDoesNotExist, ImproperlyConfigured, ValidationError
from django.db.models import SET_NULL, Model
from django.db.models.signals import m2m_changed, post_delete, pre_delete, pre_save
from django.dispatch import receiver

from core.activity.tags import (
    RESULT_EVENTS,
    TAG_VERSION,
    check_context_markers,
    check_markers,
    classify,
    involves_of,
    link_involves,
    merge_involves,
    prefetched_tags,
    replaced_involves,
    source_of,
    write_context_of,
)

_SCOPES: dict[type[Model], str] = {}

#: The only models whose entries may be written without a tournament, by label. Adding one
#: is a decision, not a convenience: its entries never show on any tournament's Activity.
SITE_MODELS = frozenset(
    {
        "core.User",
        "core.RegionAdmin",
        "core.VolunteerProfile",
        "core.OrganizerRequest",
        "core.ShortLink",
        "core.PastTournament",
        "core.SiteSettings",
        "core.BackupRun",
        "core.UnconfirmedApplication",
        # The regions (dbscoach, 29 December 2026: everything is in the log except secret
        # ballots). ``regional.Ballot`` and ``regional.KeyCopy`` are not here and never logged.
        "regional.Profile",
        "regional.Region",
        "regional.Member",
        "regional.Seat",
        "regional.Institution",
        "regional.InstitutionAdmin",
        "regional.StandInTeam",
        "regional.Invitation",
        "regional.BylawsVersion",
        "regional.Election",
        "regional.Option",
        "regional.Endorsement",
        "regional.Voter",
        "regional.RollEntry",
        "regional.OpenVote",
    }
)
#: ``additional_data["scope"]`` of a site entry.
SITE_SCOPE = "site"
_SITE: set[type[Model]] = set()
#: What a site model adds to each of its entries (``audit_register_site(extra_data=...)``).
_SITE_EXTRA: dict[type[Model], Callable[[Model], dict]] = {}
#: Tournament-scoped models that may also hold rows without a tournament (``unscoped_rows``): the
#: site's own rows that tournaments copy (mail templates, check-in points, document types, rule
#: sets and others) and the contact page's questions to the site admins. Those rows write no
#: entry; every row with a tournament is audited as usual.
_UNSCOPED_ROWS: set[type[Model]] = set()
#: Those of them whose row without a tournament may be given one later (``may_join_tournament``).
_MAY_JOIN: set[type[Model]] = set()
#: ``additional_data`` flag of a many-to-many entry that lists exactly the members changed.
LINKS_EXACT = "links_exact"
#: Keys the audit layer writes; markers and ``extra`` may not set them. ``source`` and
#: ``event`` may be set, to one of ``core.activity.tags.SOURCES`` / ``EVENTS``.
_RESERVED = ("tournament_id", "scope", LINKS_EXACT, "involves", "category", "tag_v")

#: Set inside :func:`summarized`: the reason the bulk writes of the block log one summary entry in
#: place of one entry per row. Read by ``tests/audit_guard.py`` only.
_SUMMARIZED: ContextVar[str | None] = ContextVar("audit_summarized", default=None)

# Markers from the enclosing ``audit_context`` blocks, merged into every entry's
# ``additional_data`` under the stamped ``tournament_id``. Kept apart from auditlog's own
# context: its ``pre_save`` receiver would overwrite the whole ``additional_data``.
_MARKERS: ContextVar[dict | None] = ContextVar("audit_markers", default=None)


class AuditScopeError(Exception):
    """An audit entry or object could not be tied to a single tournament."""


def scoped_models() -> dict[type[Model], str]:
    return dict(_SCOPES)


def site_models() -> set[type[Model]]:
    return set(_SITE)


def site_entries():
    """Entries of ``SITE_MODELS``, newest first: what a site-wide activity page would list."""
    return LogEntry.objects.filter(additional_data__scope=SITE_SCOPE).order_by("-timestamp", "-pk")


def scope_data(obj) -> dict:
    """``{"tournament_id": ...}`` for a tournament-scoped object, ``{"scope": "site"}`` for a
    site one, with what its ``extra_data`` adds. Raises ``AuditScopeError`` for anything else."""
    if type(obj) in _SITE:
        extra = _SITE_EXTRA.get(type(obj))
        return {**(extra(obj) if extra else {}), "scope": SITE_SCOPE}
    return {"tournament_id": tournament_id_for(obj)}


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
    # auditlog does not tell this hook the entry's action; ``_note_action`` (its ``pre_log``
    # signal) does, just before. ``None``: a many-to-many entry, or a caller of its own.
    action = self.__dict__.pop("_audit_action", None)
    return {
        **write_context_of(self),
        **(_MARKERS.get() or {}),
        "tournament_id": tournament_id if tournament_id is not None else tournament_id_for(self),
        # Signal-written: ``self`` holds the saved values. Trimmed to what the entry did not
        # change by ``_trim_record`` below, which drops it from creates and deletes: not read at all.
        **_unchanged(self, action is None or action == LogEntry.Action.UPDATE),
        **_involves_data(self, LogEntry.Action.UPDATE if action is None else action),
    }


def _unchanged(obj, kept: bool) -> dict:
    """``{"unchanged": record}`` for an entry that keeps it (an update); ``_trim_record`` would
    delete it from any other entry, so reading the row is skipped."""
    return {"unchanged": record_state(obj)} if kept else {}


def _involves_data(obj, action: int) -> dict:
    """``{"involves": ...}`` for a tournament entry on ``obj``; ``{}`` for an untagged model."""
    if action == LogEntry.Action.DELETE and hasattr(obj, "_audit_involves"):
        involves = obj._audit_involves  # read at pre_delete, before a cascade
    else:
        involves = involves_of(obj, action)
    return {} if involves is None else {"involves": involves}


@receiver(pre_log, dispatch_uid="audit_note_action")
def _note_action(sender, instance, action, **kwargs):
    if sender in _UNSCOPED_ROWS and _scope_is_missing(instance):
        return False  # auditlog: a receiver returning False cancels the entry
    if sender in _SCOPES:
        instance._audit_action = action


@receiver(post_log, dispatch_uid="audit_forget_action")
def _forget_action(sender, instance, **kwargs):
    # ``_get_additional_data`` pops the note when it runs; an entry that never got that far
    # (disabled, or no additional data) must not leave it on the instance.
    instance.__dict__.pop("_audit_action", None)


def _get_site_additional_data(self) -> dict:
    return {
        **scope_data(self),
        **(_MARKERS.get() or {}),
        "scope": SITE_SCOPE,
        "unchanged": record_state(self),  # as in ``_get_additional_data``
    }


def audited_fields(model: type[Model]) -> list:
    """The concrete fields auditlog diffs for ``model``: its include/exclude lists applied.

    Empty for a model auditlog does not watch (a token logged by hand keeps its secrets).
    """
    if not auditlog.contains(model):
        return []
    options = auditlog.get_model_fields(model)
    include, exclude = options["include_fields"], options["exclude_fields"]
    return [
        field
        for field in model._meta.concrete_fields
        if (not include or field.name in include) and field.name not in exclude
    ]


#: What the audit log shows in place of a masked value (``redact_for_audit``).
REDACTED = "[redacted]"


def redact_for_audit(value: str) -> str:
    """auditlog ``mask_callable``: the default one keeps the second half of the text.

    Blank values (``""``, or ``"None"`` for the missing side of a create/delete) stay
    visible so the trail tells adding or clearing a value apart from editing it.
    """
    return value if value in ("", "None") else REDACTED


def redact_to_email(entry) -> dict:
    """``entry.changes`` of a mail's log entry with the address (``to_email``) masked."""
    changes = dict(entry.changes or {})
    if "to_email" in changes:
        changes["to_email"] = [redact_for_audit(value) for value in changes["to_email"]]
    return changes


#: Longer values (e.g. a big JSON blob) stay out of ``unchanged``; the page reads them as
#: unknown on both sides, also when it rebuilds an older entry, rather than repeating the
#: same text in every row.
RECORD_VALUE_LIMIT = 2000


def record_state(obj: Model, *, limit: int | None = RECORD_VALUE_LIMIT) -> dict[str, str]:
    """Every audited field of ``obj`` as auditlog writes it, masks applied, ``"None"`` kept.

    Deferred fields are left out (reading them would cost a query each, and the page shows a
    missing field as unknown, never as a guess), and so are values over ``limit``. So are
    ``auto_now`` timestamps: an update entry is written before the save stamps the new time.
    """
    deferred = obj.get_deferred_fields()
    names = [
        field.name
        for field in audited_fields(type(obj))
        if not field.primary_key
        and field.attname not in deferred
        and not getattr(field, "auto_now", False)
    ]
    if not names:
        return {}
    # A diff from nothing renders and masks each value exactly as a create entry does; it
    # only leaves out values that are None.
    values = model_instance_diff(None, obj, fields_to_check=names) or {}
    state = {name: values[name][1] if name in values else "None" for name in names}
    return {k: v for k, v in state.items() if limit is None or len(v) <= limit}


def _scope_is_missing(instance) -> bool:
    try:
        tournament_id_for(instance)
    except AuditScopeError:
        return True
    return False


def _cache_tournament_id(sender, instance, **kwargs):
    if sender in _UNSCOPED_ROWS and _scope_is_missing(instance):
        return
    instance._audit_tournament_id = tournament_id_for(instance)
    instance._audit_involves = involves_of(instance, LogEntry.Action.DELETE)


def _refuse_tournament_move(sender, instance, raw=False, **kwargs):
    """A row keeps its tournament for life, so its audit trail never splits. A row that had none
    may be given one only where its model allows it: nothing was logged about it before."""
    path = _SCOPES[sender]
    if raw or instance.pk is None or path == "self":
        return
    attname = sender._meta.get_field(path.split("__")[0]).attname
    stored = sender._base_manager.filter(pk=instance.pk).values_list(attname, path).first()
    if stored is None or stored[0] == getattr(instance, attname):
        return
    if stored[1] is None and sender in _MAY_JOIN:
        return
    if stored[1] != tournament_id_for(instance):
        raise AuditScopeError(f"{sender.__name__} {instance.pk} cannot move tournaments")


def audit_scope(model: type[Model], *, tournament: str) -> None:
    """Record ``model``'s path to its tournament (``"self"`` or e.g. ``"league__tournament"``)."""
    if model in _SCOPES or model in _SITE or hasattr(model, "get_additional_data"):
        raise ImproperlyConfigured(f"{model.__name__} is already audit-scoped")
    _SCOPES[model] = tournament
    model.get_additional_data = _get_additional_data
    # Per-sender, not global: a global receiver would disable fast deletes everywhere.
    pre_delete.connect(_cache_tournament_id, sender=model, dispatch_uid=f"audit_scope_{model}")
    pre_save.connect(_refuse_tournament_move, sender=model, dispatch_uid=f"audit_move_{model}")


def audit_register(
    model: type[Model],
    *,
    tournament: str,
    unscoped_rows: bool = False,
    may_join_tournament: bool = False,
    mask_label_on_delete: bool = False,
    **auditlog_kwargs,
) -> None:
    """``may_join_tournament``: a row without a tournament (``unscoped_rows``) may be moved into
    one. A site row that tournaments copy must not be: a copy that forgets to make a new row would
    take the site's own away.

    ``mask_label_on_delete``: when a row is deleted, its entries (the delete's too) keep
    ``REDACTED`` in place of its ``str()``, for a label that is personal data while the row is
    shown to those who may read it. Whatever the site switch ``archive_deletes_data`` says: with
    it off, archiving deletes no such row, and an explicit delete must not leave the label
    behind."""
    audit_scope(model, tournament=tournament)
    if unscoped_rows:
        _UNSCOPED_ROWS.add(model)
    if may_join_tournament:
        _MAY_JOIN.add(model)
    auditlog.register(model, **auditlog_kwargs)
    _log_exact_links(model)
    if mask_label_on_delete:
        # Connected after auditlog's own receiver, so the delete's entry exists already.
        post_delete.connect(_mask_label, sender=model, dispatch_uid=f"audit_mask_label_{model}")


def _mask_label(sender, instance, **kwargs) -> None:
    LogEntry.objects.filter(
        content_type=ContentType.objects.get_for_model(sender), object_id=instance.pk
    ).update(object_repr=REDACTED)


def audit_register_site(
    model: type[Model],
    *,
    extra_data: Callable[[Model], dict] | None = None,
    **auditlog_kwargs,
) -> None:
    """Audit ``model`` with no tournament. Only for ``SITE_MODELS``.

    ``extra_data``: what every entry of a row carries besides its scope, read from the row when
    the entry is written (the region a row of the ``regional`` app belongs to), so a page can
    list the entries of one such owner. It may not set a key the audit layer writes itself."""
    if model._meta.label not in SITE_MODELS:
        raise ImproperlyConfigured(
            f"{model._meta.label} is not a site model; scope it to its tournament instead"
        )
    if model in _SCOPES or model in _SITE or hasattr(model, "get_additional_data"):
        raise ImproperlyConfigured(f"{model.__name__} is already audit-scoped")
    _SITE.add(model)
    if extra_data is not None:
        _SITE_EXTRA[model] = extra_data
    model.get_additional_data = _get_site_additional_data
    auditlog.register(model, **auditlog_kwargs)
    _log_exact_links(model)


def _log_exact_links(model: type[Model]) -> None:
    """Swap auditlog's receiver for each audited many-to-many field of ``model`` for one
    that logs the members a write really changes.

    auditlog logs ``clear()`` as removing every row of the target model (it reads them after
    the clear) and ``remove()`` as removing whatever was passed. The swap keeps auditlog's
    dispatch uid, so ``auditlog.unregister`` still disconnects it.
    """
    for name in auditlog._registry[model]["m2m_fields"]:
        field = model._meta.get_field(name)
        through = field.remote_field.through
        uid = auditlog._m2m_dispatch_uid(m2m_changed, through)
        m2m_changed.disconnect(sender=through, dispatch_uid=uid)
        m2m_changed.connect(_link_receiver(field), sender=through, dispatch_uid=uid, weak=False)


def _link_receiver(field):
    """``m2m_changed`` receiver for ``field``: before a remove or clear, read which of the
    rows are members; after it, log those (and an add's new rows, which Django already
    narrows to the missing ones). Nothing is logged when nothing changed.

    A masked field (``mask_fields``) logs one ``REDACTED`` in place of the rows: the entry says
    the membership changed, never to what. auditlog only iterates and stringifies the rows."""
    masked = field.name in auditlog.get_model_fields(field.model)["mask_fields"]

    def members(instance, reverse: bool) -> set:
        through = field.remote_field.through
        source, target = field.m2m_field_name(), field.m2m_reverse_field_name()
        mine, theirs = (target, source) if reverse else (source, target)
        column = through._meta.get_field(theirs).attname
        rows = through._base_manager.filter(**{through._meta.get_field(mine).attname: instance.pk})
        return set(rows.values_list(column, flat=True))

    @check_disable
    def receiver(sender, instance, action, reverse, model, pk_set, **kwargs):
        pending = instance.__dict__.setdefault("_audit_link_removals", {})
        if action in ("pre_remove", "pre_clear"):
            current = members(instance, reverse)
            pending[sender] = current if action == "pre_clear" else current & set(pk_set)
            return
        if action == "post_add":
            pks, operation = set(pk_set or ()), "add"
        elif action in ("post_remove", "post_clear"):
            pks, operation = pending.pop(sender, set()), "delete"
        else:
            return
        if not pks:
            return
        get_data = getattr(instance, "get_additional_data", None)
        instance._audit_action = LogEntry.Action.UPDATE  # a link entry is an update
        data = get_data() if callable(get_data) else {}
        if "involves" in data:  # a removed member is involved too, though no longer linked
            data["involves"] = link_involves(instance, field.name, pks, data["involves"])
        LogEntry.objects.log_m2m_changes(
            [REDACTED] if masked else _get_manager_from_settings(model).filter(pk__in=pks),
            instance,
            operation,
            field.name,
            additional_data={**data, LINKS_EXACT: True},
        )

    return receiver


# Audited foreign keys that a delete of their target clears, by target model.
_SET_NULL: dict[type[Model], list] = {}


def connect_set_null_logging() -> None:
    """Log the ``SET_NULL`` clears of audited foreign keys (``CoreConfig.ready``: the
    targets must be loaded)."""
    for model in auditlog.get_models():
        for field in audited_fields(model):
            if field.many_to_one and field.remote_field.on_delete is SET_NULL:
                _SET_NULL.setdefault(field.related_model, []).append(field)
    for target in _SET_NULL:
        pre_delete.connect(_find_set_null, sender=target, dispatch_uid="audit_set_null")
        post_delete.connect(_log_set_null, sender=target, dispatch_uid="audit_set_null")


def _find_set_null(sender, instance, **kwargs):
    """Before the delete: the rows its ``SET_NULL`` will clear, with their old values."""
    found = []
    for field in _SET_NULL[sender]:
        hops = _SCOPES.get(field.model, "self").split("__")[:-1]
        rows = field.model._base_manager.filter(**{field.name: instance})
        if hops:
            rows = rows.select_related("__".join(hops))  # tournament_id_for without queries
        unscoped = field.model in _UNSCOPED_ROWS
        found += [(field, row) for row in rows if not (unscoped and _scope_is_missing(row))]
    instance._audit_set_null = found


def _log_set_null(sender, instance, **kwargs):
    """After it: log each cleared row that is still there (``update()`` skipped auditlog).

    A row the same delete cascades to may still be there, and is logged as cleared too.
    """
    found = getattr(instance, "_audit_set_null", [])
    alive = set()
    for model in {type(row) for _, row in found}:
        pks = [row.pk for _, row in found if type(row) is model]
        alive |= {
            (model, pk)
            for pk in model._base_manager.filter(pk__in=pks).values_list("pk", flat=True)
        }
    for field, row in found:
        if (type(row), row.pk) in alive:
            log_change(
                row,
                action=LogEntry.Action.UPDATE,
                changes=updated_changes(row, **{field.name: None}),
            )


_dead_duid = None


def _is_live(context) -> bool:
    """Whether auditlog ``context``'s block is still open.

    auditlog never resets its ContextVar, so a finished request's actor and address stay
    readable afterwards. Its block disconnects its ``pre_save`` receiver on exit, which
    tells a live context from a leftover one.
    """
    global _dead_duid
    duid = (context or {}).get("signal_duid")
    if duid is None or duid == _dead_duid:
        return False
    if any(key[0] == duid for key, *_ in reversed(pre_save.receivers)):
        return True
    _dead_duid = duid  # a block that has exited never reopens; the scan would repeat on every entry
    return False


@contextmanager
def audit_context(*, additional_data: dict | None = None, **context):
    """Attribute and mark every entry written inside the block, signal-written or not.

    ``context`` (``actor``, ``remote_addr``...) layers on the active auditlog context and
    that context is restored on exit: auditlog's own ``set_actor``/``set_extra_data``
    replace the request's context (dropping its address) and never restore it. A context
    left behind by an exited block is not inherited. ``additional_data`` merges into the
    enclosing block's markers; an explicit ``log_change(extra=...)`` wins over both, and
    ``tournament_id`` always comes from the object.
    """
    if reserved := set(_RESERVED) & set(additional_data or {}):
        raise AuditScopeError(f"{sorted(reserved)} is derived from the object, not passed in")
    check_markers(additional_data or {})
    check_context_markers(additional_data or {})
    if "additional_data" in context:
        raise TypeError("pass additional_data as a keyword, not inside the auditlog context")
    outer = auditlog_value.get(None)
    inherited = {k: v for k, v in outer.items() if k != "signal_duid"} if _is_live(outer) else {}
    context_reset = auditlog_value.set(outer)
    markers_reset = _MARKERS.set({**(_MARKERS.get() or {}), **(additional_data or {})})
    try:
        with set_extra_data({**inherited, **context}):
            yield
    finally:
        _MARKERS.reset(markers_reset)
        auditlog_value.reset(context_reset)


@contextmanager
def summarized(reason: str):
    """The bulk writes in this block (``bulk_create``, ``bulk_update``, ``update``) skip the per-row
    entries on purpose: the caller writes one summary entry for the whole change (``log_change``).
    ``reason`` says why one entry is the right record; the test guard of signal-free writes
    (``tests/audit_guard.py``) leaves the block alone."""
    if not reason.strip():
        raise TypeError("summarized() needs a reason")
    token = _SUMMARIZED.set(reason)
    try:
        yield
    finally:
        _SUMMARIZED.reset(token)


def import_context(kind: str, *, source: str = "import"):
    """Mark every entry written inside the block as written by an import of ``kind``
    (``"team_csv"``, ``"catigoal"``...): the Activity filters read ``source``."""
    return audit_context(additional_data={"source": source, "import": kind})


def seed_context(kind: str):
    """Mark every entry written inside the block as written by the system seeding ``kind`` (the
    rows a tournament starts with, e.g. ``"event_categories"``): ``source`` is ``system``."""
    return audit_context(additional_data={"source": "system", "seed": kind})


def log_change(obj, *, action: int, actor=None, changes: dict, extra: dict | None = None):
    """Hand-written ``LogEntry`` for writes that skip the auditlog signals."""
    extra = extra or {}
    if reserved := set(_RESERVED) & set(extra):
        raise AuditScopeError(f"{sorted(reserved)} is derived from the object, not passed in")
    check_markers(extra)
    check_context_markers(extra)
    scope = scope_data(obj)
    return LogEntry.objects.log_create(
        obj,
        action=action,
        actor=actor,
        # auditlog fills ``actor_email`` only for the request-bound actor, not an explicit
        # one; without it Activity reads "System" once the account is deleted.
        actor_email=getattr(actor, "email", None),
        changes=changes,
        additional_data={
            **write_context_of(obj),
            **(_MARKERS.get() or {}),
            **extra,
            **scope,
            # ``obj`` may still hold the pre-``update()`` values of the changed fields, which
            # ``_trim_record`` drops; the rest of the row is the same either way.
            **_unchanged(obj, action == LogEntry.Action.UPDATE),
            **({} if "scope" in scope else _involves_data(obj, action)),
        },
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
    objs = list(objs)
    if missing := next((obj for obj in objs if obj.pk is None), None):
        raise ValueError(f"{type(missing).__name__} has no primary key to log against")
    # The entries are built one by one (every ``pre_save`` receiver runs on each) and written by
    # one INSERT, not one round trip per row.
    batch: list[LogEntry] = []
    token = _BATCH.set(batch)
    try:
        # The tags' related lists (a match's referees) in one query for the batch, not one per row.
        with prefetched_tags(objs, action):
            entries = [
                log_change(obj, action=action, actor=actor, changes=changes_for(obj), extra=extra)
                for obj in objs
            ]
    finally:
        _BATCH.reset(token)
    if batch:
        LogEntry.objects.bulk_create(batch)
    return entries


#: The entries ``log_bulk`` is collecting; ``None`` outside it.
_BATCH: ContextVar[list[LogEntry] | None] = ContextVar("audit_batch", default=None)


def _collecting(create):
    """``LogEntry.objects.create`` for the entries of a ``log_bulk`` batch: build the entry and send
    the ``pre_save`` that ``save()`` would, but leave the INSERT to the batch."""

    @wraps(create)
    def wrapper(self, **kwargs):
        batch = _BATCH.get()
        if batch is None:
            return create(self, **kwargs)
        entry = self.model(**kwargs)
        pre_save.send(
            sender=self.model, instance=entry, raw=False, using=self.db, update_fields=None
        )
        batch.append(entry)
        return entry

    return wrapper


LogEntry.objects.__class__.create = _collecting(LogEntry.objects.__class__.create)


def not_yet_logged(queryset) -> list[Model]:
    """Rows of ``queryset`` with no CREATE entry yet.

    After ``bulk_create(ignore_conflicts=True)`` a re-read also returns rows a concurrent
    request inserted through ``save()``; those already have their CREATE entry.
    """
    rows = list(queryset)
    logged = set(
        LogEntry.objects.filter(
            content_type=ContentType.objects.get_for_model(queryset.model),
            action=LogEntry.Action.CREATE,
            object_pk__in=[str(row.pk) for row in rows],
        ).values_list("object_pk", flat=True)
    )
    return [row for row in rows if str(row.pk) not in logged]


@receiver(pre_save, sender=LogEntry, dispatch_uid="audit_require_tournament")
def _require_tournament(sender, instance, **kwargs):
    if instance.pk:
        return
    # A live auditlog context's own ``pre_save`` receiver runs after this one (it connects
    # later) and would replace ``additional_data`` wholesale, dropping ``tournament_id``.
    context = auditlog_value.get(None)
    if _is_live(context) and "additional_data" in context:
        raise AuditScopeError(
            "Set audit markers with core.activity.audit.audit_context, not auditlog's"
        )
    data = instance.additional_data if isinstance(instance.additional_data, dict) else {}
    if instance.content_type_id and instance.content_type.model_class() in _SITE:
        # A site entry names no tournament, and only a site model's entry may do that.
        if data.get("scope") != SITE_SCOPE or "tournament_id" in data:
            raise AuditScopeError(f"Audit entry for {instance.object_repr!r} is not site-scoped")
        return
    if not isinstance(data.get("tournament_id"), int) or "scope" in data:
        raise AuditScopeError(f"Audit entry for {instance.object_repr!r} has no tournament_id")
    if not _VERIFIED.get():
        _require_own_tournament(instance, data["tournament_id"])


#: Set while ``log_create`` / ``log_m2m_changes`` write an entry for an object they hold: the
#: tournament id is then checked (or derived) against that object, without a query.
_VERIFIED: ContextVar[bool] = ContextVar("audit_verified", default=False)


def _expected_tournament_id(obj) -> int:
    cached = getattr(obj, "_audit_tournament_id", None)  # set by pre_delete
    return cached if cached is not None else tournament_id_for(obj)


def _require_own_tournament(entry, claimed: int) -> None:
    """An entry made without its object at hand (``LogEntry.objects.create``): the id must be
    the logged object's own tournament. An object that is gone cannot be checked."""
    model = entry.content_type.model_class()
    path = _SCOPES.get(model)
    if path is None:
        return
    try:
        pk = model._meta.pk.to_python(entry.object_pk)
    except ValidationError, TypeError, ValueError:
        return
    if path == "self":
        own = pk
    else:
        row = model._base_manager.filter(pk=pk).values_list(path).first()
        own = row[0] if row else None
    if own is not None and own != claimed:
        raise AuditScopeError(
            f"Audit entry for {entry.object_repr!r} names tournament {claimed}, "
            f"not the object's own {own}"
        )


def _verified(create, *, instance_arg: int):
    """Wrap a ``LogEntryManager`` method that logs ``args[instance_arg]``: refuse a
    ``tournament_id`` that is not that object's own, and mark the entry as checked."""

    @wraps(create)
    def wrapper(self, *args, **kwargs):
        instance = args[instance_arg] if len(args) > instance_arg else kwargs.get("instance")
        data = kwargs.get("additional_data")
        claimed = data.get("tournament_id") if isinstance(data, dict) else None
        if (
            type(instance) in _SCOPES
            and claimed is not None
            and claimed != _expected_tournament_id(instance)
        ):
            raise AuditScopeError(
                f"Audit entry for {instance!r} names tournament {claimed}, not its own"
            )
        # An explicit ``content_type`` / ``object_pk`` can point away from ``instance``.
        own = not ({"content_type", "object_pk"} & kwargs.keys())
        # auditlog calls ``get_additional_data()`` even when it is handed the data
        # (``kwargs.setdefault``); shadow it, so the row is not read (and queried) twice.
        shadow = isinstance(data, dict) and callable(getattr(instance, "get_additional_data", None))
        if shadow:
            instance.__dict__["get_additional_data"] = lambda: data
        reset = _VERIFIED.set(own)
        try:
            return create(self, *args, **kwargs)
        finally:
            _VERIFIED.reset(reset)
            if shadow:
                del instance.__dict__["get_additional_data"]

    return wrapper


LogEntry.objects.__class__.log_create = _verified(
    LogEntry.objects.__class__.log_create, instance_arg=0
)
LogEntry.objects.__class__.log_m2m_changes = _verified(
    LogEntry.objects.__class__.log_m2m_changes, instance_arg=1
)


@receiver(pre_save, sender=LogEntry, dispatch_uid="audit_trim_record")
def _trim_record(sender, instance, **kwargs):
    """Keep ``unchanged`` on updates only, minus the fields the entry itself records.

    Creates and deletes already hold every field in their changes.
    """
    data = instance.additional_data
    if instance.pk or not isinstance(data, dict) or "unchanged" not in data:
        return
    if instance.action != LogEntry.Action.UPDATE:
        del data["unchanged"]
        return
    changes = instance.changes if isinstance(instance.changes, dict) else {}
    model = instance.content_type.model_class()
    # Hand-written changes may name a foreign key by its attname (``reported_by_id``).
    changed = {field_name(model, key) for key in changes}
    data["unchanged"] = {k: v for k, v in data["unchanged"].items() if k not in changed}


def field_name(model: type[Model] | None, key: str) -> str:
    """The model field ``key`` names (``reported_by_id`` -> ``reported_by``), else ``key``."""
    try:
        return model._meta.get_field(key).name
    except AttributeError, FieldDoesNotExist:
        return key


@receiver(pre_save, sender=LogEntry, dispatch_uid="audit_tag_entry")
def _tag_entry(sender, instance, **kwargs):
    """Add ``category``, ``event``, ``source`` and ``tag_v`` to an entry carrying
    ``involves`` (``core.activity.tags``). Site entries and entries written around the audit
    layer stay untagged, for the backfill to find; their markers are still checked."""
    data = instance.additional_data
    if instance.pk or not isinstance(data, dict):
        return
    check_markers(data)
    check_context_markers(data)
    if "involves" not in data or "tournament_id" not in data:
        return
    context = auditlog_value.get(None)
    tag_data(instance, data, web=_is_live(context) and bool(context.get("remote_addr")))


def tag_data(instance, data: dict, *, web: bool) -> None:
    """Stamp ``category``, ``event``, ``source`` and ``tag_v`` on ``data`` (the entry's
    ``additional_data``, which already carries ``involves``) from the entry's own fields.

    Shared by ``_tag_entry`` at write time and by the ``backfill_activity_tags`` command, so
    an old entry is classified by exactly the rules a new one is. ``web``: the write came
    from a request with an address.
    """
    model = instance.content_type.model_class()
    changes = instance.changes if isinstance(instance.changes, dict) else {}
    category, event = classify(
        model._meta.label if model else "",
        instance.action,
        {field_name(model, key): value for key, value in changes.items()},
        record=data.get("unchanged"),
        event=data.get("event"),
        context=data.get("context"),
    )
    data.update(category=category, source=source_of(data, web=web), tag_v=TAG_VERSION)
    if event is not None:
        data["event"] = event
    _add_context_involvement(instance, data, model, changes, event)


def _add_context_involvement(instance, data: dict, model, changes: dict, event) -> None:
    """Fold the entry's context into ``involves``: the match it happened during, the old
    target of a changed key (a module taken off a robot) and, on a result line, who submitted
    it (the account, or the referee-app link by id: never its secret)."""
    extra: dict = {}
    if match := data.pop("context_match", None):
        extra.update(match_id=match["id"], match_code=match["code"])
    label = model._meta.label if model else ""
    extra.update(replaced_involves(label, {field_name(model, k): v for k, v in changes.items()}))
    if event in RESULT_EVENTS:
        via = data.get("via_token")
        if via:
            extra["link_ids"] = [via["id"]]
        elif instance.actor_id:
            extra["user_ids"] = [instance.actor_id]
    if extra:
        data["involves"] = merge_involves(data["involves"], extra)
