"""Who decides a volunteer application, and from which seat.

- An exec (whoever manages all volunteers: organizers, the admins above them, and the junior execs
  of an international event) decides any.
- A league committee decides the applications that are with one of its leagues
  (:func:`routed_sport`): those an organizer or the LOC sent there. One committee serves all
  leagues of a sport, so Rescue has one for all of Rescue.
- With the step ``Tournament.loc_decides``, the LOC decides the volunteers of its own region in
  place of the execs, whatever they picked: it accepts them or sends them to a league committee, and sends
  their acceptance email. It may read the others and write notes on them.

Someone who only holds a role in a league decides nobody, and nobody decides their own
application. What each seat may do is the table of :mod:`core.people.approval`.

The deciders' mail is here too: the daily digest of what waits for them.

``core.people.applications`` imports this module, so this one must not import it.
"""

from dataclasses import dataclass
from functools import cache, partial

from django.contrib.auth import get_user_model
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone
from django.utils.translation import ngettext, npgettext, pgettext

from core.mail.volunteer_texts import DASHBOARD_PAGE, Purpose, queue, volunteer_mail
from core.models import TournamentMembership
from core.models.hours import tournament_tz
from core.people.approval import EXEC, LEAGUE, LOC, Move, Refused, plan
from core.people.approval_models import ApprovalGroup, ApprovalGroupMember, ApprovalMode
from core.people.group_sport import committee_sports_of, left_by_loc, routed_sport, shown_sport
from core.people.models import Person, share_leagues
from core.people.service import held_permissions
from core.roles import ROLES, Cap, Sport
from core.scopes import staff_snapshots_for


def is_exec(staff) -> bool:
    return Cap.TOURNAMENT_VOLUNTEERS_MANAGE in staff.caps()


def committee_decides(staff, applicant) -> bool:
    """Whether ``applicant`` is with a league committee ``staff`` sits on."""
    return any(
        Cap.VOLUNTEERS_MANAGE in staff.caps(None, sport) for sport in committee_sports_of(applicant)
    )


def committee_reads(staff, applicant) -> bool:
    """Whether a committee ``staff`` sits on still reads ``applicant``, whom it accepted and whose
    acceptance email is not sent yet."""
    sport = applicant.chosen_at and shown_sport(applicant)
    return bool(sport) and Cap.VOLUNTEERS_MANAGE in staff.caps(None, sport)


def _loc_members(tournament):
    """The LOC members of ``tournament`` (or its pk). Only an international event, or one whose
    LOC decides, has an LOC, and only its organizers and accepted volunteers are on it
    (:func:`may_join_group`): withdrawing ends it."""
    here = {"tournament": OuterRef("group__tournament"), "user": OuterRef("user")}
    return ApprovalGroupMember.objects.filter(
        Exists(TournamentMembership.objects.filter(**here))
        | Exists(Person.objects.filter(**here, status=Person.Status.APPROVED)),
        Q(group__tournament__approval_mode=ApprovalMode.INTERNATIONAL)
        | Q(group__tournament__loc_decides=True),
        group__tournament=tournament,
        group__kind=ApprovalGroup.Kind.LOC,
    )


def loc_regions(user, tournament) -> frozenset[str] | None:
    """The regions ``user`` decides for on the LOC of ``tournament`` (the tournament or its pk),
    none while the LOC does not decide; None for someone who is not on it."""
    if not user.is_authenticated:
        return None
    rows = (
        _loc_members(tournament)
        .filter(user=user)
        .values_list("group__region", "group__tournament__loc_decides")
    )
    return frozenset(region for region, decides in rows if region and decides) if rows else None


def on_loc(user, tournament) -> bool:
    return loc_regions(user, tournament) is not None


def leave_loc(person) -> None:
    """Take ``person`` off the LOC and the junior execs of their tournament when their application ends, or being
    accepted again would bring the place back. An organizer is on it without an application."""
    here = {"tournament": person.tournament_id, "user": person.user_id}
    if person.user_id is None or TournamentMembership.objects.filter(**here).exists():
        return
    ApprovalGroupMember.objects.filter(
        group__tournament=person.tournament_id, user=person.user_id
    ).delete()


def has_loc(tournament) -> bool:
    return tournament.approval_mode == ApprovalMode.INTERNATIONAL or tournament.loc_decides


