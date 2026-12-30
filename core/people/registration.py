"""RoboCup registration (Shape 7): how far each accepted volunteer of an international event is.

Only an international event has it (:func:`offered`), and every accepted volunteer needs it, except
those who register with their team and the local ones, from the LOC's region
(:func:`local_volunteer`): the LOC registers those itself, outside the scoreboard. Everyone else
registers in Cvent, which only the organizers handle (:func:`works_cases`):

- the Cvent file lists those not registered yet, without a problem; once it is recorded as uploaded
  they are *In Cvent* and get the mail "Register in Cvent" (:func:`confirm_sent`);
- the list of who registered, exported from Cvent, is read back and matched
  (:func:`read_registered`): who matches is *Registered* and gets one mail; whose name or address
  differs is a *Problem*, which an organizer settles;
- a reminder goes out before the deadline (:func:`remind_due`). After it nothing happens by itself:
  an organizer gives more time (:func:`give_time`) or withdraws the volunteer.

A row (``RegistrationCase``) is made the first time someone works it: until then the volunteer has
not started.
"""

import csv
import io
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta
from functools import partial

from django.db import transaction
from django.db.models import Prefetch
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext

from core.concurrency import token_for
from core.mail.models import MailTemplate, OutboundEmail
from core.mail.volunteer_texts import address, claim, queue, send_claimed, volunteer_mail
from core.models.hours import tournament_tz
from core.people.approval_models import ApprovalMode
from core.people.approvers import host_regions, is_exec
from core.people.models import Person, RoleAssignment
from core.people.registration_models import RegistrationCase
from core.people.visa_models import VisaLettersBy
from core.roles import Sport

State = RegistrationCase.State
Purpose = MailTemplate.Purpose
#: What a "Registered" e-mail that did not go out ends as.
NOT_SENT = (OutboundEmail.Status.ERROR, OutboundEmail.Status.DROPPED)


def offered(tournament) -> bool:
    """Whether ``tournament`` has RoboCup registration: international events only."""
    return tournament.approval_mode == ApprovalMode.INTERNATIONAL


def works_cases(staff, tournament) -> bool:
    """Whether the caller handles Cvent: the organizers and the admins above them."""
    return offered(tournament) and is_exec(staff)


def local_volunteer(person) -> bool:
    """Whether ``person`` lives in the LOC's region. The regions are read once per tournament
    object, for a caller with many people."""
    if not person.region:
        return False
    tournament = person.tournament
    if not hasattr(tournament, "_local_regions"):
        tournament._local_regions = host_regions(tournament)
    return person.region in tournament._local_regions


def case_of(person) -> RegistrationCase | None:
    try:
        return person.registration
    except RegistrationCase.DoesNotExist:
        return None


def cvent_sends(tournament) -> bool:
    """Whether ``tournament`` offers visa letters and Cvent sends them, not its organizers."""
    return (
        tournament.visa_letters_offered
        and offered(tournament)
        and tournament.visa_letters_by == VisaLettersBy.CVENT
    )


def asks_cvent_for_letter(person) -> bool:
    """Whether ``person`` asked for a visa letter that Cvent sends."""
    return person.visa_letter and cvent_sends(person.tournament)


def letter_waits(person) -> bool:
    """Whether no file recorded as sent has told Cvent yet that ``person`` asked for a letter."""
    case = case_of(person)
    return asks_cvent_for_letter(person) and not (case and case.letter_passed_on)


def state_of(person) -> str:
    """Where ``person``'s registration stands. A local volunteer needs none here, even with a case
    from before they counted as local."""
    case = case_of(person)
    if case is not None and case.state == State.REGISTERED:
        return case.state
    if local_volunteer(person):
        return State.NOT_NEEDED
    if case is not None and case.state != State.REQUESTED:
        return case.state
    return State.NOT_NEEDED if person.travelling_with_team else State.REQUESTED


def registers_with_team(person) -> bool:
    """Whether ``person`` needs no registration of their own because they come with a team, as they
    said themselves: nobody here checked that the team registered them."""
    return person.travelling_with_team and state_of(person) == State.NOT_NEEDED


def asks_team_for_letter(person) -> bool:
    """Whether ``person`` wants a visa letter from Cvent, which knows them only by their team."""
    return asks_cvent_for_letter(person) and registers_with_team(person)


