"""Shared primitives for tournament-scoped seeded vocabularies.

Used by ``core.badges.kinds``, ``core.teams.contact_kinds``, ``core.fields.types``,
and ``core.team_events.categories`` so each vocabulary owns only its seed table and
domain rules instead of duplicating seeding, slug generation, name validation, and
label-map attachment.
"""

from __future__ import annotations

from auditlog.models import LogEntry
from django.db import transaction
from django.utils.text import slugify
from django.utils.translation import gettext as _

from core.activity.audit import created_changes, log_bulk, not_yet_logged, seed_context


def ensure_seeded(model, tournament, rows_fn, audit_tag: str) -> None:
    """Populate ``model`` rows for ``tournament`` when it has none; never touches existing rows."""
    if model.objects.filter(tournament=tournament).exists():
        return
    with transaction.atomic(), seed_context(audit_tag):
        model.objects.bulk_create(rows_fn(tournament.pk), ignore_conflicts=True)
        log_bulk(
            not_yet_logged(model.objects.filter(tournament=tournament)),
            action=LogEntry.Action.CREATE,
            actor=None,
            changes_for=created_changes,
        )


def unique_slug(
    name: str,
    taken: set[str],
    *,
    max_length: int,
    fallback: str = "item",
    sep: str = "_",
    reserved: set[str] | frozenset[str] = frozenset(),
) -> str:
    """Slugify ``name`` and disambiguate against ``taken``/``reserved`` without exceeding ``max_length``."""
    raw = slugify(name)
    if sep == "_":
        raw = raw.replace("-", "_")
    base = (raw or fallback)[:max_length]
    key, n = base, 2
    while key in taken or key in reserved:
        suffix = f"{sep}{n}"
        key = f"{base[: max_length - len(suffix)]}{suffix}"
        n += 1
    return key


def attach_map(objects, attr: str, mapping: dict) -> list:
    """Attach ``mapping`` to ``attr`` on every item in ``objects`` and return the list."""
    items = list(objects)
    for item in items:
        setattr(item, attr, mapping)
    return items


def clean_vocab_name(
    name: str | None,
    existing_qs,
    *,
    field: str = "name",
    max_length: int = 60,
    error_cls: type[Exception] = ValueError,
    blank_msg: str,
    too_long_msg: str | None = None,
    dup_msg: str,
    exclude_pk=None,
    reserved: tuple[tuple[str, str], ...] = (),
) -> str:
    """Strip, length-check, reserve-check, and case-insensitively deduplicate a vocabulary name."""
    cleaned = (name or "").strip()
    if not cleaned:
        raise error_cls(blank_msg)
    if len(cleaned) > max_length:
        raise error_cls(
            too_long_msg
            or _("The name is too long (%(max)s characters at most).") % {"max": max_length}
        )
    for forbidden, msg in reserved:
        if cleaned.casefold() == forbidden.casefold():
            raise error_cls(msg)
    clash = existing_qs.filter(**{f"{field}__iexact": cleaned})
    if exclude_pk is not None:
        clash = clash.exclude(pk=exclude_pk)
    if clash.exists():
        raise error_cls(dup_msg.format(name=cleaned))
    return cleaned