def host_regions(tournament) -> frozenset[str]:
    """The LOC's regions: a volunteer from one is local to an international event."""
    if not has_loc(tournament):
        return frozenset()
    return frozenset(tournament.approval_groups.exclude(region="").values_list("region", flat=True))


def deciding_regions(tournament) -> frozenset[str]:
    """The regions whose volunteers the LOC of ``tournament`` decides: those with a member."""
    if not tournament.loc_decides:
        return frozenset()
    return frozenset(_loc_members(tournament).values_list("group__region", flat=True)) - {""}


def with_loc(applicant, regions) -> bool:
    """Whether the LOC of ``regions`` (:func:`deciding_regions`) has the next step on
    ``applicant``, who is with no committee."""
    return (
        applicant.region in regions and not routed_sport(applicant) and not left_by_loc(applicant)
    )


def approves_any(staff, regions) -> bool:
    """Whether someone decides any application at all (``regions``: a callable answering
    :func:`loc_regions`). It reads no applications, so a caller checks it before loading them."""
    return (
        is_exec(staff)
        or any(Cap.VOLUNTEERS_MANAGE in staff.caps(None, sport) for sport in Sport)
        or regions() is not None
    )


def seat_for(user, tournament, staff, applicant, *, regions=None) -> str:
    """The seat ``user`` decides ``applicant`` from: ``exec``, ``league``, ``loc``, or empty.
    ``regions`` answers :func:`loc_regions` for a caller that asks about many (a callable)."""
    if not user.is_authenticated or user.pk == applicant.user_id:
        return ""
    if is_exec(staff):
        return EXEC
    if committee_decides(staff, applicant):
        return LEAGUE
    own = regions() if regions is not None else loc_regions(user, tournament)
    # Handed back by the LOC: the execs decide, until one sends it to a committee.
    if own and applicant.region in own and not left_by_loc(applicant):
        return LOC
    return ""


def approver_move(user, tournament, staff, person, action, *, regions=None) -> Move:
    """The move ``action`` by ``user`` makes on ``person`` (:func:`core.people.approval.plan`),
    or :class:`Refused`."""
    return plan(person, action, seat=seat_for(user, tournament, staff, person, regions=regions))


@dataclass(frozen=True)
class Viewer:
    """What one user may do with an application: the ``seat`` they decide it from, and whether
    they read it and write notes (``reads``: everyone who decides it, and the LOC)."""

    seat: str
    reads: bool

    @property
    def organizer(self) -> bool:
        return self.seat == EXEC


def viewer_rights(user, tournament, staff, applicant, *, regions=None) -> Viewer:
    """``user``'s :class:`Viewer` for ``applicant``'s application."""
    regions = regions or partial(loc_regions, user, tournament)
    seat = seat_for(user, tournament, staff, applicant, regions=regions)
    own = user.is_authenticated and user.pk == applicant.user_id
    reads = bool(seat) or (not own and (committee_reads(staff, applicant) or regions() is not None))
    return Viewer(seat=seat, reads=reads)


def may_join_group(user, tournament) -> bool:
    """Only someone already in the tournament joins the LOC or the junior execs: an organizer of it or an accepted
    volunteer."""
    return user.is_active and (
        TournamentMembership.objects.filter(tournament=tournament, user=user).exists()
        or Person.objects.filter(
            tournament=tournament, user=user, status=Person.Status.APPROVED
        ).exists()
    )


def candidate_users(tournament) -> list:
    """The accounts that may decide in ``tournament``: its organizers, its accepted volunteers
    who hold a permission role, the LOC and the junior execs."""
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


def notice_handlers(tournament, person) -> list:
    """The accounts that may send or skip ``person``'s "Not accepted" mail: the organizers."""
    users = candidate_users(tournament)
    snapshots = staff_snapshots_for(users, tournament)
    return [
        user for user in users if seat_for(user, tournament, snapshots[user.pk], person) == EXEC
    ]


def waiting_summary(count: int, waited) -> str:
    """What the digest says waits: ``count`` applications, the oldest of them for ``waited`` (a
    ``timedelta``). It names nobody."""
    text = ngettext(
        "%(count)s volunteer application is waiting for your decision. It has waited %(waited)s.",
        "%(count)s volunteer applications are waiting for your decision. "
        "The oldest has waited %(waited)s.",
        count,
    )
    return text % {"count": count, "waited": _span(waited)}


