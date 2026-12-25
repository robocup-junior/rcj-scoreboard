"""Accommodation: who may ask for a bed, for which nights, and their request with its proof.

An accepted volunteer asks for a bed on the nights they need one. The nights offered are those
of the days volunteers can help (``availability_days``), each shown between the day it starts
on and the next (``Thu 8 - Fri 9``); the ones first ticked are the nights of the days they said
they can help. They show they travel to the tournament with files, a link or both; a missing
proof only warns. A confirmer can give other nights than those asked (``confirmed_nights``).

The bed confirmers are those who manage all volunteers and, while the tournament offers beds,
the members of its approver groups. Each confirms for a side (:func:`confirm_side`). The beds are
counted in ``core.people.accommodation_beds`` and the decisions made in
``core.people.accommodation_decisions``.

A volunteer who changes their nights or times after a decision asks again; one whose request was
sent back asks again with their next save. Proof of travel never changes the state.

The proof is deleted with the request (the volunteer unticks "I need a bed", or the application
is deleted) and, for everyone, when the tournament is archived with the site switch
``archive_deletes_data`` on or later through "Delete kept data" (:func:`delete_proofs`).
"""

import datetime
from dataclasses import dataclass

from django.db.models import Q

from core.calendar.hours import availability_days, day_label
from core.concurrency import snapshot_token
from core.people.accommodation_models import AccommodationRequest, ProofFile
from core.people.approval_models import ApprovalMode, Side
from core.people.approvers import group_sides
from core.people.models import Person
from core.roles import Cap

State = AccommodationRequest.State

#: A volunteer's proof of travel: at most this many files, each at most this large.
MAX_FILES = 10
MAX_FILE_MB = 50
MAX_FILE_BYTES = MAX_FILE_MB * 1024 * 1024
#: The states that take a bed on the confirmed nights, frozen in the request's block.
CONFIRMED_STATES = frozenset(
    {State.CONFIRMED_INTERNATIONAL, State.CONFIRMED_LOCAL, State.CONFIRMED}
)


# --- who --------------------------------------------------------------------------------------


def confirm_side(user, tournament, staff) -> str | None:
    """The side ``user`` confirms beds for in ``tournament`` (``Side.LOCAL`` is the LOC), None
    when they confirm none. Those who manage all volunteers are the LOC; an approver group's
    member takes the group's side while the tournament offers beds (the LOC when in both). In
    regular approval everyone is the LOC."""
    if not user.is_authenticated:
        return None
    if Cap.TOURNAMENT_VOLUNTEERS_MANAGE in staff.caps():
        return Side.LOCAL
    if not tournament.accommodation_enabled:
        return None
    sides = group_sides(user, tournament)
    if not sides:
        return None
    if tournament.approval_mode == ApprovalMode.REGULAR or Side.LOCAL in sides:
        return Side.LOCAL
    return Side.INTERNATIONAL


def may_ask(person) -> bool:
    """Whether ``person`` may ask for a bed: an accepted volunteer of a tournament that offers
    beds."""
    return (
        person is not None
        and person.status == Person.Status.APPROVED
        and person.tournament.accommodation_enabled
    )


def request_of(person) -> AccommodationRequest | None:
    """``person``'s request for a bed, None before they asked."""
    try:
        return person.accommodation
    except AccommodationRequest.DoesNotExist:
        return None


def has_proof(request) -> bool:
    """Whether ``request`` shows the volunteer travels: a link or a file."""
    return bool(request.proof_link) or bool(request.files.all())


# --- nights -----------------------------------------------------------------------------------


_ONE_DAY = datetime.timedelta(days=1)


@dataclass(frozen=True)
class Night:
    """The night that starts on ``day``, shown between that day and the next."""

    day: datetime.date

    @property
    def key(self) -> str:
        return self.day.isoformat()

    @property
    def label(self) -> str:
        """``Thu 8 - Fri 9 Apr``."""
        return _span(self.day, self.day + _ONE_DAY, long=True)

    @property
    def short(self) -> str:
        """``Thu 8 - Fri 9``."""
        return _span(self.day, self.day + _ONE_DAY)


def _span(first, last, *, long=False) -> str:
    """``Thu 8 - Sat 10`` (with an en dash): from the evening of ``first`` to the morning of
    ``last``. ``long`` adds the month: ``Thu 8 - Sat 10 Apr``, ``Thu 30 Apr - Fri 1 May``."""
    if not long:
        return f"{first:%a} {first.day} \u2013 {last:%a} {last.day}"
    same_month = (first.year, first.month) == (last.year, last.month)
    start = f"{first:%a} {first.day}" if same_month else day_label(first)
    return f"{start} \u2013 {day_label(last)}"


def night_label(key) -> str:
    """``Thu 8 - Fri 9 Apr``: the night that starts on the ISO date ``key``."""
    return Night(datetime.date.fromisoformat(key)).label


def offered_nights(tournament) -> list[Night]:
    """The nights a volunteer can ask a bed for: the night of each day volunteers can help."""
    return [Night(day) for day in availability_days(tournament)]


def prefilled_nights(person) -> list[str]:
    """The nights first ticked for ``person``: the night of each day they can help."""
    from core.people.availability import day_picks

    offered = {night.key for night in offered_nights(person.tournament)}
    return sorted(key for key in (day.isoformat() for day in day_picks(person)) if key in offered)


