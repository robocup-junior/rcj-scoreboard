"""The app's own roles on the volunteer pages: what holding and assigning one means.

Besides the host's custom roles (``VolunteerRole``, labels only), a volunteer can be
given the app's built-in roles (``core.roles.BUILTIN_VOLUNTEER_ROLES``). Those are not
copied into the volunteer tables; each lives where the app already keeps it:

* a staff role is a ``StaffGrant`` for the volunteer's login account, linked (or
  created) from their email the first time one is given;
* Referee is an active ``soccer.Referee`` linked to the volunteer: the referee roster is
  filled from volunteers only.

So Users & roles and the volunteer pages edit the same rows, and nothing needs syncing.
The pages address a role by a token: a custom role's pk as a string, or a built-in key.

Callers wrap writes in ``transaction.atomic``: a ``ValidationError`` (no email to link an
account to, a deactivated account) can surface after rows were written.
"""

import logging
import smtplib
from dataclasses import dataclass

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef
from django.urls import reverse

from core.models import StaffGrant, Volunteer, VolunteerAssignment
from core.roles import BUILTIN_VOLUNTEER_ROLES, REFEREE_ROLE, REVIEWER_ROLE, ROLES

logger = logging.getLogger(__name__)

BUILTIN_GROUP = "builtin"


# -- the roles a volunteer page offers ------------------------------------------


@dataclass(frozen=True)
class RoleOption:
    """One role a volunteer page can show or assign, built-in or custom."""

    token: str  # a built-in key, or a custom role's pk as a string
    label: str  # "Rescue judge", "RMZ Judge"
    name: str  # the short column header: the label, or the custom role's bare name
    league: object = None
    builtin: object = None  # core.roles.BuiltinVolunteerRole

    @property
    def league_type(self) -> str:
        """The league family the role belongs to ("" for general roles)."""
        if self.builtin is not None:
            return self.builtin.sport.value
        return self.league.league_type if self.league is not None else ""

    @property
    def group_key(self):
        """Built-in roles share a group; custom ones group by league (None: general)."""
        if self.builtin is not None:
            return BUILTIN_GROUP
        return self.league.pk if self.league is not None else None


def custom_option(role) -> RoleOption:
    return RoleOption(str(role.pk), role.label, role.name, league=role.league)


def role_options(tournament) -> list[RoleOption]:
    """The built-in roles, then the tournament's custom roles in their order."""
    return [
        *(RoleOption(r.key, r.label, r.label, builtin=r) for r in BUILTIN_VOLUNTEER_ROLES.values()),
        *(custom_option(r) for r in tournament.volunteer_roles.select_related("league")),
    ]


# -- who holds which built-in role ------------------------------------------------


def held_builtins(tournament, volunteers) -> dict[int, set[str]]:
    """``{volunteer pk: built-in keys they hold}`` for ``volunteers`` of ``tournament``."""
    from soccer.models import Referee

    volunteers = list(volunteers)
    held = {volunteer.pk: set() for volunteer in volunteers}
    by_user = {v.user_id: v.pk for v in volunteers if v.user_id is not None}
    for user_id, role in StaffGrant.objects.filter(
        tournament=tournament, user_id__in=list(by_user)
    ).values_list("user_id", "role"):
        held[by_user[user_id]].add(role)
    for volunteer_id in Referee.objects.filter(
        volunteer_id__in=list(held), active=True
    ).values_list("volunteer_id", flat=True):
        held[volunteer_id].add(REFEREE_ROLE)
    return held


def assigned_tokens(tournament, volunteers) -> dict[int, set[str]]:
    """Every role each volunteer holds, as tokens: custom assignments plus built-ins."""
    volunteers = list(volunteers)
    tokens = held_builtins(tournament, volunteers)
    for volunteer_id, role_id in VolunteerAssignment.objects.filter(
        volunteer__in=volunteers
    ).values_list("volunteer_id", "role_id"):
        tokens[volunteer_id].add(str(role_id))
    return tokens


def _holds_builtin(tournament, key):
    """An ``Exists`` on ``Volunteer`` rows: holds the built-in ``key``."""
    from soccer.models import Referee

    if key == REFEREE_ROLE:
        return Exists(Referee.objects.filter(volunteer=OuterRef("pk"), active=True))
    return Exists(StaffGrant.objects.filter(tournament=tournament, user=OuterRef("user"), role=key))


def holding(queryset, tournament, token):
    """``queryset`` narrowed to volunteers holding the role ``token``."""
    if token in BUILTIN_VOLUNTEER_ROLES:
        return queryset.filter(_holds_builtin(tournament, token))
    return queryset.filter(assignments__role_id=int(token))