def settled(person) -> bool:
    """Whether nothing is left to do: registered, or not needed."""
    return state_of(person) in (State.REGISTERED, State.NOT_NEEDED)


def due_on(person):
    """The day ``person`` registers by: their own when they got more time, else the event's."""
    case = case_of(person)
    return (case and case.due_on) or person.tournament.cvent_due_on


def needing(tournament):
    """The accepted volunteers of ``tournament``, by name."""
    return tournament.people.filter(status=Person.Status.APPROVED).order_by(
        "last_name", "first_name", "pk"
    )


def symposium_people(tournament):
    """The accepted volunteers of ``tournament`` who said they will attend the RoboCup Symposium,
    by name."""
    return (
        needing(tournament)
        .filter(symposium_attending=True)
        .only("pk", "first_name", "last_name", "status")
    )


@dataclass(frozen=True)
class CaseRow:
    person: Person
    case: RegistrationCase | None
    today: object = None

    @property
    def state(self) -> str:
        return state_of(self.person)

    @property
    def label(self) -> str:
        return State(self.state).label

    @property
    def mismatch(self) -> dict | None:
        """What Cvent has instead of our name or address, next to ours, while that is the problem
        (:func:`read_registered` words it)."""
        if self.state != State.PROBLEM or self.case is None:
            return None
        head, _colon, theirs = self.case.problem.partition(": ")
        if not theirs or not head.startswith("Cvent has another"):
            return None
        if head.endswith("name"):
            return {"what": "Name", "ours": self.person.full_name, "cvent": theirs}
        return {"what": "Email", "ours": address(self.person), "cvent": theirs}

    @property
    def letter_waits(self) -> bool:
        return letter_waits(self.person)

    @property
    def asks_team_for_letter(self) -> bool:
        return asks_team_for_letter(self.person)

    @property
    def token(self) -> str:
        return case_token(self.case)

    @property
    def settled(self) -> bool:
        return settled(self.person)

    @property
    def in_file(self) -> bool:
        """Whether the next Cvent file lists them: who is not registered yet, and who asked for a
        visa letter Cvent has not heard of. Nobody with a problem, until an organizer settles it."""
        if self.state in (State.NOT_NEEDED, State.PROBLEM):
            return False
        return self.state != State.REGISTERED or self.letter_waits

    @property
    def due_on(self):
        return due_on(self.person)

    @property
    def overdue(self) -> bool:
        due = self.due_on
        return not self.settled and due is not None and self.today is not None and self.today > due


def case_token(case) -> str:
    """What a page shows of ``case``, for the stale-page check; also when nobody worked it yet."""
    return token_for(case) if case else "new"


def today_at(tournament):
    return timezone.localdate(timezone=tournament_tz(tournament))


def case_rows(tournament, *, open_only: bool = False) -> list[CaseRow]:
    """One row per accepted volunteer but the local ones, with their case and roles. ``open_only``: those the Cvent
    file lists."""
    people = (
        needing(tournament)
        .select_related("user", "registration", "group_league")
        .prefetch_related(
            Prefetch(
                "assignments",
                queryset=RoleAssignment.objects.select_related("role__league"),
            )
        )
    )
    today = today_at(tournament)
    rows = []
    for person in people:
        person.tournament = tournament
        if not local_volunteer(person):
            rows.append(CaseRow(person, case_of(person), today))
    return [row for row in rows if row.in_file] if open_only else rows


def leagues_and_sports(person) -> tuple[set[str], set[str]]:
    """The names of the leagues ``person`` works in, and their sports: their group, else what
    their roles say (needs the assignments prefetched as :func:`case_rows` does)."""
    if person.group_league_id:
        return {person.group_league.name}, {person.group_league.league_type}
    leagues, sports = set(), set()
    for assignment in person.assignments.all():
        role = assignment.role
        if role.league_id:
            leagues.add(role.league.name)
        if role.decided_by_sport:
            sports.add(role.decided_by_sport)
    return leagues, sports


