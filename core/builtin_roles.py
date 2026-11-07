"""The app's own roles on the volunteer pages: what holding and assigning one means.

Besides the host's custom roles (``VolunteerRole``, labels only), a volunteer can be
given the staff roles of ``core.roles.ROLES``. Those are not copied into the volunteer
tables: giving one is a ``StaffGrant`` for the volunteer's login account, linked (or
created) from their email the first time one is given. So Users & roles and the
volunteer pages edit the same rows, and nothing needs syncing.

The pages address a role by a token: a custom role's pk as a string, or a staff role key.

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

from core import scopes
from core.models import StaffGrant, Volunteer, VolunteerAssignment
from core.roles import REVIEWER_ROLE_KEYS, ROLES

logger = logging.getLogger(__name__)

BUILTIN_GROUP_LABEL = "Built-in roles"
GENERAL_GROUP_LABEL = "General roles"
BUILTIN_BY_LABEL = {role.label.lower(): role for role in ROLES.values()}
LINKED_ELSEWHERE = "{email}'s sign-in account is already linked to another volunteer here."
DEACTIVATED = "{email} is deactivated, so they cannot be given staff roles."


# -- the roles a volunteer page offers ------------------------------------------


@dataclass(frozen=True)
class RoleOption:
    """One role a volunteer page can show or assign, built-in or custom."""

    token: str  # a staff role key, or a custom role's pk as a string
    label: str  # "Rescue judge", "RMZ Judge"
    name: str  # the short column header: the label, or the custom role's bare name
    league: object = None

    @property
    def builtin(self) -> bool:
        return self.token in ROLES

    @property
    def league_type(self) -> str:
        """The league family the role belongs to ("" for general roles)."""
        if self.builtin:
            return ROLES[self.token].sport.value
        return self.league.league_type if self.league is not None else ""

    @property
    def group_key(self):
        """Built-in roles share a group; custom ones group by league (None: general)."""
        if self.builtin:
            return BUILTIN_GROUP_LABEL
        return self.league.pk if self.league is not None else None


@dataclass(frozen=True)
class RoleGroup:
    label: str
    league: object  # the League, or None for the built-in and general groups
    options: list


def league_label(league) -> str:
    """``League.__str__`` appends the tournament, which is noise inside one tournament."""
    return f"{league.abbrev} · {league.name}"


def role_options(tournament) -> list[RoleOption]:
    """The built-in roles, then the tournament's custom roles in their order."""
    return [
        *(RoleOption(r.key, r.label, r.label) for r in ROLES.values()),
        *(
            RoleOption(str(r.pk), r.label, r.name, league=r.league)
            for r in tournament.volunteer_roles.select_related("league")
        ),
    ]


def group_options(options, leagues) -> list[RoleGroup]:
    """Options grouped: built-in roles, general roles, then each league that has roles.

    Leagues come in the order ``leagues`` gives them; one without roles has no group.
    """
    by_group: dict[object, list[RoleOption]] = {}
    for option in options:
        by_group.setdefault(option.group_key, []).append(option)
    groups = []
    if BUILTIN_GROUP_LABEL in by_group:
        groups.append(RoleGroup(BUILTIN_GROUP_LABEL, None, by_group[BUILTIN_GROUP_LABEL]))
    if None in by_group:
        groups.append(RoleGroup(GENERAL_GROUP_LABEL, None, by_group[None]))
    groups += [
        RoleGroup(league_label(league), league, by_group[league.pk])
        for league in leagues
        if league.pk in by_group
    ]
    return groups


# -- who holds which role -----------------------------------------------------------


def held_builtins(tournament, volunteers) -> dict[int, set[str]]:
    """``{volunteer pk: staff role keys they hold}`` for ``volunteers`` of ``tournament``."""
    volunteers = list(volunteers)
    held = {volunteer.pk: set() for volunteer in volunteers}
    by_user = {v.user_id: v.pk for v in volunteers if v.user_id is not None}
    for user_id, role in StaffGrant.objects.filter(
        tournament=tournament, user_id__in=list(by_user)
    ).values_list("user_id", "role"):
        held[by_user[user_id]].add(role)
    return held