def without_roles(queryset, tournament):
    """``queryset`` narrowed to volunteers holding no role at all, built-in or custom."""
    queryset = queryset.filter(assignments__isnull=True)
    for key in BUILTIN_VOLUNTEER_ROLES:
        queryset = queryset.exclude(_holds_builtin(tournament, key))
    return queryset


def builtin_counts(tournament) -> dict[str, int]:
    """How many of the tournament's volunteers hold each built-in role."""
    held = held_builtins(tournament, tournament.volunteers.only("pk", "user_id"))
    return {key: sum(key in keys for keys in held.values()) for key in BUILTIN_VOLUNTEER_ROLES}


# -- staff grants -----------------------------------------------------------------


def notify_grant(request, person, tournament, label: str) -> None:
    """Tell a newly added person what they got and where to sign in.

    Login links only work in the browser that requested them, so this mail points at
    the sign-in page instead of carrying a link. A mail failure never undoes the grant.
    """
    sign_in = request.build_absolute_uri(reverse("accounts:login"))
    dashboard = request.build_absolute_uri(
        reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
    )
    try:
        send_mail(
            subject=f"You are now {label} at {tournament.name}",
            message=(
                f"{request.user.email} made you {label} at {tournament.name}.\n\n"
                f"Sign in with this email address at {sign_in}\n"
                f"then open {dashboard}\n"
            ),
            from_email=None,
            recipient_list=[person.email],
            fail_silently=False,
        )
    except (ValueError, smtplib.SMTPException, OSError) as exc:
        logger.warning("send_mail failed for role notification: %s", exc)


def add_grant(tournament, person, role_key: str, granted_by):
    """Give ``person`` a staff role; the reviewer role also mirrors per-league rows."""
    from rescue.documents import sync_reviewer_rows

    grant, created = StaffGrant.objects.get_or_create(
        user=person,
        tournament=tournament,
        role=role_key,
        defaults={"granted_by": granted_by},
    )
    if role_key == REVIEWER_ROLE:
        sync_reviewer_rows(tournament)
    return grant, created


def remove_grant(tournament, grant: StaffGrant) -> None:
    from rescue.documents import sync_reviewer_rows

    with transaction.atomic():
        grant.delete()
        if grant.role == REVIEWER_ROLE:
            sync_reviewer_rows(tournament, revoked=grant)


def link_account(volunteer):
    """The volunteer's login account, linked (or created) from their email when first needed."""
    if volunteer.user_id is not None:
        return volunteer.user
    email = (volunteer.email or "").strip().lower()
    if not email:
        raise ValidationError(
            f"{volunteer.full_name} needs an email address first: staff roles are given "
            "to a login account, which is keyed on it."
        )
    users = get_user_model().objects
    user = users.filter(email__iexact=email).first()
    if user is None:
        try:
            with transaction.atomic():
                user = users.create_user(email=email)
        except IntegrityError:
            # A concurrent request created the same new account.
            user = users.get(email__iexact=email)
    if (
        Volunteer.objects.filter(tournament_id=volunteer.tournament_id, user=user)
        .exclude(pk=volunteer.pk)
        .exists()
    ):
        raise ValidationError(
            f"{email}'s login account is already linked to another volunteer here."
        )
    volunteer.user = user
    volunteer.save(update_fields=["user"])
    sync_referee(volunteer)
    return user


def _grant_staff(volunteer, key: str, granted_by) -> bool:
    """Give the volunteer's account the staff role ``key``; True if it is new."""
    person = link_account(volunteer)
    if StaffGrant.objects.filter(
        tournament_id=volunteer.tournament_id, user=person, role=key
    ).exists():
        return False
    if not person.is_active:
        raise ValidationError(
            f"{person.email} is deactivated, so they cannot be given staff roles."
        )
    add_grant(volunteer.tournament, person, key, granted_by)
    return True


# -- referees -----------------------------------------------------------------


def _enlist_referee(volunteer) -> None:
    """Put the volunteer on the referee roster, or back on it."""
    from soccer.models import Referee

    referee = Referee.objects.filter(volunteer=volunteer).first()
    if referee is None and volunteer.user_id is not None:
        # A referee kept for their match history after their volunteer was removed.
        referee = Referee.objects.filter(
            tournament_id=volunteer.tournament_id, user_id=volunteer.user_id, volunteer=None
        ).first()
    if referee is None:
        referee = Referee(tournament_id=volunteer.tournament_id)
    referee.volunteer = volunteer
    referee.active = True
    _copy_profile(volunteer, referee)
    _free_account(referee)
    referee.save()


