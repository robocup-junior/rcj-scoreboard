"""What a person may do, and the one path to give and take their roles.

A ``Role`` may carry a ``permission`` (a key of :data:`core.roles.ROLES`). Every approved
``Person`` holding such a role gets that permission set in the role's sport; applicants and
declined people get nothing (:func:`held_permissions` is the one filter).

Roles are given and taken by :func:`give_role` and :func:`take_role`, which also keep the
reviewer rows (``documents.Reviewer``) in step. A person giving roles goes through the gate
:func:`assignable_roles`: :func:`assign_role` and :func:`unassign_role` for one role,
:func:`assign_roles` for the volunteer pages. Organizers (hosts, region admins, site admins)
give every role; a sport committee the non-committee roles of its sport and general roles
without a permission. Paths that limit roles themselves (default roles, a volunteer handing
on a role they hold) call :func:`give_role` directly.

The volunteer pages address a role by a token: a permission key for a role carrying a
permission set, else the role's pk as a string.

Calendar seats (#553): a *need* is ``{"role", "label", "count"}``. A category stores its items'
needs (``EventCategory.needs``); a match needs the league's referees and a run one judge, which
are built in and not stored. A seat's *role* is a key: ``referee`` (the tournament's active
referees), a ``core.roles.ROLES`` key (approved people holding a role with that permission
set), anything else (the slug of a role without a permission set, held by approved people with
an account), or ``""`` (a person named on an item without a seat, shown as Staff). A
``SeatPerson`` is ``"user:<id>"`` or ``"referee:<id>"`` with a display name. Names are staff
information: callers show them only to people who see the schedule (``Cap.SCHEDULE_VIEW``).
"""

from __future__ import annotations

import logging
import smtplib
from collections import defaultdict
from dataclasses import dataclass

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef, Q
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify

from core.people.models import REFEREE_WISH, Person, Role, RoleAssignment
from core.people.retract import clear_retraction_on_decline
from core.roles import INTERVIEWER_ROLE_KEYS, REVIEWER_ROLE_KEYS, ROLES, SPORTS_ORDERED, Sport

logger = logging.getLogger(__name__)

#: The name of the soccer role whose holders referee (``Role.is_referee``), named like the other
#: Soccer roles ("Soccer: Robot inspector", ``core.roles.Role.display_label``): a built-in role
#: with no permission set (a referee edits only the matches they referee, which their referee
#: add-on gives; results for every match belong to the Soccer committee).
REFEREE_ROLE = "Soccer: Referee"
REFEREE_SUMMARY = (
    "Referees matches (My matches): enters the result of their own matches, no other permissions."
)

GENERAL_GROUP_LABEL = "General roles"
# By label ("Rescue judge") and by the name of the role carrying it ("Rescue: Robot inspector").
BUILTIN_BY_LABEL = {
    name.lower(): role for role in ROLES.values() for name in (role.label, role.display_label)
}
LINKED_ELSEWHERE = "{email}'s sign-in account is already linked to another volunteer here."
DEACTIVATED = "{email} is deactivated, so they cannot be given staff roles."


# -- what a person may do -----------------------------------------------------------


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


# -- people -------------------------------------------------------------------------


def _sync_reviewer_rows_of(person) -> None:
    """Bring ``person``'s reviewer rows in line with their status and reviewer roles: an
    approved person with an account has them, anyone else has none."""
    from documents.models import sync_reviewer_rows

    revoked = person.status != Person.Status.APPROVED
    for role in Role.objects.filter(assignments__person=person, permission__in=REVIEWER_ROLE_KEYS):
        sync_reviewer_rows(person, role, revoked=revoked)


def _sync_interview_assignments_of(person, old_user_id=None) -> None:
    """Drop interview assignments ``person`` (or their old account) no longer may hold."""
    from interviews.models import drop_lost_interview_assignments

    if old_user_id:
        drop_lost_interview_assignments(person, old_user_id)
    drop_lost_interview_assignments(person)


def set_status(person, status: str, *, by) -> None:
    """Approve or decline ``person`` (or send them back to ``applied``), recording who decided
    and when; their reviewer rows follow. Setting the status they have changes nothing."""
    if person.status == status:
        return
    person.status, person.decided_by, person.decided_at = status, by, timezone.now()
    fields = ["status", "decided_by", "decided_at", *clear_retraction_on_decline(person)]
    person.save(update_fields=fields)
    _sync_reviewer_rows_of(person)
    _sync_interview_assignments_of(person)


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
            set_account(person, user)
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
    set_status(person, Person.Status.APPROVED, by=by)
    return person


def link_people(user) -> list[Person]:
    """Link ``user`` to every unlinked Person with their email (any case), at most one per
    tournament and none where the account already has a Person. Their reviewer roles get
    their reviewer rows now that there is an account, and a referee's blank past tournaments
    are filled in from our records (``soccer.referees.past_events``). Returns the people linked."""
    from soccer.models import Referee
    from soccer.referees.past_events import fill_if_blank

    email = (user.email or "").strip()
    if not email:
        return []
    linked = []
    with_account = Person.objects.filter(user=user).values("tournament_id")
    pending = Person.objects.filter(email__iexact=email, user__isnull=True).exclude(
        tournament_id__in=with_account
    )
    for person in pending.order_by("pk"):
        try:
            with transaction.atomic():
                set_account(person, user)
        except IntegrityError:  # a concurrent sign-in linked one first
            continue
        linked.append(person)
    for referee in Referee.objects.filter(person__in=linked):
        fill_if_blank(referee)  # a blank only; a number a host entered is asked about
    return linked


