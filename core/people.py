"""What a person may do: the permission sets of the roles assigned to them.

A ``Role`` may carry a ``permission`` (a key of :data:`core.roles.ROLES`). Every approved
``Person`` holding such a role gets that permission set in the role's sport; applicants and
declined people get nothing (:func:`held_permissions` is the one filter).
"""

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from core.models_people import Person, Role, RoleAssignment
from core.roles import REVIEWER_ROLE_KEYS, ROLES


def held_permissions(*q, **where):
    """Role assignments that give a permission: the role has one and the person is approved.

    ``q`` and ``where`` narrow further (``person__tournament=...``, ``person__user=...``)."""
    return RoleAssignment.objects.filter(
        *q, person__status=Person.Status.APPROVED, **where
    ).exclude(role__permission="")


def permission_keys(user, tournament) -> frozenset[str]:
    """The permission keys ``user`` holds in ``tournament`` through their roles."""
    return frozenset(
        held_permissions(person__user=user, person__tournament=tournament).values_list(
            "role__permission", flat=True
        )
    )


def person_for(user, tournament, *, by=None) -> Person:
    """``user``'s approved Person in ``tournament``: theirs, an unlinked one with their email
    (linked), else a new one. One that applied or was declined is approved by ``by``."""
    person = Person.objects.filter(tournament=tournament, user=user).first()
    email = user.email.strip().lower()
    if person is None and email:
        person = Person.objects.filter(
            tournament=tournament, email__iexact=email, user__isnull=True
        ).first()
        if person is not None:
            person.user = user
            person.save(update_fields=["user"])
    if person is None:
        taken = Person.objects.filter(tournament=tournament, email__iexact=email).exists()
        return Person.objects.create(
            tournament=tournament,
            user=user,
            email="" if taken or not email else email,
            first_name=user.first_name or email.split("@")[0],
            last_name=user.last_name,
            status=Person.Status.APPROVED,
            decided_by=by,
            decided_at=timezone.now(),
        )
    if person.status != Person.Status.APPROVED:
        person.status = Person.Status.APPROVED
        person.decided_by = by
        person.decided_at = timezone.now()
        person.save(update_fields=["status", "decided_by", "decided_at"])
    return person


def permission_role(tournament, key: str) -> Role:
    """The tournament's role carrying the permission set ``key``, created when there is none
    (a general role named after the set: ``display_label``, unique across sports)."""
    role = Role.objects.filter(tournament=tournament, permission=key).first()
    if role is not None:
        return role
    preset = ROLES[key]
    try:
        with transaction.atomic():
            return Role.objects.create(
                tournament=tournament,
                name=preset.display_label,
                sport=preset.sport,
                permission=key,
            )
    except IntegrityError:
        # A concurrent grant created it, or a role without that permission took the name.
        role = Role.objects.filter(tournament=tournament, permission=key).first()
        if role is None:
            raise ValidationError(
                f"A role named {preset.display_label!r} already exists here without its "
                "permissions."
            ) from None
        return role


def grant_permission(user, tournament, key: str, *, by=None) -> tuple[RoleAssignment, bool]:
    """Give ``user`` the permission set ``key`` in ``tournament``: their Person holds the
    role carrying it. Returns ``(assignment, created)``; a reviewer set also gets its
    per-league reviewer rows."""
    from documents.models import sync_reviewer_rows

    person = person_for(user, tournament, by=by)
    role = permission_role(tournament, key)
    assignment, created = RoleAssignment.objects.get_or_create(
        person=person, role=role, defaults={"granted_by": by}
    )
    if key in REVIEWER_ROLE_KEYS:
        sync_reviewer_rows(person, role)
    return assignment, created


def revoke_permission(assignment: RoleAssignment) -> None:
    """Take back one role assignment; a reviewer set also loses its reviewer rows unless
    another of the person's roles carries it."""
    from documents.models import sync_reviewer_rows

    with transaction.atomic():
        assignment.delete()
        if assignment.role.permission in REVIEWER_ROLE_KEYS:
            sync_reviewer_rows(assignment.person, assignment.role, revoked=True)