def release_referee(volunteer) -> None:
    """Take the volunteer off the roster: deleted, or kept inactive if they have matches."""
    from soccer.models import Referee

    referee = Referee.objects.filter(volunteer=volunteer).first()
    if referee is None:
        return
    if referee.match_assignments.exists():
        referee.active = False
        referee.save(update_fields=["active"])
    else:
        referee.delete()


def _copy_profile(volunteer, referee) -> None:
    referee.first_name = volunteer.first_name
    referee.last_name = volunteer.last_name
    referee.user_id = volunteer.user_id


def _free_account(referee) -> None:
    """Before ``referee`` takes its volunteer's account: a kept referee may still hold it.

    That one (no volunteer, kept for its match history) lets go, so the login now shows
    the active referee's matches. Any other holder is a real conflict.
    """
    from soccer.models import Referee

    if referee.user_id is None:
        return
    holders = Referee.objects.filter(
        tournament_id=referee.tournament_id, user_id=referee.user_id
    ).exclude(pk=referee.pk or 0)
    if holders.exclude(volunteer=None).exists():
        raise ValidationError("That login account already belongs to another referee here.")
    holders.update(user=None)


def sync_referee(volunteer) -> None:
    """Keep the referee's name and account in step with their volunteer record."""
    from soccer.models import Referee

    referee = Referee.objects.filter(volunteer=volunteer).first()
    if referee is None:
        return
    before = (referee.first_name, referee.last_name, referee.user_id)
    _copy_profile(volunteer, referee)
    if (referee.first_name, referee.last_name, referee.user_id) != before:
        _free_account(referee)
        referee.save(update_fields=["first_name", "last_name", "user"])


def referee_for_name(tournament, first_name: str, last_name: str):
    """The referee an import (CatiGoal) names, enlisted as a new volunteer if unknown."""
    from soccer.models import Referee

    found = Referee.objects.filter(
        tournament=tournament, first_name=first_name, last_name=last_name
    ).first()
    if found is not None:
        return found
    volunteer = Volunteer.objects.create(
        tournament=tournament, first_name=first_name, last_name=last_name, league_type="soccer"
    )
    _enlist_referee(volunteer)
    return Referee.objects.get(volunteer=volunteer)


# -- assigning ------------------------------------------------------------------


def _give(volunteer, key: str, granted_by) -> bool:
    """Give one built-in role; True if it is a newly granted staff role."""
    if key == REFEREE_ROLE:
        _enlist_referee(volunteer)
        return False
    return _grant_staff(volunteer, key, granted_by)


def _take(volunteer, key: str) -> None:
    if key == REFEREE_ROLE:
        release_referee(volunteer)
    elif volunteer.user_id is not None:
        for grant in StaffGrant.objects.filter(
            tournament_id=volunteer.tournament_id, user_id=volunteer.user_id, role=key
        ):
            remove_grant(volunteer.tournament, grant)


def assign_roles(volunteer, tokens, *, granted_by, shown=None) -> list[str]:
    """Give ``volunteer`` exactly the roles ``tokens`` and return newly granted staff keys.

    Custom roles are replaced outright. Built-in roles change by what differs from
    ``shown``, the built-ins the page displayed (default: what they hold now), so a page
    rendered before an account was linked never takes roles it could not show.
    Unknown custom pks must have been dropped by the caller.
    """
    tokens = set(tokens)
    VolunteerAssignment.sync(volunteer, {int(t) for t in tokens if t.isdigit()})
    wanted = tokens & set(BUILTIN_VOLUNTEER_ROLES)
    if shown is None:
        shown = held_builtins(volunteer.tournament, [volunteer])[volunteer.pk]
    shown = set(shown) & set(BUILTIN_VOLUNTEER_ROLES)
    newly_granted = []
    for key in sorted(wanted - shown):
        if _give(volunteer, key, granted_by):
            newly_granted.append(key)
    for key in sorted(shown - wanted):
        _take(volunteer, key)
    return newly_granted


def release_volunteer(volunteer) -> None:
    """Before a volunteer is deleted: their referee record goes (or stays, inactive).

    Staff roles stay with their login account: access is only taken away explicitly.
    """
    release_referee(volunteer)


def merge_into_builtin(role, key: str, *, granted_by) -> list[tuple]:
    """Replace a custom role by the built-in ``key``: its holders get the built-in.

    For a custom role that means one of the app's own (an earlier "RL Judge" for Rescue
    judge). The custom role is deleted. Returns ``(volunteer, newly granted staff keys)``
    pairs for the caller to mail.
    """
    holders = list(Volunteer.objects.filter(assignments__role=role))
    granted = [
        (volunteer, [key] if _give(volunteer, key, granted_by) else []) for volunteer in holders
    ]
    role.delete()
    return granted


def is_staff_key(key: str) -> bool:
    return key in ROLES