def set_account(person, user) -> None:
    """Link ``person`` (saved) to the account ``user``, or unlink it (``None``); the caller
    checked that no other person here has ``user``. Every change of ``person.user`` goes
    through here: their reviewer roles' ``Reviewer`` rows (and review assignments) move from the
    old account to ``user`` (Ruling AL); unlinked, the old account loses them
    (:func:`review_drop_warning` says what that costs)."""
    from documents.models import drop_reviewer_rows, move_reviewer_rows

    if person.user_id == getattr(user, "pk", None):
        return
    if user is None:
        drop_reviewer_rows(person)
    else:
        move_reviewer_rows(person, user)
    old_user_id = person.user_id
    person.user = user
    person.save(update_fields=["user"])
    _sync_reviewer_rows_of(person)
    _sync_interview_assignments_of(person, old_user_id)


def review_drop_warning(person) -> str:
    """What unlinking ``person``'s sign-in account costs (:func:`set_account` with ``None``):
    the review assignments of their reviewer roles and the submitted reviews counting through
    them. ``""`` when their account holds no reviewer rows."""
    from documents.coverage import counting_reviews_qs, no_longer_count
    from documents.models import Reviewer, reviewer_league_ids

    if person.user_id is None:
        return ""
    league_ids = reviewer_league_ids(person)
    if not Reviewer.objects.filter(user_id=person.user_id, league_id__in=league_ids).exists():
        return ""
    counted = no_longer_count(
        counting_reviews_qs(
            reviewer_id=person.user_id, submission__document__league_id__in=league_ids
        ).count()
    )
    return f"This drops {person.full_name}'s document review assignments" + (
        f"; {counted}." if counted else "."
    )


def referee_email_holder(
    tournament, email: str, account, *, person_id=None, new: bool = False
) -> tuple[str, Person | None]:
    """Who else here holds a referee's sign-in ``email`` or its ``account`` (None: no account
    yet), besides the referee's own person ``person_id``: ``("", None)`` nobody;
    ``("join", person)`` a person without a referee whom a ``new`` referee joins (unlinked or on
    that account); else the refusal, ``("referee_account" | "referee_email" | "person", them)``.
    """
    same = Q(email__iexact=email)
    if account is not None:
        same |= Q(user=account)
    others = list(
        Person.objects.filter(same, tournament=tournament)
        .exclude(pk=person_id or 0)
        .select_related("referee")
        .order_by("pk")
    )
    for other in others:
        if hasattr(other, "referee"):
            on_account = account is not None and other.user_id == account.pk
            return ("referee_account" if on_account else "referee_email"), other
    if not others:
        return "", None
    match = others[0]
    if new and len(others) == 1 and match.user_id in (None, getattr(account, "pk", None)):
        return "join", match
    return "person", match


def person_without_referee(
    tournament, first_name: str, last_name: str, *, email_less: bool = False
) -> Person | None:
    """The one person here without a referee add-on whose name matches (case, spacing and
    Unicode form ignored, ``core.affiliation.name_key``): who a new referee joins when their
    e-mail matched nobody. ``email_less``: only people without an e-mail or account (the new
    referee brings an e-mail of their own). None when nobody, or more than one, matches."""
    from core.affiliation import name_key

    key = name_key(f"{first_name} {last_name}")
    candidates = Person.objects.filter(tournament=tournament, referee__isnull=True)
    if email_less:
        candidates = candidates.filter(email="", user__isnull=True)
    matches = [person for person in candidates if name_key(person.full_name) == key]
    return matches[0] if len(matches) == 1 else None


def new_referee_joins(
    tournament, email: str, account, first_name: str, last_name: str
) -> tuple[str, Person | None, bool]:
    """Who a new referee (a CSV row) joins, as ``(kind, person, by_name)``: ``kind`` is the
    refusal of ``referee_email_holder`` (empty when there is none); ``person`` the one with that
    e-mail or account without a referee here, else the one of that name
    (``person_without_referee``, ``by_name`` True), else None. The preview's warning and the
    confirm both ask this, so they name the same person."""
    kind, person = (
        referee_email_holder(tournament, email, account, new=True) if email else ("", None)
    )
    if kind not in ("", "join"):
        return kind, None, False
    if person is not None:
        return "", person, False
    person = person_without_referee(tournament, first_name, last_name, email_less=bool(email))
    return "", person, person is not None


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


def link_account(person):
    """The person's login account, linked (or created) from their email when first needed."""
    if person.user_id is not None:
        return person.user
    email = (person.email or "").strip().lower()
    if not email:
        raise ValidationError(
            f"{person.full_name} needs an email address first: staff roles are given "
            "to a sign-in account, which is keyed on it."
        )
    user = account_for_email(email)
    if (
        Person.objects.filter(tournament_id=person.tournament_id, user=user)
        .exclude(pk=person.pk)
        .exists()
    ):
        raise ValidationError(LINKED_ELSEWHERE.format(email=email))
    set_account(person, user)
    return user