def leagues_of(person) -> dict[str, str]:
    """``{key: name}`` of what ``person`` works in, as short as the leagues are called here: their
    group, else the leagues of their roles, else those roles' sports."""
    if person.group_league_id:
        return {str(person.group_league_id): person.group_league.name}
    if person.general_volunteer:
        return {}
    roles = [assignment.role for assignment in person.assignments.all()]
    leagues = {str(role.league_id): role.league.name for role in roles if role.league_id}
    sports = {role.decided_by_sport for role in roles if role.decided_by_sport}
    return leagues or {sport: Sport(sport).label for sport in sorted(sports)}


def day_words(day) -> str:
    return date_format(day, "DATE_FORMAT")


def _mail(person, purpose, *, dedupe_key=None, **fill) -> OutboundEmail:
    return volunteer_mail(
        person.tournament, purpose, reader=person, applicant=person, dedupe_key=dedupe_key, **fill
    )


def confirm_sent(tournament, person_ids, letter_ids, by) -> int:
    """The Cvent file with ``person_ids`` (the people the downloaded file listed) was uploaded:
    those who had not started are in Cvent now and get the mail "Register in Cvent", while a problem
    found since stays one; Cvent knows that ``letter_ids`` asked for a visa letter and that the
    others did not. Returns how many changed."""
    now = timezone.now()
    changed = 0
    for person in needing(tournament).filter(pk__in=person_ids).select_related("registration"):
        person.tournament = tournament
        case = case_of(person) or RegistrationCase(person=person)
        starts = case.state == State.REQUESTED
        letter = person.pk in letter_ids
        if not starts and letter == case.letter_passed_on:
            continue
        if starts:
            case.state, case.sent_at, case.sent_by = State.SENT, now, by
            case.reminded_at = now if due_on(person) else None  # this mail names the day too
        case.letter_passed_on = letter
        case.save()
        changed += 1
        if starts:
            queue(
                _mail(
                    person,
                    Purpose.CVENT_INVITED,
                    due_date=partial(_register_by, due_on(person)),
                    letter_note=partial(_cvent_letter_note, person),
                )
            )
    return changed


def _register_by(day) -> str:
    return gettext("Please register by %(day)s.") % {"day": day_words(day)} if day else ""


def _cvent_letter_note(person) -> str:
    if not asks_cvent_for_letter(person):
        return ""
    return gettext("You asked for a visa invitation letter. Cvent sends it once you registered.")


def _case_for_update(person) -> RegistrationCase:
    """``person``'s case, read again under a lock on their row, or a new one."""
    Person.objects.select_for_update(no_key=True).get(pk=person.pk)
    case = RegistrationCase.objects.filter(person=person).first()
    return case or RegistrationCase(person=person)


def mark_registered(person, by, then: Callable[[bool], None]) -> bool:
    """``person`` is registered: their case says so, and they get the saved text "Registered",
    unless it went to them before (an organizer took a registration back and records it again).
    False when they were registered already.

    The person's row is locked and their case read again first, so of two clicks (or two
    people) at once only one registers and sends. The e-mail goes out once the transaction
    commits (:func:`_send_on_commit`); ``then`` is told whether it did. A failed send leaves its
    error on the mail row and the case registered: :func:`resend_registered` sends it again."""
    with transaction.atomic():
        case = _case_for_update(person)
        if case.state == State.REGISTERED:
            return False
        case.state, case.registered_at, case.registered_by = State.REGISTERED, timezone.now(), by
        case.problem = ""
        case.save()
        if mail_failed(person):
            _send_on_commit(person, then)
        else:
            transaction.on_commit(partial(then, True))
    return True


def set_state(person, state, by, *, problem="") -> None:
    """An organizer sets ``person``'s registration by hand: back to not started, not needed, or
    a problem with what it is. No mail goes out."""
    with transaction.atomic():
        case = _case_for_update(person)
        case.state, case.problem = state, problem[:300]
        if state != State.REGISTERED:
            case.registered_at = case.registered_by = None
        case.save()


def give_time(person, day) -> None:
    """``person`` may register until ``day``; the reminder can go out again."""
    with transaction.atomic():
        case = _case_for_update(person)
        case.due_on, case.reminded_at = day, None
        case.save()