def assigned_tokens(tournament, volunteers) -> dict[int, set[str]]:
    """Every role each volunteer holds, as tokens: custom assignments plus staff roles."""
    volunteers = list(volunteers)
    tokens = held_builtins(tournament, volunteers)
    for volunteer_id, role_id in VolunteerAssignment.objects.filter(
        volunteer__in=volunteers
    ).values_list("volunteer_id", "role_id"):
        tokens[volunteer_id].add(str(role_id))
    return tokens


def _holds_staff_role(tournament, key):
    """An ``Exists`` on ``Volunteer`` rows: holds the staff role ``key``."""
    return Exists(StaffGrant.objects.filter(tournament=tournament, user=OuterRef("user"), role=key))


def holding(queryset, tournament, token):
    """``queryset`` narrowed to volunteers holding the role ``token``."""
    if token in ROLES:
        return queryset.filter(_holds_staff_role(tournament, token))
    return queryset.filter(assignments__role_id=int(token))


def without_roles(queryset, tournament):
    """``queryset`` narrowed to volunteers holding no role at all, built-in or custom."""
    queryset = queryset.filter(assignments__isnull=True)
    for key in ROLES:
        queryset = queryset.exclude(_holds_staff_role(tournament, key))
    return queryset


# -- staff grants -----------------------------------------------------------------


