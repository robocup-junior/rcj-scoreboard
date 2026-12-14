"""Who approves a volunteer application, and for which side (issue #686, shape 1).

- Organizers approve any applicant, for the local side.
- League organizers and committees approve the applicants of their sports
  (:func:`committee_decides`), for the international side.
- Members of an approval group approve any applicant, for their group's side.

Each of them may approve, veto, lift a veto and comment; in regular mode the side is ignored. A
volunteer who only decides as a peer (``core.people.applications.peer_sports``) holds no side:
they approve a Waiting application and do nothing else. Nobody holds a side on their own
application.

The approvers' mail is here too: the other side's when a hold starts, and the daily digest of
what waits. Both are queued; the notifier sends them.

``core.people.applications`` imports this module, so this one must not import it.
"""

from dataclasses import dataclass
from functools import cache, partial

from django.contrib.auth import get_user_model
from django.utils import timezone

from core.mail.volunteer_texts import Purpose, address, queue, volunteer_mail
from core.models import TournamentMembership
from core.models.hours import tournament_tz
from core.people.approval import A, Move, Refused, held_by, plan
from core.people.approval_models import (
    ApplicationDecision,
    ApprovalGroup,
    ApprovalGroupMember,
    Side,
)
from core.people.models import Person, share_leagues
from core.people.service import held_permissions
from core.roles import Cap, Sport
from core.scopes import staff_snapshot

_UNKNOWN = object()


def committee_decides(staff, applicant) -> bool:
    """Whether ``staff`` manages the volunteers of a sport ``applicant`` wishes for. An applicant
    with no wishes and no link discipline is any committee's; one wishing only for roles of no
    sport is the organizers' alone (Ruling AM)."""
    sports = applicant.wished_sports()
    if not sports:
        if applicant.preferred_roles:
            return False
        sports = Sport
    return any(Cap.VOLUNTEERS_MANAGE in staff.caps(None, sport) for sport in sports)


def group_sides(user, tournament) -> frozenset[str]:
    """The sides of the approver groups ``user`` belongs to in ``tournament``."""
    if not user.is_authenticated:
        return frozenset()
    return frozenset(
        ApprovalGroupMember.objects.filter(
            group__tournament=tournament, group__kind=ApprovalGroup.Kind.APPROVERS, user=user
        ).values_list("group__side", flat=True)
    )


def approver_sides(user, tournament, staff, applicant, *, groups=None) -> frozenset[str]:
    """The sides (``Side`` values) ``user`` approves ``applicant`` for; empty for someone who is
    no approver of this application, and for the applicant themselves. An organizer holds the
    local side and no other by their seat, so two organizers cannot hold and confirm between
    them. ``groups`` answers :func:`group_sides` for a caller that asks about many applicants
    (a callable)."""
    if not user.is_authenticated or user.pk == applicant.user_id:
        return frozenset()
    sides = set(groups() if groups is not None else group_sides(user, tournament))
    if Cap.TOURNAMENT_SETTINGS in staff.caps():
        sides.add(Side.LOCAL.value)
    elif committee_decides(staff, applicant):
        sides.add(Side.INTERNATIONAL.value)
    return frozenset(sides)


def approver_move(
    user, tournament, staff, person, action, *, now, groups=None, holder=_UNKNOWN
) -> Move:
    """The move ``action`` by ``user`` makes on ``person`` (:func:`core.people.approval.plan`),
    or :class:`Refused`. ``holder`` is :func:`held_by` of the person when the caller has it."""
    if holder is _UNKNOWN:
        holder = held_by(person)
    return plan(
        person,
        action,
        mode=tournament.approval_mode,
        sides=approver_sides(user, tournament, staff, person, groups=groups),
        same_user=holder is not None and holder == user.pk,
        now=now,
        hold_hours=tournament.approval_hold_hours,
    )


@dataclass(frozen=True)
class Viewer:
    """What one user may do with an application's comments: the sides they approve it for (with
    none they neither read nor write), and whether they are an organizer, who reads every one."""

    sides: frozenset[str]
    organizer: bool


