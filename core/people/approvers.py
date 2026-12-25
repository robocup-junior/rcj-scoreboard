"""Who decides a volunteer application, and for which side: :class:`Approver`.

- Organizers approve any applicant, for the local side.
- Committees approve the applicants of their sports, for the international side.
- Members of an approval group approve any applicant, for their group's side. In international
  mode the junior execs approve any applicant too, for the international side.

Each of them may approve, veto, lift a veto and comment; in regular mode the side is ignored.

If the tournament allows it (``volunteers_may_decide_requests``, on by default and turned off when
the organizers choose the international mode), an approved volunteer decides as a peer the
applications whose wished sports include a sport of a role they hold (a referee: soccer). They hold
no side: they approve a Waiting application and do nothing else, and give only the roles of that
sport they hold themselves.

Nobody decides their own application.

The approvers' mail is here too: the other side's when a hold starts, and the daily digest of
what waits. Both are queued; the notifier sends them.

``core.people.applications`` imports this module, so this one must not import it.
"""

from functools import cache, cached_property, partial

from django.contrib.auth import get_user_model
from django.db.models import Q
from django.utils import timezone

from core.mail.volunteer_texts import DASHBOARD_PAGE, Purpose, address, queue, volunteer_mail
from core.models import TournamentMembership
from core.models.hours import tournament_tz
from core.people.approval import A, Move, Refused, expiring_holds, held_by, hold_steps, plan
from core.people.approval_models import (
    ApprovalGroup,
    ApprovalGroupMember,
    ApprovalMode,
    Side,
)
from core.people.default_roles import (
    assignable_keys,
    default_roles_for,
    in_role_order,
    is_committee,
)
from core.people.models import Person, Role, share_leagues
from core.people.service import assignable_roles, held_permissions
from core.people.wishes import wished_roles
from core.roles import Cap
from core.scopes import staff_snapshot
from core.text import counted

#: How someone decides an application (:meth:`Approver.kind`).
HOST_OR_COMMITTEE = "host_or_committee"
GROUP = "group"
PEER = "peer"

_UNKNOWN = object()


def group_sides(user, tournament) -> frozenset[str]:
    """The sides ``user`` approves for by their groups in ``tournament``: each approvers group's
    side, and the international side for a junior execs group while the approval mode is
    international (in regular mode that group grants nothing)."""
    if not user.is_authenticated:
        return frozenset()
    rows = (
        ApprovalGroupMember.objects.filter(group__tournament=tournament, user=user)
        .filter(
            Q(group__kind=ApprovalGroup.Kind.APPROVERS)
            | Q(
                group__kind=ApprovalGroup.Kind.JUNIOR_EXECS,
                group__tournament__approval_mode=ApprovalMode.INTERNATIONAL,
            )
        )
        .values_list("group__kind", "group__side")
    )
    return frozenset(
        Side.INTERNATIONAL.value if kind == ApprovalGroup.Kind.JUNIOR_EXECS else side
        for kind, side in rows
    )


