"""Cvent system registration (Shape 7): which accepted volunteers of an international tournament
need a RoboCup registration in Cvent, and how far each one is.

Only an international tournament offers it (:func:`offered`). A volunteer asks for it on the
volunteer form (``Person.registration_support``), or someone who works the cases adds them
(:func:`add`). Where Cvent sends the visa letters (``Tournament.visa_letters_by``), asking for a
visa letter asks for it too. An accepted volunteer with any of these needs it (:func:`needing`).
The cases go requested → sent (the Cvent file went to the slot manager: :func:`confirm_sent`) → registered
(:func:`mark_registered`, which sends the saved text "Registered in Cvent"; when that e-mail did
not go out, :func:`resend_registered` sends it again). A case row (``RegistrationCase``) is made
the first time someone works it; until then the volunteer who asked is requested. Switching the
answer off later leaves a case that was worked in place.

The international side works the cases (:func:`works_cases`): the junior execs and the members
of an international approvers group. The LOC, organizers included, does not.
"""

from collections.abc import Callable
from dataclasses import dataclass

from django.db import transaction
from django.db.models import Prefetch, Q
from django.utils import timezone

from core.mail.models import MailTemplate, OutboundEmail
from core.mail.volunteer_texts import address, claim, send_claimed, volunteer_mail
from core.people.approval_models import ApprovalGroup, ApprovalGroupMember, ApprovalMode, Side
from core.people.models import Person, RoleAssignment
from core.people.registration_models import RegistrationCase
from core.people.visa_models import VisaLettersBy

State = RegistrationCase.State
#: What a "Registered in Cvent" e-mail that did not go out ends as.
NOT_SENT = (OutboundEmail.Status.ERROR, OutboundEmail.Status.DROPPED)


def offered(tournament) -> bool:
    """Whether ``tournament`` has Cvent system registration: international ones only."""
    return tournament.approval_mode == ApprovalMode.INTERNATIONAL


def _international_memberships(user, tournament):
    return ApprovalGroupMember.objects.filter(user=user, group__tournament=tournament).filter(
        Q(group__kind=ApprovalGroup.Kind.JUNIOR_EXECS)
        | Q(group__kind=ApprovalGroup.Kind.APPROVERS, group__side=Side.INTERNATIONAL)
    )


def on_international_side(user, tournament) -> bool:
    """Whether ``user`` sits in a junior execs group or an international approvers group of
    ``tournament`` (the tournament or its pk)."""
    return user.is_authenticated and _international_memberships(user, tournament).exists()