# -- the built-in roles -------------------------------------------------------------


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


def referee_role(tournament) -> Role:
    """The tournament's built-in referee role (``is_referee``, no league, no permission set),
    created when missing."""
    role = Role.objects.filter(tournament=tournament, is_referee=True, league=None).first()
    if role is None:
        role = Role.objects.create(
            tournament=tournament, name=REFEREE_ROLE, sport=Sport.SOCCER, is_referee=True
        )
    return role


def ensure_builtin_roles(tournament) -> dict[str, Role]:
    """The tournament's built-in roles, created where missing: the role carrying each permission
    set (keyed by its key, :func:`permission_role`) and the soccer referee role (keyed
    :data:`REFEREE_ROLE`, :func:`referee_role`)."""
    roles = {key: permission_role(tournament, key) for key in ROLES}
    roles[REFEREE_ROLE] = referee_role(tournament)
    return roles


# -- the referee add-on ---------------------------------------------------------------


def ensure_referee(person, *, leagues=None, wanted=None, actor=None):
    """``person``'s referee add-on (``soccer.Referee``), active: created when missing (an existing
    one is left as it is). A referee helps with soccer: it joins their sports (after any
    they have), so the soccer pages list them.

    A new referee may referee ``leagues`` (None: every soccer league of the tournament) and
    wants ``wanted`` of them (None: all, R32), then takes the person's answers; an existing one
    is never changed by them. Their availability is the person's (``core.people.availability``),
    never copied. A referee without an experience level gets the one their ticked past
    tournaments suggest (``soccer.referees.experience.suggested_level``). Call it inside the
    caller's transaction."""
    from auditlog.models import LogEntry

    from core.activity.audit import created_changes, log_bulk
    from core.people.referee_answers import answered_leagues, apply_answers
    from soccer.models import Referee, RefereeLeagueEligibility
    from soccer.referees.experience import fill_level_if_blank

    actor = actor or person.user
    if Sport.SOCCER not in person.discipline_list:
        person.set_disciplines([*person.discipline_list, Sport.SOCCER])
        person.save(update_fields=["league_type", "disciplines"])
    referee = Referee.objects.filter(person=person).first()
    if referee is None:
        answered = answered_leagues(person)
        if leagues is None and answered:
            # The leagues they answered on the application (R32), else every soccer league.
            by_pk = person.tournament.leagues.in_bulk(answered[0])
            leagues = [by_pk[pk] for pk in answered[0] if pk in by_pk]
            wanted = [by_pk[pk] for pk in answered[1] if pk in by_pk]
        if leagues is None:
            leagues = person.tournament.leagues.filter(league_type=Sport.SOCCER).order_by("order")
        leagues = list(leagues)
        referee = Referee.objects.create(tournament=person.tournament, person=person, active=True)
        wanted_ids = None if wanted is None else {league.pk for league in wanted}
        eligibilities = RefereeLeagueEligibility.objects.bulk_create(
            RefereeLeagueEligibility(
                referee=referee, league=league, wants=wanted_ids is None or league.pk in wanted_ids
            )
            for league in leagues
        )
        log_bulk(
            eligibilities, action=LogEntry.Action.CREATE, actor=actor, changes_for=created_changes
        )
        apply_answers(referee)
    fill_level_if_blank(referee)
    return referee


def referee_by_name(tournament, first_name: str, last_name: str):
    """The referee here whose person has these names (case, spacing and Unicode form ignored,
    ``core.affiliation.name_key``; the oldest wins), else a new approved, e-mail-less Person
    given the referee role. A new referee gets no leagues: importers and seeds add what they know.
    For importers that only know names (CatiGoal, seeds)."""
    from core.affiliation import name_key
    from soccer.models import Referee

    key = (name_key(first_name), name_key(last_name))
    for referee in (
        Referee.objects.filter(tournament=tournament).select_related("person").order_by("pk")
    ):
        if (name_key(referee.person.first_name), name_key(referee.person.last_name)) == key:
            return referee
    person = Person.objects.create(
        tournament=tournament,
        first_name=first_name.strip(),
        last_name=last_name.strip(),
        email="",
        status=Person.Status.APPROVED,
        league_type=Sport.SOCCER,
    )
    referee = ensure_referee(person, leagues=[])
    give_role(person, referee_role(tournament))
    return referee


def _remove_referee(person) -> None:
    """``person`` holds no referee role any more: their referee record goes, with its leagues,
    conflicts and calendar feed link (their availability is the person's and stays). A referee
    with a match or a calendar-item seat never gets here (:func:`check_referee_role_free`)."""
    from soccer.models import Referee

    if not RoleAssignment.objects.filter(person=person, role__is_referee=True).exists():
        Referee.objects.filter(person=person).delete()


