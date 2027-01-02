"""What a person may do, and the one path to give and take their roles.

A ``Role`` may carry a ``permission`` (a key of :data:`core.roles.ROLES`). Every approved
``Person`` holding such a role gets that permission set in the role's sport; applicants and
declined people get nothing (:func:`held_permissions` is the one filter).

Roles are given and taken by :func:`give_role` and :func:`take_role`, which also keep the
reviewer rows (``documents.Reviewer``) in step. A person giving roles goes through the gate
:func:`assignable_roles`: :func:`assign_role` and :func:`unassign_role` for one role,
:func:`core.people.role_tokens.assign_roles` for the volunteer pages. Organizers (hosts, region
admins, site admins) give every role; a sport committee the non-committee roles of its sport and
general roles without a permission. Paths that limit roles themselves (default roles, a
volunteer handing on a role they hold) call :func:`give_role` directly.

The roles a volunteer page offers and sets are in :mod:`core.people.role_tokens`; calendar
seats (who an item needs and who fills it) in :mod:`core.people.seats`.
"""

from __future__ import annotations

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from core.people.models import REFEREE_WISH, Person, Role, RoleAssignment
from core.people.referee_loss import check_referee_free
from core.people.retract import clear_retraction_on_decline
from core.roles import REVIEWER_ROLE_KEYS, ROLES, Sport

#: The name of the soccer role whose holders referee (``Role.is_referee``), named like the other
#: Soccer roles ("Soccer: Robot inspector", ``core.roles.Role.display_label``): a built-in role
#: with no permission set (a referee edits only the matches they referee, which their referee
#: add-on gives; results for every match belong to the Soccer committee).
REFEREE_ROLE = "Soccer: Referee"
REFEREE_SUMMARY = (
    "Referees matches (My schedule): enters the result of their own matches, no other permissions."
)

# By label ("Rescue judge") and by the name of the role carrying it ("Rescue: Robot inspector").
BUILTIN_BY_LABEL = {
    name.lower(): role for role in ROLES.values() for name in (role.label, role.display_label)
}
LINKED_ELSEWHERE = "{email}'s sign-in account is already linked to another volunteer here."


# -- what a person may do -----------------------------------------------------------


def held_permissions(*q, **where):
    """Role assignments that give a permission: the role has one and the person is approved.

    ``q`` and ``where`` narrow further (``person__tournament=...``, ``person__user=...``)."""
    return RoleAssignment.objects.filter(
        *q, person__status=Person.Status.APPROVED, **where
    ).exclude(role__permission="")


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


def set_status(person, status: str, *, by, decided_at=None) -> None:
    """Move ``person`` to ``status``, recording who decided and when (now, unless ``decided_at``
    is given); their reviewer rows follow. What the application waited for (a question, an offered
    place, having been handed back) goes with it. Leaving Declined cancels the rejection notice
    still owed. Setting the status they have changes nothing."""
    if person.status == status:
        return
    was_declined = person.status == Person.Status.DECLINED
    person.status, person.decided_by = status, by
    person.decided_at = decided_at or timezone.now()
    marks = ["handed_back_at", "info_asked_at", "chosen_at"]
    for name in marks:
        setattr(person, name, None)
    fields = ["status", "decided_by", "decided_at", *marks]
    person.save(update_fields=[*fields, *clear_retraction_on_decline(person)])
    if was_declined:
        # Circular: the mail code imports this module through core.scopes.
        from core.people.rejection_notice import cancel_open_notices

        cancel_open_notices(person)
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


def is_competition_role(role) -> bool:
    """Whether ``role`` lets its holder do something in the competition, signed in (judge, referee,
    inspect, interview, review); any other role is a job that only names what they do."""
    return bool(role.permission) or role.is_referee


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
    if role is not None:
        return role
    try:
        with transaction.atomic():
            return Role.objects.create(
                tournament=tournament, name=REFEREE_ROLE, sport=Sport.SOCCER, is_referee=True
            )
    except IntegrityError:
        role = Role.objects.filter(tournament=tournament, is_referee=True, league=None).first()
        if role is None:
            raise
        return role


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
    """The sports whose roles the holder of ``snapshot`` gives like that sport's committee: a
    junior exec those of every sport."""
    if snapshot.junior_exec:
        return {sport.value for sport in Sport}
    return {ROLES[key].sport for key in snapshot.grants if key in ROLES and ROLES[key].committee}


def _keys_of(sports) -> list[str]:
    """The permission keys a committee of ``sports`` gives: its sports' non-committee sets."""
    return [key for key, preset in ROLES.items() if preset.sport in sports and not preset.committee]


def assignable_roles(user, tournament):
    """The roles ``user`` may give and take in ``tournament``.

    Organizers (hosts, region admins, site admins): every role. A sport committee member: the
    roles of their committee's sports without a permission or with a non-committee one, and
    the general roles (no sport) without a permission; a junior exec, the same of every sport.
    Anybody else: none."""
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


def own_roles_locked(user, person) -> bool:
    """Whether ``person`` is ``user``, who may not change their own roles: a junior exec gives the
    roles of every sport, so their own would bring them rights they do not have."""
    return (
        user is not None
        and person.user_id == user.pk
        and _snapshot(user, person.tournament).junior_exec
    )


OWN_ROLES = "You cannot change your own roles: ask an organizer."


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
    """:func:`check_referee_free` when ``leaving`` holds their last referee role."""
    leaving_pks = {role.pk for role in leaving if role.is_referee}
    if not leaving_pks:
        return
    if (
        RoleAssignment.objects.filter(person=person, role__is_referee=True)
        .exclude(role_id__in=leaving_pks)
        .exists()
    ):
        return
    several = len(leaving_pks) > 1
    check_referee_free(
        person, f"{'their referee roles' if several else 'the referee role'} cannot be taken away"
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
    if own_roles_locked(by, person):
        raise PermissionDenied(OWN_ROLES)
    if not assignable_roles(by, person.tournament).filter(pk=role.pk).exists():
        raise PermissionDenied(f"You cannot give or take away {role.label}.")


def assign_role(person, role: Role, *, by) -> bool:
    """Give ``person`` the role ``role`` as ``by``, who must be able to
    (:func:`assignable_roles`, else ``PermissionDenied``). False when they held it already.
    Callers mail the new roles (:func:`core.mail.volunteer_texts.notify_grant`), once per save."""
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