class Approver:
    """What ``user`` may decide about the volunteers of ``tournament``: by their seat (``staff``,
    their ``core.scopes.StaffSnapshot``, read when the caller has none), by their approval groups
    and as a fellow volunteer. The groups and roles are read once, when first asked for, so make
    a new one to see rights that changed (under the tournament lock, say)."""

    def __init__(self, user, tournament, staff=None):
        self.user = user
        self.tournament = tournament
        self.staff = staff if staff is not None else staff_snapshot(user, tournament)
        self._default_roles = cache(partial(default_roles_for, tournament))

    # -- who they are --------------------------------------------------------------------

    @property
    def organizer(self) -> bool:
        return Cap.TOURNAMENT_SETTINGS in self.staff.caps()

    @cached_property
    def group_sides(self) -> frozenset[str]:
        return group_sides(self.user, self.tournament)

    @cached_property
    def peer_roles(self) -> list[Role]:
        """The roles of a sport they hold as an approved volunteer, while the tournament lets
        volunteers decide (from its ``peer_approval_from`` date): what they decide for as a
        fellow volunteer, and what they may then give."""
        tournament = self.tournament
        if not self.user.is_authenticated or not tournament.volunteers_may_decide_requests:
            return []
        if tournament.peer_approval_from and (
            timezone.localdate(timezone=tournament_tz(tournament)) < tournament.peer_approval_from
        ):
            return []
        return list(
            Role.objects.filter(
                tournament=tournament,
                assignments__person__user=self.user,
                assignments__person__status=Person.Status.APPROVED,
            )
            .filter(~Q(sport="") | Q(league__isnull=False))
            .select_related("league")
            .distinct()
        )

    @cached_property
    def peer_sports(self) -> frozenset[str]:
        """The sports whose applications they decide as a fellow volunteer."""
        return frozenset(role.decided_by_sport for role in self.peer_roles)

    @property
    def approves_any(self) -> bool:
        """Whether they approve any application at all: an organizer, a committee of a sport, a
        group member. It reads no applications, so ask it before loading them."""
        return self.organizer or bool(self.staff.managed_sports) or bool(self.group_sides)

    @property
    def manages_peers(self) -> bool:
        """Whether they give and take roles on the "Approved volunteers" panel
        (``core.people.peers``): organizers, committees and those who decide as a fellow
        volunteer."""
        return self.organizer or bool(self.staff.managed_sports) or bool(self.peer_sports)

    # -- one application -----------------------------------------------------------------

    def _by_seat(self, person) -> bool:
        """An organizer, or the committee of a sport ``person`` wishes for. An applicant with no
        wishes and no link discipline is any committee's; one wishing only for roles of no sport
        is the organizers' alone."""
        if self.organizer:
            return True
        if sports := person.wished_sports():
            return bool(self.staff.managed_sports & sports)
        return not person.preferred_roles and bool(self.staff.managed_sports)

    def _barred(self, person) -> bool:
        """Nobody decides their own application, nor without signing in."""
        return not self.user.is_authenticated or self.user.pk == person.user_id

    def kind(self, person) -> str | None:
        """How they may decide ``person``'s application: as an approver by seat
        (``HOST_OR_COMMITTEE``) or by group (``GROUP``), as a fellow volunteer (``PEER``), who
        approves a waiting application and settles an approved one's update and has no say on a
        held or rejected one, or not at all (None)."""
        if self._barred(person):
            return None
        if self._by_seat(person):
            return HOST_OR_COMMITTEE
        if self.group_sides:
            return GROUP
        if person.status in (Person.Status.APPLIED, Person.Status.APPROVED) and (
            self.peer_sports & person.wished_sports()
        ):
            return PEER
        return None

    def sides(self, person) -> frozenset[str]:
        """The sides (``Side`` values) they approve ``person`` for; empty for someone who is no
        approver of this application. An organizer holds the local side and no other by their
        seat, so two organizers cannot hold and confirm between them."""
        if self._barred(person):
            return frozenset()
        if not self._by_seat(person):
            return self.group_sides
        seat = Side.LOCAL if self.organizer else Side.INTERNATIONAL
        return self.group_sides | {seat.value}

    def move(self, person, action, *, now=None, holder=_UNKNOWN) -> Move:
        """The move ``action`` by them makes on ``person`` (:func:`core.people.approval.plan`),
        or :class:`Refused`. ``now``: this moment unless given. ``holder`` is :func:`held_by` of
        the person when the caller has it."""
        if holder is _UNKNOWN:
            holder = held_by(person)
        peer = self.kind(person) == PEER
        return plan(
            person,
            A.PEER_APPROVE if peer and action == A.APPROVE else action,
            mode=self.tournament.approval_mode,
            sides=self.sides(person),
            peer=peer,
            same_user=holder is not None and holder == self.user.pk,
            now=now or timezone.now(),
            hold_hours=self.tournament.approval_hold_hours,
            runs_out=lambda: person.pk in expiring_holds(self.tournament, [person]),
        )

    def may(self, person, action, **given) -> bool:
        """Whether :meth:`move` lets them make ``action`` on ``person`` (``given``: its keyword
        arguments)."""
        try:
            self.move(person, action, **given)
        except Refused:
            return False
        return True

    def awaiting(self, waiting, holders, now) -> list[Person]:
        """The applications among ``waiting`` and ``holders`` (:func:`waiting_applications`) that
        wait for their decision as an approver: a Waiting one they may approve, a Held one they
        may confirm. A peer and the approver whose approval holds an application get none."""
        return [
            person
            for person in waiting
            if self.sides(person)
            and self.may(person, A.APPROVE, now=now, holder=holders.get(person.pk))
        ]

    # -- the roles a decision gives ------------------------------------------------------

    @cached_property
    def _tournament_roles(self) -> list[Role]:
        return in_role_order(
            Role.objects.filter(tournament=self.tournament).select_related("league")
        )

    @cached_property
    def seat_roles(self) -> list[Role]:
        """The roles they may give on their own: what they may assign on the People pages
        (organizers every role, a committee its sports' roles), and the permission roles they may
        pass on (:func:`core.people.default_roles.assignable_keys`: those they hold)."""
        assignable = set(assignable_roles(self.user, self.tournament).values_list("pk", flat=True))
        keys = assignable_keys(self.user, self.tournament)
        return [
            role
            for role in self._tournament_roles
            if role.pk in assignable or role.permission in keys
        ]

    def offered_roles(self, person) -> list[Role]:
        """The roles they may give with a decision on ``person``: :attr:`seat_roles`. A fellow
        volunteer gives only the roles they hold themselves of the sports ``person`` wishes,
        never a committee role. An approval group member is also offered the roles ``person``
        wished for, but no committee role: the group accepts what the volunteer asked for, and
        may untick it."""
        kind = self.kind(person)
        if kind == PEER:
            sports = person.wished_sports()
            return [
                role
                for role in in_role_order(self.peer_roles)
                if not is_committee(role) and role.decided_by_sport in sports
            ]
        if kind != GROUP:
            return self.seat_roles
        asked = {
            role.pk
            for role in wished_roles(person, self._tournament_roles)
            if not is_committee(role)
        }
        asked |= {role.pk for role in self.seat_roles}
        return [role for role in self._tournament_roles if role.pk in asked]

    def default_roles(self, person) -> list[Role]:
        """The tournament's default roles for their decision on ``person``: none for a peer's
        when the tournament switched defaults off for people added by other volunteers."""
        return self._default_roles(self_added=self.kind(person) == PEER)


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