def builtin_role_names(tournament, *, exclude=None) -> set[str]:
    """Lower-cased names a custom role may not take: every built-in role's label and
    ``display_label``, and the names the tournament's built-in roles carry now (``exclude``:
    the pk of the role being edited, which may keep or take back its own name)."""
    # The bare "Referee" too: it is what a referee wish names (``REFEREE_WISH``).
    names = {*BUILTIN_BY_LABEL, REFEREE_WISH.lower(), REFEREE_ROLE.lower()}
    if exclude is not None and Role.objects.filter(pk=exclude, is_referee=True).exists():
        names.discard(REFEREE_ROLE.lower())
    stored = Role.objects.filter(
        Q(tournament=tournament) & (~Q(permission="") | Q(is_referee=True))
    )
    if exclude is not None:
        stored = stored.exclude(pk=exclude)
    names |= {name.lower() for name in stored.values_list("name", flat=True)}
    return names


# -- who may give which role --------------------------------------------------------


def _snapshot(user, tournament):
    from core.scopes import staff_snapshot

    return staff_snapshot(user, tournament)


def _committee_sports(snapshot) -> set[str]:
    return {ROLES[key].sport for key in snapshot.grants if key in ROLES and ROLES[key].committee}


def _keys_of(sports) -> list[str]:
    """The permission keys a committee of ``sports`` gives: its sports' non-committee sets."""
    return [key for key, preset in ROLES.items() if preset.sport in sports and not preset.committee]


def assignable_roles(user, tournament):
    """The roles ``user`` may give and take in ``tournament``.

    Organizers (hosts, region admins, site admins): every role. A sport committee member: the
    roles of their committee's sports without a permission or with a non-committee one, and
    the general roles (no sport) without a permission. Anybody else: none."""
    roles = Role.objects.filter(tournament=tournament)
    snapshot = _snapshot(user, tournament)
    if snapshot.everything:
        return roles
    sports = _committee_sports(snapshot)
    if not sports:
        return roles.none()
    return roles.filter(
        Q(permission__in=_keys_of(sports)) | Q(permission="", sport__in=[*sports, ""])
    )


def grantable_keys(user, tournament) -> frozenset[str]:
    """The permission keys of the roles ``user`` may give and take (:func:`assignable_roles`)."""
    snapshot = _snapshot(user, tournament)
    if snapshot.everything:
        return frozenset(ROLES)
    return frozenset(_keys_of(_committee_sports(snapshot)))


def may_edit_roles(user, tournament) -> bool:
    """Whether ``user`` may create, rename and delete the tournament's roles and set what they
    carry (``permission``, ``is_referee``): organizers only."""
    return _snapshot(user, tournament).everything


def refused_message(labels) -> str:
    return (
        f"You cannot give or take away {', '.join(sorted(labels))}: People shows "
        "the roles you can grant."
    )


# -- giving and taking --------------------------------------------------------------


def give_role(person, role: Role, *, by=None) -> tuple[RoleAssignment, bool]:
    """Assign ``role`` to ``person``, recording ``by``. A role carrying a permission approves
    the person (a permission holder is an approved Person, :func:`set_status`); a reviewer set
    also gets its per-league reviewer rows; a newly given referee role makes them a referee
    (:func:`ensure_referee`, of the role's league if it has one). No gate: callers limit what
    may be given. Returns ``(assignment, created)``."""
    from documents.models import sync_reviewer_rows

    assignment, created = RoleAssignment.objects.get_or_create(
        person=person, role=role, defaults={"granted_by": by}
    )
    if role.permission:
        set_status(person, Person.Status.APPROVED, by=by)
    if role.permission in REVIEWER_ROLE_KEYS:
        sync_reviewer_rows(person, role)
    if created and role.is_referee:
        ensure_referee(person, leagues=[role.league] if role.league_id else None, actor=by)
    return assignment, created


def check_referee_role_free(person, leaving) -> None:
    """``ValidationError`` when taking the roles ``leaving`` would leave ``person`` with no
    referee role while their referee has any match, played or still to play, or a seat on a
    calendar item: the record keeps them (set it inactive instead). Without any, it is deleted
    with the role, and its leagues, conflicts and calendar feed link go with it."""
    leaving_pks = {role.pk for role in leaving if role.is_referee}
    if not leaving_pks:
        return
    if (
        RoleAssignment.objects.filter(person=person, role__is_referee=True)
        .exclude(role_id__in=leaving_pks)
        .exists()
    ):
        return
    from core.team_events.models import TeamEventReferee
    from soccer.models import MatchReferee

    roles = "the referee role" if len(leaving_pks) == 1 else "their referee roles"
    count = MatchReferee.objects.filter(referee__person=person).values("match").distinct().count()
    if count:
        raise ValidationError(
            f"{person.full_name} is the referee of {count} match(es), played or still to play, "
            f"so {roles} cannot be taken away: the referee keeps their matches. To stop "
            "scheduling them, set them inactive in the Referee card of their page."
        )
    items = list(
        TeamEventReferee.objects.filter(referee__person=person)
        .order_by("teamevent__starts_at", "teamevent__name")
        .values_list("teamevent__name", flat=True)
    )
    if items:
        shown = ", ".join(items[:5]) + (f" and {len(items) - 5} more" if len(items) > 5 else "")
        raise ValidationError(
            f"{person.full_name} is the referee of {len(items)} calendar item(s) ({shown}), so "
            f"{roles} cannot be taken away: take them off the item(s) first, or set them "
            "inactive in the Referee card of their page."
        )


