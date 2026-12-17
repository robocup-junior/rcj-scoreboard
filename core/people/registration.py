"""Cvent system registration (Shape 7): which accepted volunteers of an international tournament
need a RoboCup registration in Cvent, and how far each one is.

Only an international tournament offers it (:func:`offered`). A volunteer asks for it on the
volunteer form (``Person.registration_support``), or someone who works the cases adds them
(:func:`add`). An accepted volunteer with either needs it (:func:`needing`). The cases go
requested → sent (the Cvent file went to the slot manager: :func:`confirm_sent`) → registered
(:func:`mark_registered`, which sends the saved text "Registered in Cvent"). A case row
(``RegistrationCase``) is made the first time someone works it; until then the volunteer who
asked is requested. Switching the answer off later leaves a case that was worked in place.

The international side works the cases (:func:`works_cases`): the junior execs and the members
of an international approvers group. The LOC, organizers included, does not.
"""

from dataclasses import dataclass

from django.db.models import Prefetch, Q
from django.utils import timezone

from core.mail.models import MailTemplate
from core.mail.volunteer_texts import address, send_now, volunteer_mail
from core.people.approval_models import ApprovalGroup, ApprovalGroupMember, ApprovalMode, Side
from core.people.models import Person, RoleAssignment
from core.people.registration_models import RegistrationCase

State = RegistrationCase.State


def offered(tournament) -> bool:
    """Whether ``tournament`` has Cvent system registration: international ones only."""
    return tournament.approval_mode == ApprovalMode.INTERNATIONAL


def on_international_side(user, tournament) -> bool:
    """Whether ``user`` sits in a junior execs group or an international approvers group of
    ``tournament`` (the tournament or its pk)."""
    return (
        user.is_authenticated
        and ApprovalGroupMember.objects.filter(user=user, group__tournament=tournament)
        .filter(
            Q(group__kind=ApprovalGroup.Kind.JUNIOR_EXECS)
            | Q(group__kind=ApprovalGroup.Kind.APPROVERS, group__side=Side.INTERNATIONAL)
        )
        .exists()
    )


def works_cases(user, tournament) -> bool:
    """Whether ``user`` works ``tournament``'s cases (the page, the file and its buttons): the
    international side (:func:`on_international_side`) of an international tournament."""
    return offered(tournament) and on_international_side(user, tournament)


def case_of(person) -> RegistrationCase | None:
    try:
        return person.registration
    except RegistrationCase.DoesNotExist:
        return None


def asked_or_added(person) -> bool:
    """Whether ``person`` asked for registration help or was added to the cases."""
    return person.registration_support or case_of(person) is not None


def state_of(person) -> str:
    """Where ``person``'s registration stands: their case's state, requested without one."""
    case = case_of(person)
    return case.state if case else State.REQUESTED


def needing(tournament):
    """The accepted volunteers of ``tournament`` who need a Cvent registration, by name."""
    return (
        tournament.people.filter(status=Person.Status.APPROVED)
        .filter(Q(registration_support=True) | Q(registration__isnull=False))
        .order_by("last_name", "first_name", "pk")
    )


def symposium_people(tournament):
    """Everyone of ``tournament`` who said they will attend the RoboCup Symposium, by name,
    whether or not they asked for registration help."""
    return (
        tournament.people.filter(symposium_attending=True)
        .order_by("last_name", "first_name", "pk")
        .only("pk", "first_name", "last_name", "status")
    )


def not_asking(tournament):
    """The accepted volunteers who neither asked nor were added: those :func:`add` can add."""
    return (
        tournament.people.filter(
            status=Person.Status.APPROVED, registration_support=False, registration__isnull=True
        )
        .order_by("last_name", "first_name", "pk")
        .only("pk", "first_name", "last_name")
    )


@dataclass(frozen=True)
class CaseRow:
    person: Person
    case: RegistrationCase | None

    @property
    def state(self) -> str:
        return self.case.state if self.case else State.REQUESTED

    @property
    def state_label(self) -> str:
        return State(self.state).label

    @property
    def added_by(self):
        """Who added the volunteer without them asking; None when they asked."""
        return self.case.added_by if self.case else None

    @property
    def removable(self) -> bool:
        """An added case nobody worked yet, of someone who did not ask, can be taken off."""
        return (
            self.case is not None
            and self.case.added_by_id is not None
            and self.state == State.REQUESTED
            and not self.person.registration_support
        )


def case_rows(tournament, *, open_only: bool = False) -> list[CaseRow]:
    """One row per volunteer of :func:`needing`, with their case (and, for the Cvent file,
    their roles). ``open_only``: those not registered yet, the people the file lists."""
    people = needing(tournament).select_related(
        "user",
        "registration__added_by",
        "registration__sent_by",
        "registration__registered_by",
    )
    if open_only:
        people = people.exclude(registration__state=State.REGISTERED)
    people = people.prefetch_related(
        Prefetch(
            "assignments",
            queryset=RoleAssignment.objects.select_related("role__league").prefetch_related(
                "leagues"
            ),
        )
    )
    return [CaseRow(person, case_of(person)) for person in people]


def leagues_and_sports(person) -> tuple[set[str], set[str]]:
    """The names of the leagues ``person``'s roles are in, and the sports of those roles (needs
    the assignments prefetched as :func:`case_rows` does)."""
    leagues, sports = set(), set()
    for assignment in person.assignments.all():
        role = assignment.role
        if role.league_id:
            leagues.add(role.league.name)
        if assignment.limited:
            leagues.update(league.name for league in assignment.leagues.all())
            sports.update(league.league_type for league in assignment.leagues.all())
        if role.sport:
            sports.add(role.sport)
    return leagues, sports


def add(person, by) -> bool:
    """Add ``person`` to the cases though they did not ask. False when they are on it already."""
    if asked_or_added(person):
        return False
    RegistrationCase.objects.create(person=person, added_by=by)
    return True


def remove(person) -> bool:
    """Take an added case off again (only :attr:`CaseRow.removable` ones)."""
    if not CaseRow(person, case_of(person)).removable:
        return False
    person.registration.delete()
    return True


def confirm_sent(tournament, person_ids, by) -> int:
    """The Cvent file with ``person_ids`` (the people the downloaded file listed) went to the
    slot manager: those still requested are sent now. Returns how many changed."""
    now = timezone.now()
    changed = 0
    for person in needing(tournament).filter(pk__in=person_ids).select_related("registration"):
        case = case_of(person) or RegistrationCase(person=person)
        if case.state != State.REQUESTED:
            continue
        case.state, case.sent_at, case.sent_by = State.SENT, now, by
        case.save()
        changed += 1
    return changed


def mark_registered(person, by) -> tuple[bool, bool]:
    """``person`` is registered in Cvent: their case says so, and they get the saved text
    "Registered in Cvent" at once. Returns (whether it changed, whether the e-mail went out); a
    failed send leaves its error on the mail row and the case registered."""
    case = case_of(person) or RegistrationCase(person=person)
    if case.state == State.REGISTERED:
        return False, False
    case.state, case.registered_at, case.registered_by = State.REGISTERED, timezone.now(), by
    case.save()
    mail = volunteer_mail(
        person.tournament,
        MailTemplate.Purpose.CVENT_REGISTERED,
        to=address(person),
        applicant=person,
    )
    return True, send_now(mail)