def viewer_rights(user, tournament, staff, applicant, *, groups=None) -> Viewer:
    """``user``'s :class:`Viewer` for ``applicant``'s application."""
    sides = approver_sides(user, tournament, staff, applicant, groups=groups)
    return Viewer(sides=sides, organizer=bool(sides) and Cap.TOURNAMENT_SETTINGS in staff.caps())


def may_join_group(user, tournament) -> bool:
    """Only someone already in the tournament joins an approval group: an organizer of it or an
    accepted volunteer."""
    return user.is_active and (
        TournamentMembership.objects.filter(tournament=tournament, user=user).exists()
        or Person.objects.filter(
            tournament=tournament, user=user, status=Person.Status.APPROVED
        ).exists()
    )


def candidate_users(tournament) -> list:
    """The accounts that may hold a side in ``tournament``: its organizers, its accepted
    volunteers who hold a permission role, and the members of its approval groups."""
    ids = set(
        TournamentMembership.objects.filter(tournament=tournament).values_list("user_id", flat=True)
    )
    ids.update(
        held_permissions(person__tournament=tournament).values_list("person__user_id", flat=True)
    )
    ids.update(
        ApprovalGroupMember.objects.filter(group__tournament=tournament).values_list(
            "user_id", flat=True
        )
    )
    ids.discard(None)
    return list(get_user_model().objects.filter(pk__in=ids, is_active=True).order_by("pk"))


def notify_hold(person, decision) -> int:
    """Queue ``approval_waiting`` to each approver of the side that has to confirm ``person``'s
    held application, but not to the one whose approval (``decision``) holds it, who cannot
    confirm it. Returns how many were queued."""
    tournament = person.tournament
    other = Side.INTERNATIONAL.value if person.held_side == Side.LOCAL else Side.LOCAL.value
    queued = 0
    for user in candidate_users(tournament):
        if user.pk == decision.actor_id:
            continue
        if other in approver_sides(user, tournament, staff_snapshot(user, tournament), person):
            queued += queue(
                volunteer_mail(
                    tournament,
                    Purpose.APPROVAL_WAITING,
                    to=address(user),
                    applicant=person,
                    dedupe_key=f"approval-waiting:{decision.pk}:{user.pk}",
                )
            )
    return queued


def _holders(people) -> dict[int, int | None]:
    """``{person id: held_by}`` for the Held among ``people``, in one query."""
    held = [person.pk for person in people if person.status == Person.Status.HELD]
    holders: dict[int, int | None] = {}
    if held:
        steps = ApplicationDecision.objects.filter(person__in=held, action=A.APPROVE)
        for person_id, actor_id in steps.order_by("created_at", "id").values_list(
            "person_id", "actor_id"
        ):
            holders[person_id] = actor_id  # the last approve step wins
    return holders


def queue_pending_digest(tournament, now) -> int:
    """Queue ``pending_approvals`` to each approver with something to decide in ``tournament``:
    a Waiting application they may approve, or a Held one they may confirm. In international
    mode that reaches both sides; peers get none. One per approver and day of the tournament.
    Returns how many were queued."""
    waiting = share_leagues(
        tournament.people.filter(status__in=(Person.Status.APPLIED, Person.Status.HELD))
        .select_related("join_link")
        .prefetch_related("join_link__roles"),
        tournament,
    )
    if not waiting:
        return 0
    holders = _holders(waiting)
    day = timezone.localdate(now, timezone=tournament_tz(tournament)).isoformat()
    queued = 0
    for user in candidate_users(tournament):
        staff = staff_snapshot(user, tournament)
        given = {"now": now, "groups": cache(partial(group_sides, user, tournament))}
        if any(
            may_move(
                user, tournament, staff, person, A.APPROVE, holder=holders.get(person.pk), **given
            )
            for person in waiting
        ):
            queued += queue(
                volunteer_mail(
                    tournament,
                    Purpose.PENDING_APPROVALS,
                    to=address(user),
                    dedupe_key=f"pending-approvals:{tournament.pk}:{user.pk}:{day}",
                )
            )
    return queued


def may_move(user, tournament, staff, person, action, **given) -> bool:
    """Whether :func:`approver_move` lets ``user`` make ``action`` on ``person`` (``given``: its
    keyword arguments)."""
    try:
        approver_move(user, tournament, staff, person, action, **given)
    except Refused:
        return False
    return True
