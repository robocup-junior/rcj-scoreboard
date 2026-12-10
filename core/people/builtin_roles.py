"""A tournament's built-in roles, created in bulk when it is."""

from auditlog.models import LogEntry
from django.db import IntegrityError, transaction
from django.db.models import Q

from core.activity.audit import audit_context, created_changes, log_bulk
from core.people.models import Role
from core.people.service import REFEREE_ROLE, permission_role, referee_role
from core.roles import ROLES, Sport


def ensure_builtin_roles(tournament) -> dict[str, Role]:
    """The tournament's built-in roles, created where missing: the role carrying each permission
    set (keyed by its key, :func:`permission_role`) and the soccer referee role (keyed
    :data:`REFEREE_ROLE`, :func:`referee_role`).

    The missing ones are written in one ``bulk_create`` with one change-log entry each, like a
    ``save()`` would leave; a name clash (or a concurrent writer) falls back to the one-by-one
    path, which reports it."""
    have = {
        (role.permission or REFEREE_ROLE): role
        for role in Role.objects.filter(tournament=tournament).filter(
            Q(permission__in=ROLES) | Q(is_referee=True, league=None)
        )
    }
    missing = [
        Role(
            tournament=tournament,
            name=preset.display_label,
            sport=preset.sport,
            permission=key,
        )
        for key, preset in ROLES.items()
        if key not in have
    ]
    if REFEREE_ROLE not in have:
        missing.append(
            Role(tournament=tournament, name=REFEREE_ROLE, sport=Sport.SOCCER, is_referee=True)
        )
    if missing:
        try:
            # "seed" only tells tests/audit_guard.py a test may clear these entries. The source
            # and actor stay what the one-by-one saves gave (``web``, the creator), unlike
            # ``seed_context``.
            with transaction.atomic(), audit_context(additional_data={"seed": "builtin_roles"}):
                created = Role.objects.bulk_create(missing)
                log_bulk(
                    created,
                    action=LogEntry.Action.CREATE,
                    changes_for=created_changes,
                )
            have.update((role.permission or REFEREE_ROLE, role) for role in created)
        except IntegrityError:
            roles = {key: permission_role(tournament, key) for key in ROLES}
            roles[REFEREE_ROLE] = referee_role(tournament)
            return roles
    return {key: have[key] for key in (*ROLES, REFEREE_ROLE)}