def international_seats(user, tournament) -> frozenset[str]:
    """The kinds (``ApprovalGroup.Kind``) of the groups through which ``user`` is on
    ``tournament``'s international side (:func:`on_international_side`: empty when not), in one
    query. The sidebar asks this once for both of its questions: whether ``user`` is a junior
    exec (who opens Roles) and whether they work the cases."""
    if not user.is_authenticated:
        return frozenset()
    return frozenset(
        _international_memberships(user, tournament).values_list("group__kind", flat=True)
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


def asked(person) -> bool:
    """Whether ``person`` asked for registration help, or for a visa letter that Cvent sends."""
    return person.registration_support or asks_cvent_for_letter(person)


def asks_cvent_for_letter(person) -> bool:
    """Whether ``person`` asked for a visa letter that Cvent sends."""
    return person.visa_letter and person.tournament.visa_letters_by == VisaLettersBy.CVENT


def letter_waits(person) -> bool:
    """Whether no file recorded as sent has told Cvent yet that ``person`` asked for a letter."""
    case = case_of(person)
    return asks_cvent_for_letter(person) and not (case and case.letter_passed_on)


def _asked(tournament) -> Q:
    """:func:`asked` as a query over the people of ``tournament``."""
    if tournament.visa_letters_by == VisaLettersBy.CVENT:
        return Q(registration_support=True) | Q(visa_letter=True)
    return Q(registration_support=True)


def asked_or_added(person) -> bool:
    """Whether ``person`` asked (:func:`asked`) or was added to the cases."""
    return asked(person) or case_of(person) is not None


def state_of(person) -> str:
    """Where ``person``'s registration stands: their case's state, requested without one."""
    case = case_of(person)
    return case.state if case else State.REQUESTED


def needing(tournament):
    """The accepted volunteers of ``tournament`` who need a Cvent registration, by name."""
    return (
        tournament.people.filter(status=Person.Status.APPROVED)
        .filter(_asked(tournament) | Q(registration__isnull=False))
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
        tournament.people.filter(status=Person.Status.APPROVED, registration__isnull=True)
        .exclude(_asked(tournament))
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
    def added_by(self):
        """Who added the volunteer without them asking; None when they asked."""
        return self.case.added_by if self.case else None

    @property
    def asked(self) -> bool:
        return asked(self.person)

    @property
    def letter_waits(self) -> bool:
        return letter_waits(self.person)

    @property
    def in_file(self) -> bool:
        """Whether the next Cvent file lists them: ``case_rows(open_only=True)``."""
        return self.state != State.REGISTERED or self.letter_waits

    @property
    def removable(self) -> bool:
        """An added case nobody worked yet, of someone who did not ask, can be taken off."""
        return self.case is not None and self.state == State.REQUESTED and not self.asked


def case_rows(tournament, *, open_only: bool = False) -> list[CaseRow]:
    """One row per volunteer of :func:`needing`, with their case (and, for the Cvent file,
    their roles). ``open_only``: the people the file lists, which are those not registered yet and
    those registered whose request for a visa letter Cvent has not heard of (:func:`letter_waits`)."""
    people = needing(tournament).select_related("user", "registration__added_by")
    if open_only:
        listed = ~Q(registration__state=State.REGISTERED)
        if tournament.visa_letters_by == VisaLettersBy.CVENT:
            listed |= Q(visa_letter=True, registration__letter_passed_on=False)
        people = people.filter(listed)
    people = people.prefetch_related(
        Prefetch(
            "assignments",
            queryset=RoleAssignment.objects.select_related("role__league"),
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
        if role.decided_by_sport:
            sports.add(role.decided_by_sport)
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


def confirm_sent(tournament, person_ids, letter_ids, by) -> int:
    """The Cvent file with ``person_ids`` (the people the downloaded file listed) went to the
    slot manager: those still requested are sent now, and Cvent knows that ``letter_ids`` asked for
    a visa letter and that the others did not. ``letter_ids`` is None for a file from before the
    letters column: what Cvent knows about letters stays. Returns how many changed."""
    now = timezone.now()
    changed = 0
    for person in needing(tournament).filter(pk__in=person_ids).select_related("registration"):
        case = case_of(person) or RegistrationCase(person=person)
        requested = case.state == State.REQUESTED
        letter = case.letter_passed_on if letter_ids is None else person.pk in letter_ids
        if not requested and letter == case.letter_passed_on:
            continue
        if requested:
            case.state, case.sent_at, case.sent_by = State.SENT, now, by
        case.letter_passed_on = letter
        case.save()
        changed += 1
    return changed


def mark_registered(person, by, then: Callable[[bool], None]) -> bool:
    """``person`` is registered in Cvent: their case says so, and they get the saved text
    "Registered in Cvent". False when they were registered already.

    The person's row is locked and their case read again first, so of two clicks (or two
    people) at once only one registers and sends. The e-mail goes out once the transaction
    commits (:func:`_send_on_commit`); ``then`` is told whether it did. A failed send leaves its
    error on the mail row and the case registered: :func:`resend_registered` sends it again."""
    with transaction.atomic():
        Person.objects.select_for_update(no_key=True).get(pk=person.pk)
        case = RegistrationCase.objects.filter(person=person).first()
        case = case or RegistrationCase(person=person)
        if case.state == State.REGISTERED:
            return False
        case.state, case.registered_at, case.registered_by = State.REGISTERED, timezone.now(), by
        case.save()
        _send_on_commit(person, then)
    return True


def resend_registered(person, then: Callable[[bool], None]) -> bool:
    """Send "Registered in Cvent" again to registered ``person`` whose last one did not go out
    (:func:`mail_failed`), under the lock :func:`mark_registered` takes. False when they are not
    registered, or their e-mail went out or is on its way: of two clicks only one sends."""
    with transaction.atomic():
        Person.objects.select_for_update(no_key=True).get(pk=person.pk)
        registered = RegistrationCase.objects.filter(person=person, state=State.REGISTERED)
        if not registered.exists() or not mail_failed(person):
            return False
        _send_on_commit(person, then)
    return True


def _send_on_commit(person, then) -> None:
    """Save ``person``'s "Registered in Cvent" e-mail claimed in this transaction, so it lands
    with the case and a click that waited for the lock sees it, and send it once the
    transaction commits, so the send holds no lock. ``then`` is told whether it went out."""
    mail = volunteer_mail(
        person.tournament,
        MailTemplate.Purpose.CVENT_REGISTERED,
        reader=person,
        applicant=person,
    )
    claimed = claim(mail)
    transaction.on_commit(lambda: then(claimed and send_claimed(mail)))


def _registered_mails(tournament):
    return OutboundEmail.objects.filter(
        tournament=tournament,
        kind=OutboundEmail.Kind.VOLUNTEER,
        types__has_tag=MailTemplate.Purpose.CVENT_REGISTERED,
    )


def _failed(status) -> bool:
    """Whether the last "Registered in Cvent" e-mail to an address, of ``status`` (None: there
    is none), did not go out: it failed, was dropped, or none went to the address."""
    return status is None or status in NOT_SENT


def mail_failed(person) -> bool:
    """Whether ``person``'s last "Registered in Cvent" e-mail did not go out (:func:`_failed`).
    The mail is matched by their address: a mail row names no person."""
    status = (
        _registered_mails(person.tournament)
        .filter(to_email=address(person))
        .order_by("-created_at", "-id")
        .values_list("status", flat=True)
        .first()
    )
    return _failed(status)


def unsent(tournament, rows) -> set[int]:
    """The pks of the registered people of ``rows`` (:func:`case_rows`) whose last "Registered
    in Cvent" e-mail did not go out (:func:`mail_failed`), in one query."""
    registered = {
        address(row.person): row.person.pk for row in rows if row.state == State.REGISTERED
    }
    if not registered:
        return set()
    last = dict(
        _registered_mails(tournament)
        .filter(to_email__in=registered)
        .order_by("created_at", "id")
        .values_list("to_email", "status")
    )
    return {pk for to, pk in registered.items() if _failed(last.get(to))}