def notice_handlers(tournament, person) -> list:
    """The accounts that may send or skip ``person``'s rejection notice: those who approve for
    them (:meth:`Approver.sides`), as the rejection page allows."""
    return [
        user for user in candidate_users(tournament) if Approver(user, tournament).sides(person)
    ]


def notify_hold(person, decision) -> None:
    """Queue ``approval_waiting`` to each approver of the side that has to confirm ``person``'s
    held application, but not to the one whose approval (``decision``) holds it, who cannot
    confirm it."""
    tournament = person.tournament
    other = Side.INTERNATIONAL.value if person.held_side == Side.LOCAL else Side.LOCAL.value
    for user in candidate_users(tournament):
        if user.pk == decision.actor_id:
            continue
        if other in Approver(user, tournament).sides(person):
            queue(
                volunteer_mail(
                    tournament,
                    Purpose.APPROVAL_WAITING,
                    to=address(user),
                    applicant=person,
                    dedupe_key=f"approval-waiting:{decision.pk}:{user.pk}",
                )
            )


def waiting_summary(count: int, waited) -> str:
    """What the approval digest says waits: ``count`` applications, the oldest of them for
    ``waited`` (a ``timedelta``). It names nobody."""
    if count == 1:
        return f"1 application is waiting for your approval. It has waited {_span(waited)}."
    return (
        f"{count} applications are waiting for your approval. "
        f"The oldest has waited {_span(waited)}."
    )


def _span(waited) -> str:
    """``waited`` in whole days, else in whole hours: "4 days", "1 hour", "less than an hour"."""
    days, hours = waited.days, waited.seconds // 3600
    if days:
        return counted(days, "day")
    if hours:
        return counted(hours, "hour")
    return "less than an hour"


def queue_pending_digest(tournament, now) -> int:
    """Queue ``pending_approvals`` to each approver with something to decide in ``tournament``:
    a Waiting application they may approve, or a Held one they may confirm. In international
    mode that reaches both sides; peers get none. One per approver and day of the tournament.
    The mail names no applicant: it says how many wait for that approver and how long the
    oldest has (:func:`waiting_summary`), and links to the dashboard, where they decide.
    Returns how many were queued."""
    waiting, holders = waiting_applications(tournament)
    if not waiting:
        return 0
    day = timezone.localdate(now, timezone=tournament_tz(tournament)).isoformat()
    queued = 0
    for user in candidate_users(tournament):
        theirs = Approver(user, tournament).awaiting(waiting, holders, now)
        if theirs:
            oldest = min(person.applied_at or person.created_at for person in theirs)
            queued += queue(
                volunteer_mail(
                    tournament,
                    Purpose.PENDING_APPROVALS,
                    to=address(user),
                    page=DASHBOARD_PAGE,
                    waiting=waiting_summary(len(theirs), now - oldest),
                    dedupe_key=f"pending-approvals:{tournament.pk}:{user.pk}:{day}",
                )
            )
    return queued


def waiting_applications(tournament) -> tuple[list[Person], dict[int, int]]:
    """``tournament``'s Waiting and Held applications (``share_leagues``), and the account that
    holds each Held one, by person: what :meth:`Approver.awaiting` reads."""
    waiting = share_leagues(
        tournament.people.filter(status__in=(Person.Status.APPLIED, Person.Status.HELD))
        .select_related("join_link")
        .prefetch_related("join_link__roles"),
        tournament,
    )
    holders = {pk: step.actor_id for pk, step in hold_steps(waiting).items()} if waiting else {}
    return waiting, holders