def _span(waited) -> str:
    """``waited`` in whole days, else in whole hours: "4 days", "1 hour", "less than an hour"."""
    days, hours = waited.days, waited.seconds // 3600
    if days:
        return npgettext("waited", "%(count)s day", "%(count)s days", days) % {"count": days}
    if hours:
        return npgettext("waited", "%(count)s hour", "%(count)s hours", hours) % {"count": hours}
    return pgettext("waited", "less than an hour")


def queue_pending_digest(tournament, now) -> int:
    """Queue ``pending_approvals`` to each decider with something to decide in ``tournament``,
    once per day of the tournament; a League Exec gets none, as volunteers are the other execs'.
    The mail names no applicant: it says how many wait for that person and how long the oldest
    has (:func:`waiting_summary`). Returns how many were queued."""
    waiting = waiting_applications(tournament)
    if not waiting:
        return 0
    day = timezone.localdate(now, timezone=tournament_tz(tournament)).isoformat()
    queued = 0
    Area = TournamentMembership.Area
    for_leagues = set(
        tournament.memberships.filter(area=Area.LEAGUES).values_list("user_id", flat=True)
    )
    users = [user for user in candidate_users(tournament) if user.pk not in for_leagues]
    snapshots = staff_snapshots_for(users, tournament)
    for user in users:
        theirs = awaiting_approval(user, tournament, snapshots[user.pk], waiting)
        if theirs:
            oldest = min(person.applied_at or person.created_at for person in theirs)
            queued += queue(
                volunteer_mail(
                    tournament,
                    Purpose.PENDING_APPROVALS,
                    reader=user,
                    page=DASHBOARD_PAGE,
                    count=len(theirs),
                    waiting=partial(waiting_summary, len(theirs), now - oldest),
                    dedupe_key=f"pending-approvals:{tournament.pk}:{user.pk}:{day}",
                )
            )
    return queued


def waiting_applications(tournament) -> list[Person]:
    """``tournament``'s applications that wait for a decision (``share_leagues``), without those
    waiting for the volunteer's answer."""
    return share_leagues(
        tournament.people.filter(status=Person.Status.APPLIED, info_asked_at=None)
        .select_related("join_link", "group_league")
        .prefetch_related("join_link__roles", "application_decisions"),
        tournament,
    )


def committee_sports(tournament, **member) -> frozenset[str]:
    """The sports whose league committee has at least one member in ``tournament`` (``member``:
    narrows whom to count, like ``person__user=...``)."""
    deciding = [key for key, role in ROLES.items() if Cap.VOLUNTEERS_MANAGE in role.caps]
    held = held_permissions(person__tournament=tournament, role__permission__in=deciding, **member)
    return frozenset(
        ROLES[key].sport for key in held.values_list("role__permission", flat=True).distinct()
    )


def awaiting_approval(user, tournament, staff, waiting) -> list[Person]:
    """The applications among ``waiting`` (:func:`waiting_applications`) that wait for ``user``.
    An organizer may decide every one, but one that is with a league committee waits for the
    committee, and one from the LOC's region for the LOC: the organizers hear only of those nobody
    else is asked about, a league whose committee has no members yet included. An organizer who
    sits on that committee or LOC hears of it too: they may be its only member."""
    local = cache(partial(deciding_regions, tournament))
    regions = cache(partial(loc_regions, user, tournament))
    seats = {
        person.pk: seat_for(user, tournament, staff, person, regions=regions) for person in waiting
    }
    seated = cache(partial(committee_sports, tournament))
    own = cache(partial(committee_sports, tournament, person__user=user))

    def others_asked(person) -> bool:
        if sport := routed_sport(person):
            return sport in seated() and sport not in own()
        return with_loc(person, local()) and person.region not in (regions() or ())

    return [
        person
        for person in waiting
        if seats[person.pk] and (seats[person.pk] != EXEC or not others_asked(person))
    ]


def may_move(user, tournament, staff, person, action, **given) -> bool:
    """Whether :func:`approver_move` lets ``user`` make ``action`` on ``person`` (``given``: its
    keyword arguments)."""
    try:
        approver_move(user, tournament, staff, person, action, **given)
    except Refused:
        return False
    return True