def held(request) -> tuple[int | None, list[str]] | None:
    """The block and the nights ``request`` takes beds on once a side confirmed it: a change
    waiting for the international side from the moment the LOC saved it, else the confirmed
    ones. None while it takes no bed."""
    if request.state not in CONFIRMED_STATES:
        return None
    if request.changed_at is not None:
        return request.change_block_id, request.change_nights
    return request.block_id, request.confirmed_nights


def current_nights(request) -> list[str]:
    """The nights ``request`` is about: those it takes beds on once a side confirmed, else the
    asked."""
    taking = held(request)
    return request.nights if taking is None else taking[1]


def night_words(keys, *, long=False) -> str:
    """The nights ``keys`` as stays, each from its first evening to its last morning:
    ``Thu 8 - Sat 10 and Sun 11 - Mon 12``; ``long`` adds the months."""
    stays: list[list[datetime.date]] = []
    for day in sorted(datetime.date.fromisoformat(key) for key in keys):
        if stays and stays[-1][1] == day:
            stays[-1][1] = day + _ONE_DAY
        else:
            stays.append([day, day + _ONE_DAY])
    return joined([_span(first, last, long=long) for first, last in stays])


def nights_count(keys) -> str:
    """``3 nights: Thu 8 - Sat 10 Apr and Sun 11 - Mon 12 Apr``."""
    return f"{len(keys)} night{'s' * (len(keys) != 1)}: {night_words(keys, long=True)}"


def joined(words) -> str:
    """``A, B and C``."""
    if len(words) < 2:
        return "".join(words)
    return f"{', '.join(words[:-1])} and {words[-1]}"


def clear_decision(request) -> None:
    """Take back what the confirmers decided on ``request``, a waiting change too. Unsaved."""
    request.international_by = request.international_at = None
    request.decided_by = request.decided_at = None
    request.block = None
    request.confirmed_nights = []
    request.decision_note = ""
    drop_change(request)


def drop_change(request) -> None:
    """Take back the change waiting on ``request``. Unsaved."""
    request.change_nights, request.change_block, request.change_note = [], None, ""
    request.changed_by = request.changed_at = None


# --- the volunteer ----------------------------------------------------------------------------


def request_token(person) -> str:
    """The token of what ``person``'s own page shows (``core.concurrency``): what they asked for,
    their proof and the decision. A change waiting on a confirmed bed is not shown there, so it is
    no part of it."""
    request = request_of(person)
    if request is None:
        return snapshot_token(person, None)
    return snapshot_token(
        request,
        [
            request.nights,
            request.note,
            request.arrival_at,
            request.departure_at,
            request.proof_link,
            request.proof_note,
            sorted(file.pk for file in request.files.all()),
            request.state,
            request.decision_note,
            request.confirmed_nights if request.state == State.CONFIRMED else [],
        ],
    )


def save_request(
    person, *, nights, note, arrival_at, departure_at, proof_link, proof_note, uploads, remove
) -> tuple[AccommodationRequest, bool]:
    """Save ``person``'s request: the nights, the note and times, the proof (``uploads`` added,
    the files of the pks ``remove`` deleted). Returns the request and whether a decision went
    back to "asked" (the nights or times changed after one, or it was sent back)."""
    request = request_of(person) or AccommodationRequest(person=person)
    nights = sorted(nights)
    asked = (nights, arrival_at, departure_at)
    changed = asked != (request.nights, request.arrival_at, request.departure_at)
    reopened = request.pk is not None and (
        request.state == State.REWORK or (changed and request.state != State.ASKED)
    )
    if reopened:
        clear_decision(request)
        request.state = State.ASKED
    request.nights, request.arrival_at, request.departure_at = asked
    request.note, request.proof_link, request.proof_note = note, proof_link, proof_note
    request.save()
    if remove:
        ProofFile.objects.filter(request=request, pk__in=remove).delete()
    for upload in uploads:
        ProofFile.objects.create(
            request=request, file=upload, original_name=upload.name[:255], size=upload.size
        )
    return request, reopened


def withdraw(person) -> bool:
    """``person`` needs no bed: their request and its proof are deleted. False: nothing to
    withdraw."""
    request = request_of(person)
    if request is None:
        return False
    request.delete()
    return True


# --- archive ----------------------------------------------------------------------------------


def proofs_to_delete(tournament):
    """The requests of ``tournament`` that hold a proof of travel: archiving deletes it for
    everyone, whatever "Retain my data" says."""
    return (
        AccommodationRequest.objects.filter(person__tournament=tournament)
        .filter(Q(files__isnull=False) | Q(proof_link__gt="") | Q(proof_note__gt=""))
        .distinct()
    )


def delete_proofs(tournament) -> int:
    """Delete every proof of travel in ``tournament`` (the stored files with their rows);
    returns how many volunteers had one. The caller holds the archiving audit context."""
    requests = list(proofs_to_delete(tournament))
    ProofFile.objects.filter(request__in=requests).delete()
    for request in requests:
        request.proof_link = request.proof_note = ""
        request.save(update_fields=["proof_link", "proof_note", "updated_at"])
    return len(requests)


#: A request's personal details an archive blanks for those who did not tick "Retain my data".
UNRETAINED_DETAILS = Q(accommodation__note__gt="") | Q(accommodation__arrival_at__isnull=False)
UNRETAINED_DETAILS |= Q(accommodation__departure_at__isnull=False)


def blank_details(people) -> None:
    """Blank the note and the times of the requests of ``people``; the nights stay a record."""
    for request in AccommodationRequest.objects.filter(person__in=people):
        request.note, request.arrival_at, request.departure_at = "", None, None
        request.save(update_fields=["note", "arrival_at", "departure_at", "updated_at"])