def take_role(person, role: Role) -> bool:
    """Take ``role`` back from ``person``; a reviewer set also loses its reviewer rows unless
    another of the person's roles carries it (``documents.models`` does that on delete), and
    their last referee role takes their referee record with it. Their last referee role stays
    while their referee has any match or calendar-item seat (:func:`check_referee_role_free`,
    a ``ValidationError``).
    No other gate. Returns whether they held it. The Person stays."""
    if role.is_referee and RoleAssignment.objects.filter(person=person, role=role).exists():
        check_referee_role_free(person, [role])
    return _drop_role(person, role)


def _drop_role(person, role: Role) -> bool:
    deleted, _ = RoleAssignment.objects.filter(person=person, role=role).delete()
    if deleted and role.is_referee:
        _remove_referee(person)
    return bool(deleted)


def give_referee_role(referee, *, by) -> list[Role]:
    """A referee written by the referee form or import holds the tournament's referee role,
    active or not (``active`` only says whether they are scheduled): ``[role]`` when it was
    newly given (for the caller's one mail), else ``[]``."""
    role = referee_role(referee.tournament)
    return [role] if give_role(referee.person, role, by=by)[1] else []


def _gate(person, role: Role, by) -> None:
    if not assignable_roles(by, person.tournament).filter(pk=role.pk).exists():
        raise PermissionDenied(f"You cannot give or take away {role.label}.")


def assign_role(person, role: Role, *, by) -> bool:
    """Give ``person`` the role ``role`` as ``by``, who must be able to
    (:func:`assignable_roles`, else ``PermissionDenied``). False when they held it already.
    Callers mail the new roles (:func:`notify_grant`), once per save."""
    _gate(person, role, by)
    return give_role(person, role, by=by)[1]


def unassign_role(person, role: Role, *, by) -> bool:
    """Take ``role`` back from ``person`` as ``by``, through the gate of :func:`assign_role`.
    False when they did not hold it."""
    _gate(person, role, by)
    return take_role(person, role)


def grant_permission(user, tournament, key: str, *, by=None) -> tuple[RoleAssignment, bool]:
    """Give ``user`` the permission set ``key`` in ``tournament``, with no gate: their approved
    Person (:func:`person_for`) holds the role carrying it."""
    return give_role(person_for(user, tournament, by=by), permission_role(tournament, key), by=by)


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


# -- the roles a volunteer page offers ------------------------------------------------


@dataclass(frozen=True)
class RoleOption:
    """One role a volunteer page can show or assign, built-in or custom."""

    token: str  # a permission key, or a custom role's pk as a string
    label: str  # "Rescue judge", "RMZ Judge"
    name: str  # the short column header: the label, or the custom role's bare name
    league: object = None
    sport: str = ""  # a custom role's sport ("" for a role of no sport)
    referee: bool = False  # the referee role: taking it away deletes the referee record

    @property
    def builtin(self) -> bool:
        return self.token in ROLES

    @property
    def league_type(self) -> str:
        """The sport the role belongs to ("" for a role of no sport)."""
        return ROLES[self.token].sport.value if self.builtin else self.sport

    @property
    def group_key(self):
        """A role groups by its sport, never by how it is stored (a permission key or not): a
        built-in role with the sport's other roles that have no league (the Referee role is a
        Soccer role like Soccer committee); a custom one by its league, else by its sport; None:
        a general role of no sport."""
        if self.builtin:
            return self.league_type
        if self.league is not None:
            return self.league.pk
        return self.sport or None


@dataclass(frozen=True)
class RoleGroup:
    label: str
    league: object  # the League, or None for the built-in, general and sport groups
    options: list
    sport: str = ""  # the sport of a group of roles with a sport but no league


def league_label(league) -> str:
    """``League.__str__`` appends the tournament, which is noise inside one tournament."""
    return f"{league.abbrev} · {league.name}"


def role_names(tournament) -> dict[str, str]:
    """``{permission key: name}``: what each built-in role is called here, the stored name of the
    role carrying it (organizers may rename it on the Roles page), else its ``display_label``.
    ``tournament`` may be its slug (the sidebar knows only that)."""
    where = (
        {"tournament__slug": tournament}
        if isinstance(tournament, str)
        else {"tournament": tournament}
    )
    names = {key: preset.display_label for key, preset in ROLES.items()}
    names.update(
        Role.objects.filter(**where, permission__in=list(ROLES)).values_list("permission", "name")
    )
    return names


def role_options(tournament) -> list[RoleOption]:
    """The built-in roles (by the name they have here), then the tournament's custom roles in
    their order."""
    names = role_names(tournament)
    return [
        *(RoleOption(key, names[key], names[key]) for key in ROLES),
        *(
            RoleOption(str(r.pk), r.label, r.name, r.league, r.sport, referee=r.is_referee)
            for r in tournament.roles.filter(permission="").select_related("league")
        ),
    ]


def sport_options(tournament, sport: str) -> list[RoleOption]:
    """The roles of one sport's people: that sport's and the general ones (those without a
    sport); for the whole tournament (``sport=""``) every role."""
    options = role_options(tournament)
    return [option for option in options if option.league_type in ("", sport)] if sport else options