def resend_registered(person, then: Callable[[bool], None]) -> bool:
    """Send "Registered" again to registered ``person`` whose last one did not go out
    (:func:`mail_failed`), under the lock :func:`mark_registered` takes. False when they are not
    registered, or their e-mail went out or is on its way: of two clicks only one sends."""
    with transaction.atomic():
        case = _case_for_update(person)
        if case.state != State.REGISTERED or not mail_failed(person):
            return False
        _send_on_commit(person, then)
    return True


def _send_on_commit(person, then) -> None:
    """Save ``person``'s "Registered" e-mail claimed in this transaction, so it lands with the
    case and a click that waited for the lock sees it, and send it once the transaction commits,
    so the send holds no lock. ``then`` is told whether it went out."""

    def letter_note() -> str:
        if not (person.visa_letter and person.tournament.visa_letters_offered):
            return ""
        if asks_cvent_for_letter(person):
            return gettext("You asked for a visa invitation letter. Cvent sends it by email.")
        return gettext("We will write to you again when your visa invitation letter is ready.")

    mail = _mail(
        person,
        Purpose.CVENT_REGISTERED,
        news=lambda: gettext("You are registered for"),
        registered_note=lambda: (
            gettext("You are now registered for %(tournament)s.")
            % {"tournament": person.tournament.name}
        ),
        letter_note=letter_note,
    )
    claimed = claim(mail)
    transaction.on_commit(lambda: then(claimed and send_claimed(mail)))


# --- reminders --------------------------------------------------------------------------------


def _remind(person, now, *, by_hand: bool) -> bool:
    """Queue the reminder to ``person``, who is in Cvent and has not registered; once a day by
    hand, once per deadline otherwise."""
    case, due = case_of(person), due_on(person)
    if case is None or case.state != State.SENT or due is None:
        return False
    day = timezone.localdate(now, timezone=tournament_tz(person.tournament))
    key = f"registration-reminder:{person.pk}:{day if by_hand else due}"
    mail = _mail(
        person,
        Purpose.REGISTRATION_REMINDER,
        dedupe_key=key,
        due_date=partial(day_words, due),
    )
    if not queue(mail):
        return False
    case.reminded_at = now
    case.save(update_fields=["reminded_at", "updated_at"])
    return True


def _day(tournament, moment):
    return timezone.localdate(moment, timezone=tournament_tz(tournament))


def remind_due(tournament, now) -> int:
    """Queue the reminder for everyone in Cvent whose deadline is within the event's reminder
    days. Nothing without a deadline or reminder days. Returns how many were queued."""
    days = tournament.registration_reminder_days
    if days is None or not offered(tournament):
        return 0
    today = timezone.localdate(now, timezone=tournament_tz(tournament))
    queued = 0
    for row in case_rows(tournament):
        due = row.due_on
        if row.case is None or due is None or not due - timedelta(days=days) <= today <= due:
            continue
        # One in these days is the reminder of this deadline; an earlier one was of another.
        last = row.case.reminded_at
        if last is None or _day(tournament, last) < due - timedelta(days=days):
            queued += _remind(row.person, now, by_hand=False)
    return queued


def remind(tournament, people=None) -> int:
    """Queue the reminder now, to everyone in Cvent who has not registered, or to ``people``."""
    people = [row.person for row in case_rows(tournament)] if people is None else people
    now = timezone.now()
    return sum(_remind(person, now, by_hand=True) for person in people)


# --- the list from Cvent ----------------------------------------------------------------------

#: The headers that hold each value, compared without case and spaces.
_COLUMNS = {
    "email": ("emailaddress", "email", "e-mail", "e-mailaddress"),
    "first": ("firstname", "givenname"),
    "last": ("lastname", "surname", "familyname"),
    "name": ("fullname", "name"),
    "status": ("registrationstatus", "inviteestatus", "invitationresponse", "status"),
}
#: The statuses of someone who has registered. Everyone else is left as they are: a mail that
#: says "You are registered" must not go to someone who is not.
_REGISTERED = ("accepted", "registered", "confirmed", "attending", "attended", "yes")


@dataclass
class Imported:
    """What :func:`read_registered` did."""

    registered: list = field(default_factory=list)
    already: int = 0
    problems: list = field(default_factory=list)
    unknown: list = field(default_factory=list)
    #: The other statuses in the list, with how many rows have each.
    left: Counter = field(default_factory=Counter)


