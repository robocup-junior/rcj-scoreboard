"""Writing qualifications (#683): a tournament's built-ins, a person's values, level edits.

Reading a value is ``core.people.role_rules.value_of``.
"""

from auditlog.models import LogEntry
from django.db import transaction

from core.activity.audit import created_changes, log_bulk, seed_context
from core.people.qualifications import (
    BUILTINS,
    PersonQualification,
    Qualification,
)


def ensure_builtin_qualifications(tournament) -> None:
    """Create the tournament's missing built-in qualifications (Age, English): one
    ``bulk_create`` with a change-log entry per row, marked as a seed (``source: system``) like
    the other rows a tournament starts with (``core.team_events.categories.ensure``)."""
    have = set(
        tournament.qualifications.exclude(person_field="").values_list("person_field", flat=True)
    )
    missing = [
        Qualification(tournament=tournament, **builtin)
        for builtin in BUILTINS
        if builtin["person_field"] not in have
    ]
    if not missing:
        return
    with transaction.atomic(), seed_context("builtin_qualifications"):
        created = Qualification.objects.bulk_create(missing)
        log_bulk(created, action=LogEntry.Action.CREATE, changes_for=created_changes)


def save_values(person, values: dict, *, keep_blank: bool = False) -> None:
    """Store ``person``'s values of custom qualifications: ``{Qualification: text}``, where
    ``""`` means not given (the row is deleted, or kept when ``keep_blank``; an unticked yes/no
    is always a no, so it is deleted either way). One save or delete per changed row, so each
    reaches the change log.

    The same diff-and-write loop as ``RequirementFormSet.save`` in
    ``core.forms.role_requirements``, but there ``""`` is a stored minimum (a required yes/no)
    and ``None`` means none."""
    current = {row.qualification_id: row for row in person.qualification_values.all()}
    for qualification, value in values.items():
        row = current.get(qualification.pk)
        if not value:
            keep = keep_blank and qualification.kind != Qualification.Kind.YES_NO
            if row is not None and not keep:
                row.delete()
        elif row is None:
            PersonQualification.objects.create(
                person=person, qualification=qualification, value=value
            )
        elif row.value != value:
            row.value = value
            row.save(update_fields=["value"])
    person.__dict__.pop("_qualification_values", None)
    if hasattr(person, "_prefetched_objects_cache"):
        person._prefetched_objects_cache.pop("qualification_values", None)


def held_or_asked(qualification: Qualification, levels) -> tuple[int, int]:
    """How many people hold, and how many roles ask for, one of ``levels`` of ``qualification``."""
    return (
        qualification.person_values.filter(value__in=levels).count(),
        qualification.requirements.filter(minimum__in=levels).count(),
    )


def apply_level_changes(qualification: Qualification, renames: dict, removed) -> int:
    """After ``qualification``'s levels were edited: the values and role minimums of a level in
    ``renames`` (``{old name: new name}``) take its new name, and those of a ``removed`` level,
    or of any level it no longer has, are deleted. One save or delete per row, so each reaches
    the change log. Returns how many were cleared. A reorder keeps them."""
    if qualification.kind != Qualification.Kind.LEVELS:
        return 0
    levels = set(qualification.levels)
    cleared = 0
    for rows, field in (
        (qualification.person_values.all(), "value"),
        (qualification.requirements.all(), "minimum"),
    ):
        for row in rows:
            old = getattr(row, field)
            new = renames.get(old, old)
            if old in removed or new not in levels:
                row.delete()
                cleared += 1
            elif new != old:
                setattr(row, field, new)
                row.save(update_fields=[field])
    return cleared