def editable_options(tournament, sport: str, *, organizer: bool) -> list[RoleOption]:
    """The roles a People page of ``sport`` shows and sets: an organizer every one of them, a
    sport's committee all but the committee roles (:func:`assignable_roles` has the last word)."""
    options = sport_options(tournament, sport)
    if organizer:
        return options
    return [option for option in options if not (option.builtin and ROLES[option.token].committee)]


def group_options(options, leagues) -> list[RoleGroup]:
    """Options grouped: general roles, then each sport's roles without a league (its built-in
    roles, then custom ones: Soccer committee ... Referee), then each league that has roles.

    Leagues come in the order ``leagues`` gives them; one without roles has no group.
    """
    by_group: dict[object, list[RoleOption]] = {}
    for option in options:
        by_group.setdefault(option.group_key, []).append(option)
    groups = []
    if None in by_group:
        groups.append(RoleGroup(GENERAL_GROUP_LABEL, None, by_group[None]))
    groups += [
        RoleGroup(sport.label, None, by_group[sport.value], sport=sport.value)
        for sport in SPORTS_ORDERED
        if sport.value in by_group
    ]
    groups += [
        RoleGroup(league_label(league), league, by_group[league.pk])
        for league in leagues
        if league.pk in by_group
    ]
    return groups


# -- who holds which role, as tokens --------------------------------------------------


def held_builtins(people) -> dict[int, set[str]]:
    """``{person pk: permission keys they hold}`` for ``people``."""
    people = list(people)
    held = {person.pk: set() for person in people}
    for person_id, key in held_permissions(person__in=people).values_list(
        "person_id", "role__permission"
    ):
        held[person_id].add(key)
    return held


def assigned_tokens(people) -> dict[int, set[str]]:
    """Every role each person holds, as tokens: custom assignments plus permission keys."""
    people = list(people)
    tokens = held_builtins(people)
    for person_id, role_id in RoleAssignment.objects.filter(
        person__in=people, role__permission=""
    ).values_list("person_id", "role_id"):
        tokens[person_id].add(str(role_id))
    return tokens


def holding(queryset, token):
    """``queryset`` narrowed to people holding the role ``token``."""
    if token in ROLES:
        return queryset.filter(
            Exists(held_permissions(person=OuterRef("pk"), role__permission=token))
        )
    return queryset.filter(assignments__role_id=int(token))


def without_roles(queryset):
    """``queryset`` narrowed to people holding no role at all, built-in or custom."""
    return queryset.filter(assignments__isnull=True)


# -- assigning on the volunteer pages -----------------------------------------------


def _grant_staff(person, key: str, by) -> bool:
    """Give ``person`` (and the sign-in account it links) the permission set ``key``; True if
    it is new. No gate: callers check what ``by`` may give."""
    user = link_account(person)
    role = permission_role(person.tournament, key)
    if RoleAssignment.objects.filter(person=person, role=role).exists():
        return False
    if not user.is_active:
        raise ValidationError(DEACTIVATED.format(email=user.email))
    return give_role(person, role, by=by)[1]


def grant_staff_defaults(person, keys, *, by) -> list[str]:
    """Give ``person`` each permission set of ``keys``, skipping what cannot be given.

    For default roles (#413), which are a convenience: a missing email, an account
    linked to another person or a deactivated one yields no grant, never an error.
    Returns the keys newly granted.
    """
    granted = []
    for key in keys:
        try:
            with transaction.atomic():
                if _grant_staff(person, key, by):
                    granted.append(key)
        except ValidationError:
            break
    return granted


def guarded_tokens(options) -> set[str]:
    """Roles a page must have shown to take away: permission roles and the referee role."""
    return ROLES.keys() | {option.token for option in options if option.referee}


def assign_roles(person, tokens, *, by, shown=None, scope=None) -> list[str]:
    """Give ``person`` exactly ``tokens`` (unknown pks ignored, held roles outside ``scope`` stay);
    return the new permission keys. :func:`guarded_tokens` (the referee role owns the referee
    record) change by what differs from ``shown`` (default: held): given only if not shown, taken
    only if shown, so an old page never takes a role it could not show or gives back one taken
    meanwhile. A change ``by`` may not make (:func:`assignable_roles`) raises, changing nothing."""
    tournament = person.tournament
    tokens = set(tokens)
    held = assigned_tokens([person])[person.pk]
    if scope is not None:
        held &= set(scope)
    held_keys = held & ROLES.keys()
    shown = set(held if shown is None else shown)
    wanted_keys = tokens & ROLES.keys()
    add_keys = sorted((wanted_keys - shown) - held_keys)
    drop_keys = sorted((shown - wanted_keys) & held_keys)
    wanted_pks = {int(t) for t in tokens if t.isdigit()}
    held_pks = {int(t) for t in held if t.isdigit()}
    custom = tournament.roles.filter(permission="").in_bulk(wanted_pks ^ held_pks)
    gone = {pk for pk, r in custom.items() if r.is_referee and str(pk) in shown}
    add_custom = [custom[pk] for pk in sorted(wanted_pks - held_pks - gone) if pk in custom]
    kept = {pk for pk, r in custom.items() if r.is_referee and str(pk) not in shown}
    drop_custom = [custom[pk] for pk in sorted(held_pks - wanted_pks - kept) if pk in custom]
    drop_roles = [
        *drop_custom,
        *Role.objects.filter(assignments__person=person, permission__in=drop_keys),
    ]
    changes = [*add_custom, *drop_roles, *(permission_role(tournament, k) for k in add_keys)]
    if changes:
        allowed = set(assignable_roles(by, tournament).values_list("pk", flat=True))
        if refused := [role for role in changes if role.pk not in allowed]:
            raise ValidationError(refused_message(r.label for r in refused))
    check_referee_role_free(person, drop_roles)
    for role in add_custom:
        give_role(person, role, by=by)
    newly_granted = [key for key in add_keys if _grant_staff(person, key, by)]
    for role in drop_roles:
        take_role(person, role)
    return newly_granted