class NotReadable(Exception):
    """The uploaded file is not a list this can read; the message says why."""


def _table(content: bytes) -> list[dict]:
    try:
        text = content.decode("utf-8-sig")
        if "\x00" in text:
            raise csv.Error("a NUL character")
        first = (text.splitlines() or [""])[0]
        delimiter = max(",;\t", key=first.count)
        lines = list(csv.reader(io.StringIO(text, newline=""), delimiter=delimiter))
    except (UnicodeDecodeError, csv.Error) as exc:
        raise NotReadable("Save the list from Cvent as a CSV file (UTF-8).") from exc
    if not lines:
        raise NotReadable("The file is empty.")
    heads = ["".join(cell.split()).casefold() for cell in lines[0]]
    at = {
        key: next((heads.index(name) for name in names if name in heads), None)
        for key, names in _COLUMNS.items()
    }
    if at["email"] is None:
        raise NotReadable("The file needs a column Email Address.")
    if at["status"] is None and any("status" in head for head in heads):
        raise NotReadable("Name the column with the status Registration Status.")
    return [
        {key: (line[i].strip() if i is not None and i < len(line) else "") for key, i in at.items()}
        for line in lines[1:]
        if any(cell.strip() for cell in line)
    ]


def _name(text: str) -> str:
    return " ".join(text.split()).casefold()


def read_registered(tournament, content: bytes, by, then: Callable[[bool], None]) -> Imported:
    """Read the list of who registered, exported from Cvent, and move the cases: matched by
    e-mail address and name, a volunteer is registered; matched by only one of the two they are a
    problem for an organizer to check. A row that matches nobody here is only named in the
    result. The caller holds the tournament lock."""
    done = Imported()
    people = [row.person for row in case_rows(tournament)]
    by_email = {address(person).casefold(): person for person in people if address(person)}
    by_name: dict[str, list] = {}
    for person in people:
        by_name.setdefault(_name(person.full_name), []).append(person)
    seen = set()
    for row in _table(content):
        if row["status"] and row["status"].casefold() not in _REGISTERED:
            done.left[row["status"]] += 1
            continue
        full = row["name"] or f"{row['first']} {row['last']}".strip()
        person = by_email.get(row["email"].casefold())
        problem = ""
        if person is None:
            same = by_name.get(_name(full), []) if full else []
            if len(same) != 1:
                done.unknown.append(f"{full} ({row['email']})" if full else row["email"])
                continue
            person = same[0]
            problem = f"Cvent has another email address: {row['email']}"
        elif full and _name(full) != _name(person.full_name):
            problem = f"Cvent has another name: {full}"
        if person.pk in seen:
            continue  # a second row of theirs never undoes the first
        if state_of(person) == State.REGISTERED:
            done.already += 1
        elif problem:
            set_state(person, State.PROBLEM, by, problem=problem)
            done.problems.append(person)
        elif mark_registered(person, by, then):
            done.registered.append(person)
            seen.add(person.pk)
    return done


# --- the "Registered" mail --------------------------------------------------------------------


def _registered_mails(tournament):
    # The mail about a visa letter is the same text (core.people.visa_letters).
    return OutboundEmail.objects.filter(
        tournament=tournament,
        kind=OutboundEmail.Kind.VOLUNTEER,
        types__has_tag=Purpose.CVENT_REGISTERED,
    ).exclude(types__has_tag=Purpose.VISA_LETTER)


def _failed(status) -> bool:
    """Whether the last "Registered" e-mail to an address, of ``status`` (None: there is none),
    did not go out: it failed, was dropped, or none went to the address."""
    return status is None or status in NOT_SENT


def mail_failed(person) -> bool:
    """Whether ``person``'s last "Registered" e-mail did not go out (:func:`_failed`)."""
    status = (
        _registered_mails(person.tournament)
        .filter(to_email=address(person))
        .order_by("-created_at", "-id")
        .values_list("status", flat=True)
        .first()
    )
    return _failed(status)


def unsent(tournament, rows) -> set[int]:
    """The pks of the registered people of ``rows`` (:func:`case_rows`) whose last "Registered"
    e-mail did not go out (:func:`mail_failed`), in one query."""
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