def notify_grant(
    request, person, tournament, label: str | list[str], *, automatic: bool = False
) -> None:
    """Tell a newly added person what they got and where to sign in.

    Login links only work in the browser that requested them, so this mail points at
    the sign-in page instead of carrying a link. A mail failure never undoes the grant.
    ``label`` may be a list of roles: one mail per grant, not per role. ``automatic``
    leaves out who made them, for grants nobody clicked.
    """
    labels = [label] if isinstance(label, str) else list(label)
    if not labels:
        return
    many = len(labels) > 1
    label = ", ".join(labels[:-1]) + " and " + labels[-1] if many else labels[0]
    sign_in = request.build_absolute_uri(reverse("accounts:login"))
    dashboard = request.build_absolute_uri(
        reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
    )
    who = "You were made" if automatic else f"{request.user.email} made you"
    try:
        send_mail(
            subject=(
                f"Your roles at {tournament.name}"
                if many
                else f"You are now {label} at {tournament.name}"
            ),
            message=(
                f"{who} {label} at {tournament.name}.\n\n"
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
    if role_key in REVIEWER_ROLE_KEYS:
        sync_reviewer_rows(tournament)
    return grant, created


def remove_grant(tournament, grant: StaffGrant) -> None:
    from rescue.documents import sync_reviewer_rows

    with transaction.atomic():
        grant.delete()
        if grant.role in REVIEWER_ROLE_KEYS:
            sync_reviewer_rows(tournament, revoked=grant)


def account_for_email(email: str):
    """The login account for ``email`` (any case), created when there is none yet."""
    email = email.strip().lower()
    users = get_user_model().objects
    user = users.filter(email__iexact=email).first()
    if user is None:
        try:
            with transaction.atomic():
                user = users.create_user(email=email)
        except IntegrityError:
            # A concurrent request created the same new account.
            user = users.get(email__iexact=email)
    return user


def link_account(volunteer):
    """The volunteer's login account, linked (or created) from their email when first needed."""
    if volunteer.user_id is not None:
        return volunteer.user
    email = (volunteer.email or "").strip().lower()
    if not email:
        raise ValidationError(
            f"{volunteer.full_name} needs an email address first: staff roles are given "
            "to a sign-in account, which is keyed on it."
        )
    user = account_for_email(email)
    if (
        Volunteer.objects.filter(tournament_id=volunteer.tournament_id, user=user)
        .exclude(pk=volunteer.pk)
        .exists()
    ):
        raise ValidationError(LINKED_ELSEWHERE.format(email=email))
    volunteer.user = user
    volunteer.save(update_fields=["user"])
    return user


# -- who may assign which staff role -----------------------------------------------


def grantable_keys(user, tournament) -> frozenset[str]:
    """The staff role keys ``user`` may grant and revoke, exactly as on Users & roles."""
    return frozenset(role.key for role in scopes.grantable_roles(user, tournament))


def refused_message(keys) -> str:
    labels = ", ".join(ROLES[key].label for key in sorted(keys))
    return (
        f"You cannot give or take away {labels}: Volunteer Accounts shows the roles you can grant."
    )


# -- assigning ------------------------------------------------------------------


def _grant_staff(volunteer, key: str, granted_by) -> bool:
    """Give the volunteer's account the staff role ``key``; True if it is new."""
    person = link_account(volunteer)
    if StaffGrant.objects.filter(
        tournament_id=volunteer.tournament_id, user=person, role=key
    ).exists():
        return False
    if not person.is_active:
        raise ValidationError(DEACTIVATED.format(email=person.email))
    add_grant(volunteer.tournament, person, key, granted_by)
    return True


def grant_staff_defaults(volunteer, keys, *, granted_by) -> list[str]:
    """Give the volunteer's account each of ``keys``, skipping what cannot be given.

    For default roles (#413), which are a convenience: a missing email, an account
    linked to another volunteer or a deactivated one yields no grant, never an error.
    Returns the keys newly granted.
    """
    granted = []
    for key in keys:
        try:
            with transaction.atomic():
                if _grant_staff(volunteer, key, granted_by):
                    granted.append(key)
        except ValidationError:
            break
    return granted


def _revoke_staff(volunteer, key: str) -> None:
    if volunteer.user_id is None:
        return
    for grant in StaffGrant.objects.filter(
        tournament_id=volunteer.tournament_id, user_id=volunteer.user_id, role=key
    ):
        remove_grant(volunteer.tournament, grant)


def assign_roles(volunteer, tokens, *, granted_by, shown=None, grantable=None) -> list[str]:
    """Give ``volunteer`` exactly the roles ``tokens`` and return newly granted staff keys.

    Custom roles are replaced outright. Staff roles change by what differs from
    ``shown``, the ones the page displayed (default: what they hold now), so a page
    rendered before an account was linked never takes roles it could not show.
    Unknown custom pks must have been dropped by the caller.

    A staff role ``granted_by`` could not grant or revoke on Users & roles is a
    ``ValidationError``. ``grantable`` (``grantable_keys``) saves the lookup in a loop.
    """
    tokens = set(tokens)
    wanted = tokens & ROLES.keys()
    held = held_builtins(volunteer.tournament, [volunteer])[volunteer.pk]
    shown = set(held if shown is None else shown) & ROLES.keys()
    changes = ((wanted - shown) - held) | ((shown - wanted) & held)
    if changes:
        if grantable is None:
            grantable = grantable_keys(granted_by, volunteer.tournament)
        if refused := changes - grantable:
            raise ValidationError(refused_message(refused))
    VolunteerAssignment.sync(volunteer, {int(t) for t in tokens if t.isdigit()})
    newly_granted = [
        key for key in sorted(wanted - shown) if _grant_staff(volunteer, key, granted_by)
    ]
    for key in sorted(shown - wanted):
        _revoke_staff(volunteer, key)
    return newly_granted


def merge_into_builtin(role, key: str, *, granted_by) -> list[tuple]:
    """Replace a custom role by the staff role ``key``: its holders get the staff role.

    For a custom role that means one of the app's own (an earlier "RL Judge" for Rescue
    judge). The custom role is deleted. Returns ``(volunteer, newly granted staff keys)``
    pairs for the caller to mail.
    """
    holders = list(Volunteer.objects.filter(assignments__role=role))
    granted = [
        (volunteer, [key] if _grant_staff(volunteer, key, granted_by) else [])
        for volunteer in holders
    ]
    role.delete()
    return granted