def merge_into_builtin(role, key: str, *, by) -> list[tuple]:
    """Replace a custom role by the permission role ``key``: its holders get that role.

    For a custom role that means one of the app's own (an earlier "RL Judge" for Rescue
    judge). The custom role is deleted. Returns ``(person, newly granted keys)`` pairs for
    the caller to mail. No gate: only organizers reach it (:func:`may_edit_roles`).
    """
    holders = list(Person.objects.filter(assignments__role=role))
    granted = [(person, [key] if _grant_staff(person, key, by) else []) for person in holders]
    role.delete()
    return granted


# --- Calendar seats (#553) -----------------------------------------------------------------

REFEREE = "referee"
JUDGE = "rescue.judge"
INTERVIEWER = "interviewer"
STAFF_LABEL = "Staff"
#: A run needs one judge (built in, not stored).
RUN_NEEDS = ({"role": JUDGE, "label": "Judge", "count": 1},)
MAX_COUNT = 20


@dataclass(frozen=True)
class SeatPerson:
    key: str
    name: str


def split_key(key: str) -> tuple[str, int] | None:
    """``("user", 5)`` for ``"user:5"``; ``None`` for anything else."""
    kind, _, pk = (key or "").partition(":")
    if kind in ("user", "referee") and pk.isdigit():
        return kind, int(pk)
    return None


def role_key(label: str) -> str:
    """The role a need labelled ``label`` asks for: a built-in staff role when the label is
    that role's label (with or without its sport), else the slug of the label."""
    text = " ".join((label or "").split())
    lowered = text.lower()
    # The calendar's generic Interviewer seat predates the sport-specific scoring roles.
    if lowered == INTERVIEWER:
        return INTERVIEWER
    for key, role in ROLES.items():
        if lowered in (role.label.lower(), role.display_label.lower()):
            return key
    return slugify(text).replace("-", "_")[:60]


def role_label(role: str, needs=()) -> str:
    for need in needs:
        if need["role"] == role:
            return need["label"]
    if not role:
        return STAFF_LABEL
    if role == REFEREE:
        return "Referee"
    if role in ROLES:
        return ROLES[role].display_label
    return role.replace("_", " ").capitalize()


def clean_needs(rows) -> list[dict]:
    """Needs from ``(label, count)`` rows as typed on the categories page: an empty row or a
    count of 0 is no need, a label without a count needs one. Raises ``ValueError`` with the
    reason."""
    out, seen = [], set()
    for label, count in rows:
        label = " ".join((label or "").split())[:60]
        count = str(count or "").strip()
        if not label and not count:
            continue
        if not label:
            raise ValueError("Name the role of each person needed.")
        count = count or "1"
        if not count.isdigit() or int(count) > MAX_COUNT:
            raise ValueError(f"Give how many {label} are needed (0 to {MAX_COUNT}).")
        if int(count) == 0:
            continue
        role = role_key(label)
        if not role:
            raise ValueError(f"{label} is not a role name.")
        if role in seen:
            raise ValueError(f"{label} is listed twice.")
        seen.add(role)
        out.append({"role": role, "label": label, "count": int(count)})
    return out


def needs_of(category) -> list[dict]:
    """A category's stored needs (none for a missing category)."""
    return list(getattr(category, "needs", None) or [])


def match_needs(count: int) -> list[dict]:
    return [{"role": REFEREE, "label": "Referee", "count": count}] if count else []


# --- Who may fill a seat -------------------------------------------------------------------


def user_names(tournament, user_ids) -> dict[int, str]:
    """``{user id: name}``: the person's name here when there is one, else the account's
    name, else its email."""
    from core.models import User

    ids = set(user_ids)
    if not ids:
        return {}
    names = {
        pk: f"{first} {last}".strip() or email
        for pk, first, last, email in User.objects.filter(pk__in=ids).values_list(
            "pk", "first_name", "last_name", "email"
        )
    }
    for pk, first, last in Person.objects.filter(
        tournament=tournament, user_id__in=ids
    ).values_list("user_id", "first_name", "last_name"):
        if f"{first} {last}".strip():
            names[pk] = f"{first} {last}".strip()
    return names


def _referee_name(first: str, last: str) -> str:
    return f"{first} {last}".strip()


