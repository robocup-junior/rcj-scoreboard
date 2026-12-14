"""Writing qualifications (#683): a tournament's built-ins, a person's values, level edits.

Reading a value is ``core.people.role_rules.value_of``.
"""

from auditlog.models import LogEntry
from django.db import transaction

from core.activity.audit import audit_context, created_changes, log_bulk
from core.people.qualifications import (
    BUILTINS,
    PersonQualification,
    Qualification,
    RoleRequirement,
)


def ensure_builtin_qualifications(tournament) -> None:
    """Create the tournament's missing built-in qualifications (Age, English): one
    ``bulk_create`` with a change-log entry per row, like ``ensure_builtin_roles``."""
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
    # "seed" lets tests/audit_guard.py accept the bulk write; log_bulk writes the entries.
    with transaction.atomic(), audit_context(additional_data={"seed": "builtin_qualifications"}):
        created = Qualification.objects.bulk_create(missing)
        log_bulk(created, action=LogEntry.Action.CREATE, changes_for=created_changes)


def save_values(person, values: dict, *, keep_blank: bool = False) -> None:
    """Store ``person``'s values of custom qualifications: ``{Qualification: text}``, where
    ``""`` means not given (the row is deleted, or kept when ``keep_blank``). One save or delete
    per changed row, so each reaches the change log."""
    current = {row.qualification_id: row for row in person.qualification_values.all()}
    for qualification, value in values.items():
        row = current.get(qualification.pk)
        if not value:
            if row is not None and not keep_blank:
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


def drop_lost_levels(qualification: Qualification, old_levels: list[str]) -> int:
    """After ``qualification``'s levels were edited: delete the values and role minimums that
    named a level it no longer has. Returns how many were cleared. A reorder keeps them."""
    lost = set(old_levels) - set(qualification.levels)
    if not lost:
        return 0
    values, _ = PersonQualification.objects.filter(
        qualification=qualification, value__in=lost
    ).delete()
    minimums, _ = RoleRequirement.objects.filter(
        qualification=qualification, minimum__in=lost
    ).delete()
    return values + minimums