def offers(tournament, roles) -> dict[str, list[SeatPerson]]:
    """``{role: [SeatPerson]}``: who may fill a seat of each of ``roles``, by name."""
    from soccer.models import Referee

    out: dict[str, list[SeatPerson]] = {role: [] for role in roles}
    held: dict[int, set[str]] = defaultdict(set)
    if REFEREE in out:
        out[REFEREE] = [
            SeatPerson(f"referee:{pk}", _referee_name(first, last))
            for pk, first, last in Referee.objects.filter(
                tournament=tournament, active=True
            ).values_list("pk", "person__first_name", "person__last_name")
        ]
    staff = [role for role in out if role in ROLES]
    if staff:
        for user_id, role in held_permissions(
            person__tournament=tournament,
            person__user__isnull=False,
            role__permission__in=staff,
        ).values_list("person__user_id", "role__permission"):
            held[user_id].add(role)
    if INTERVIEWER in out:
        # The generic Interviewer seat takes the sport interviewers too: Schedule seats them.
        for user_id in held_permissions(
            person__tournament=tournament,
            person__user__isnull=False,
            role__permission__in=INTERVIEWER_ROLE_KEYS,
        ).values_list("person__user_id", flat=True):
            held[user_id].add(INTERVIEWER)
    custom = {role for role in out if role and role != REFEREE and role not in ROLES}
    if custom:
        for user_id, name in RoleAssignment.objects.filter(
            person__tournament=tournament,
            person__status=Person.Status.APPROVED,
            person__user__isnull=False,
            role__permission="",
            role__is_referee=False,
        ).values_list("person__user_id", "role__name"):
            if role_key(name) in custom:
                held[user_id].add(role_key(name))
    names = user_names(tournament, held)
    for user_id, roles_held in held.items():
        for role in roles_held:
            out[role].append(SeatPerson(f"user:{user_id}", names.get(user_id, "")))
    for people in out.values():
        people.sort(key=lambda p: (p.name.lower(), p.key))
    return out


def candidates(tournament, role: str) -> list[SeatPerson]:
    """Who may fill a seat of ``role`` (see the module docstring)."""
    return offers(tournament, [role])[role]


def any_role(tournament) -> list[tuple[str, str]]:
    """``[(role, label)]`` of every role a person can be added with: referee, the staff roles
    and the tournament's roles without a permission set."""
    out = {REFEREE: "Referee"}
    out.update({key: role.display_label for key, role in ROLES.items()})
    for name in (
        Role.objects.filter(tournament=tournament, permission="", is_referee=False)
        .order_by("name")
        .values_list("name", flat=True)
    ):
        out.setdefault(role_key(name), name)
    return list(out.items())


# --- Who is on an item ---------------------------------------------------------------------


def event_people(tournament, event_ids) -> dict[int, list[tuple[str, SeatPerson]]]:
    """``{event id: [(role, SeatPerson)]}`` of calendar items."""
    from core.team_events.models import TeamEventReferee, TeamEventUser

    out: dict[int, list[tuple[str, SeatPerson]]] = defaultdict(list)
    ids = list(event_ids)
    if not ids:
        return out
    rows = list(
        TeamEventUser.objects.filter(teamevent_id__in=ids)
        .order_by("pk")
        .values_list("teamevent_id", "user_id", "role")
    )
    names = user_names(tournament, {user_id for _event, user_id, _role in rows})
    for event_id, user_id, role in rows:
        out[event_id].append((role, SeatPerson(f"user:{user_id}", names.get(user_id, ""))))
    for event_id, referee_id, role, first, last in (
        TeamEventReferee.objects.filter(teamevent_id__in=ids)
        .order_by("pk")
        .values_list(
            "teamevent_id",
            "referee_id",
            "role",
            "referee__person__first_name",
            "referee__person__last_name",
        )
    ):
        out[event_id].append(
            (role, SeatPerson(f"referee:{referee_id}", _referee_name(first, last)))
        )
    return out


def run_people(tournament, run_ids) -> dict[int, list[tuple[str, SeatPerson]]]:
    """``{run id: [(role, SeatPerson)]}`` of rescue runs."""
    from rescue.models import RunPerson

    out: dict[int, list[tuple[str, SeatPerson]]] = defaultdict(list)
    ids = list(run_ids)
    if not ids:
        return out
    rows = list(RunPerson.objects.filter(run_id__in=ids).values_list("run_id", "user_id", "role"))
    names = user_names(tournament, {user_id for _run, user_id, _role in rows})
    for run_id, user_id, role in rows:
        out[run_id].append((role, SeatPerson(f"user:{user_id}", names.get(user_id, ""))))
    return out


def staffing(item_needs, assigned) -> list[dict]:
    """One row per need (``names`` of who fills it, ``missing`` seats), then one per other
    role someone holds on the item (nothing missing)."""
    by_role: dict[str, list[str]] = {}
    for role, person in assigned:
        by_role.setdefault(role, []).append(person.name)
    out = []
    for need in item_needs:
        names = by_role.pop(need["role"], [])
        out.append(
            {
                "role": need["role"],
                "label": need["label"],
                "names": names,
                "missing": max(0, need["count"] - len(names)),
            }
        )
    for role, names in by_role.items():
        out.append({"role": role, "label": role_label(role), "names": names, "missing": 0})
    return out
