"""Accommodation (Shape 4): who may ask for a bed, the beds each night, and the decisions.

An accepted volunteer asks for a bed on the nights they need one, one night for each tournament
day (the night that starts on it), first ticked from the days they said they can help. They show
they travel to the tournament with files, a link or both; a missing proof only warns.

The beds come in blocks (``AccommodationBlock``). A volunteer's block is the one their first
role names (in the order of the role list), General when none does. Once a request is
confirmed its block is frozen on it, so a later role change does not move a confirmed bed. A
night's bed is *allocated* while the request is not declined: asked, sent back, or confirmed by
either side.

The bed confirmers are those who manage all volunteers and, while the tournament offers beds,
the members of its approver groups. Each confirms for a side (:func:`confirm_side`):

* the LOC (the local side, and everyone in a tournament with regular approval) confirms at once,
  and its confirmation sends the saved text "Accommodation confirmed". A block over its beds
  only warns the LOC; the total beds of the night refuse it.
* the international side's confirmation waits for the LOC. A block over its beds refuses it.

A volunteer who changes their nights or times after a decision asks again; one whose request was
sent back asks again with their next save. Proof of travel never changes the state.

The proof is deleted with the request (the volunteer unticks "I need a bed", or the application
is deleted) and, for everyone, when the tournament is archived (:func:`delete_proofs`).
"""

import datetime
from collections import Counter
from dataclasses import dataclass

from django.db.models import Prefetch, Q
from django.utils import timezone

from core.calendar.hours import day_label, tournament_days
from core.mail.models import MailTemplate
from core.mail.volunteer_texts import address, send_now, volunteer_mail
from core.people.accommodation_models import AccommodationBlock, AccommodationRequest, ProofFile
from core.people.approval_models import ApprovalMode, Side
from core.people.approvers import group_sides
from core.people.models import Person, Role, RoleAssignment
from core.roles import Cap

State = AccommodationRequest.State

#: The block of the volunteers whose roles name none; its beds are on the tournament.
GENERAL = "General"
#: A volunteer's proof of travel: at most this many files, each at most this large.
MAX_FILES = 10
MAX_FILE_MB = 50
MAX_FILE_BYTES = MAX_FILE_MB * 1024 * 1024
#: The states whose bed is frozen in the request's block.
CONFIRMED_STATES = frozenset({State.CONFIRMED_INTERNATIONAL, State.CONFIRMED})


class Refused(Exception):
    """A decision the rules do not allow; the message says why, to the confirmer."""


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


@dataclass(frozen=True)
class Night:
    """The night that starts on ``day``."""

    day: datetime.date

    @property
    def key(self) -> str:
        return self.day.isoformat()

    @property
    def label(self) -> str:
        return f"{day_label(self.day)} to {day_label(self.day + datetime.timedelta(days=1))}"

    @property
    def short(self) -> str:
        return f"{self.day:%a}"


def offered_nights(tournament) -> list[Night]:
    """The nights a volunteer can ask a bed for: the one that starts on each tournament day."""
    return [Night(day) for day in tournament_days(tournament)]


def prefilled_nights(person) -> list[str]:
    """The nights first ticked for ``person``: those starting on a day they can help."""
    from core.people.availability import day_picks

    days = day_picks(person)
    return [night.key for night in offered_nights(person.tournament) if night.day in days]


def night_words(keys, *, short=True) -> str:
    """``Thu, Fri, Sat`` (``short``) or ``Thu 8 Apr, Fri 9 Apr`` for the nights ``keys``."""
    days = [datetime.date.fromisoformat(key) for key in sorted(keys)]
    return ", ".join(f"{day:%a}" if short else day_label(day) for day in days)


# --- blocks and counts ------------------------------------------------------------------------


def role_blocks(tournament, *, person=None) -> dict[int, int]:
    """Person pk → the block of their first role (in the role list's order) that names one; a
    person missing here sleeps in General. ``person``: read only theirs."""
    rank = {
        pk: index
        for index, pk in enumerate(
            Role.objects.filter(tournament=tournament).values_list("pk", flat=True)
        )
    }
    assignments = RoleAssignment.objects.filter(
        role__tournament=tournament, role__accommodation_block__isnull=False
    )
    if person is not None:
        assignments = assignments.filter(person=person)
    first: dict[int, tuple[int, int]] = {}
    for person_id, role_id, block_id in assignments.values_list(
        "person_id", "role_id", "role__accommodation_block_id"
    ):
        if person_id not in first or rank[role_id] < first[person_id][0]:
            first[person_id] = (rank[role_id], block_id)
    return {person_id: block_id for person_id, (_, block_id) in first.items()}


def block_of(request, blocks_by_person) -> int | None:
    """The block ``request``'s bed is in: frozen once confirmed, else its volunteer's role
    block. None: General."""
    if request.state in CONFIRMED_STATES:
        return request.block_id
    return blocks_by_person.get(request.person_id)


def total_beds(tournament, beds: dict) -> int:
    """The most beds the LOC may confirm on one night: the tournament's total, else the beds
    of all blocks and General together."""
    if tournament.accommodation_total_beds is not None:
        return tournament.accommodation_total_beds
    return sum(beds.values())


@dataclass(frozen=True)
class Cell:
    taken: int
    beds: int

    @property
    def over(self) -> bool:
        return self.taken > self.beds


@dataclass(frozen=True)
class Over:
    """One night over its beds: ``taken`` of ``beds``."""

    night: str
    taken: int
    beds: int

    def __str__(self) -> str:
        return f"{day_label(datetime.date.fromisoformat(self.night))} ({self.taken} of {self.beds})"


class Ledger:
    """The beds of ``tournament`` and the requests that hold them, read once: for each block
    (General last) and in total, the beds allocated on each night."""

    def __init__(self, tournament):
        self.tournament = tournament
        self.nights = offered_nights(tournament)
        self.blocks = list(AccommodationBlock.objects.filter(tournament=tournament))
        self.names = {block.pk: block.name for block in self.blocks} | {None: GENERAL}
        self.beds = {block.pk: block.beds for block in self.blocks}
        self.beds[None] = tournament.accommodation_general_beds
        self.total_beds = total_beds(tournament, self.beds)
        self.requests = list(
            AccommodationRequest.objects.filter(person__tournament=tournament)
            .select_related("person", "international_by", "decided_by")
            .prefetch_related(
                "files",
                Prefetch(
                    "person__assignments",
                    queryset=RoleAssignment.objects.select_related("role__league"),
                ),
            )
            .order_by("person__last_name", "person__first_name", "pk")
        )
        by_person = role_blocks(tournament)
        self.block_of = {request.pk: block_of(request, by_person) for request in self.requests}
        self.taken: Counter = Counter()
        self.total: Counter = Counter()
        for request in self.requests:
            if request.state != State.DECLINED:
                self._count(self.block_of[request.pk], request.nights, 1)

    def _count(self, block_id, nights, step, taken=None, total=None):
        taken = self.taken if taken is None else taken
        total = self.total if total is None else total
        for night in nights:
            taken[block_id, night] += step
            total[night] += step

    def rows(self) -> list[dict]:
        """The table "Beds per night": a row per block, General, then the total."""
        keys = [night.key for night in self.nights]
        rows = [
            {
                "name": self.names[block_id],
                "cells": [Cell(self.taken[block_id, key], self.beds[block_id]) for key in keys],
            }
            for block_id in [*(block.pk for block in self.blocks), None]
        ]
        rows.append(
            {
                "name": "Total",
                "total": True,
                "cells": [Cell(self.total[key], self.total_beds) for key in keys],
            }
        )
        return rows

    def over(self, request, block_id, nights) -> tuple[list[Over], list[Over]]:
        """The nights over their beds with ``request`` in ``block_id`` on ``nights``: in the
        block, and in total."""
        taken, total = Counter(self.taken), Counter(self.total)
        if request.pk in self.block_of and request.state != State.DECLINED:
            self._count(self.block_of[request.pk], request.nights, -1, taken, total)
        self._count(block_id, nights, 1, taken, total)
        beds = self.beds.get(block_id, 0)
        in_block = [Over(n, taken[block_id, n], beds) for n in nights if taken[block_id, n] > beds]
        in_total = [
            Over(n, total[n], self.total_beds) for n in nights if total[n] > self.total_beds
        ]
        return in_block, in_total

    def full_nights(self, request) -> list[str]:
        """The nights of ``request`` its block is over its beds (as it stands)."""
        block_id = self.block_of[request.pk]
        beds = self.beds.get(block_id, 0)
        return [night for night in request.nights if self.taken[block_id, night] > beds]

    def alerts(self) -> list[str]:
        """A sentence for each block over its beds, and for the nights over the total."""
        said = []
        keys = [night.key for night in self.nights]
        over_total = [k for k in keys if self.total[k] > self.total_beds]
        for block_id in [*(block.pk for block in self.blocks), None]:
            over = [k for k in keys if self.taken[block_id, k] > self.beds[block_id]]
            if not over:
                continue
            nights = night_words(over, short=False)
            name = self.names[block_id]
            if any(k in over_total for k in over):
                said.append(f"Block {name} is over its beds on {nights}.")
            else:
                said.append(
                    f"Block {name} is over its beds on {nights}. The total is not exceeded, so "
                    "the LOC can still confirm."
                )
        if over_total:
            said.append(
                f"All beds are taken on {night_words(over_total, short=False)}: nobody can "
                "confirm more beds on that night."
            )
        return said


def roles_label(person) -> str:
    """``Soccer: Referee, Rescue: Judge``: the roles ``person`` has (assignments prefetched)."""
    return ", ".join(assignment.role.label for assignment in person.assignments.all())


# --- the volunteer ----------------------------------------------------------------------------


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
        _clear(request)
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


# --- the confirmers ---------------------------------------------------------------------------

_KEEP = object()


@dataclass(frozen=True)
class Confirmed:
    """What :func:`confirm` did: ``final`` when the LOC confirmed, ``warning`` for a block over
    its beds, ``mailed`` whether the e-mail went out (None: none was due)."""

    final: bool
    warning: str = ""
    mailed: bool | None = None


def _clear(request):
    request.international_by = request.international_at = None
    request.decided_by = request.decided_at = None
    request.block = None
    request.decision_note = ""


def _guard(request, side):
    if side != Side.LOCAL and request.state == State.CONFIRMED:
        raise Refused("The LOC confirmed this bed. Only the LOC can change it now.")


def confirm(request, *, side, by, nights=None, block=_KEEP, note="", ledger=None) -> Confirmed:
    """Confirm ``request`` for ``side``, with the ``nights`` and ``block`` (a block pk, None for
    General) a confirmer changed. Raises :class:`Refused` when the rules say no."""
    _guard(request, side)
    ledger = ledger or Ledger(request.person.tournament)
    nights = request.nights if nights is None else sorted(nights)
    block_id = ledger.block_of.get(request.pk) if block is _KEEP else block
    in_block, in_total = ledger.over(request, block_id, nights)
    full = (
        f"Block {ledger.names[block_id]} is full on {', '.join(map(str, in_block))}."
        if in_block
        else ""
    )
    if side != Side.LOCAL and in_block:
        raise Refused(f"{full} Only the LOC can confirm it now.")
    if in_total:
        raise Refused(f"All beds are taken on {', '.join(map(str, in_total))}.")
    was = request.state
    request.nights, request.block_id, request.decision_note = nights, block_id, note
    now = timezone.now()
    if side == Side.LOCAL:
        request.state, request.decided_by, request.decided_at = State.CONFIRMED, by, now
    else:
        request.state = State.CONFIRMED_INTERNATIONAL
        request.international_by, request.international_at = by, now
    request.save()
    if side != Side.LOCAL:
        return Confirmed(final=False)
    mailed = None
    if was != State.CONFIRMED:
        person = request.person
        mailed = send_now(
            volunteer_mail(
                person.tournament,
                MailTemplate.Purpose.ACCOMMODATION_CONFIRMED,
                to=address(person),
                applicant=person,
                page="tournament:volunteer_accommodation",
            )
        )
    return Confirmed(final=True, warning=full, mailed=mailed)


def _decide(request, state, *, side, by, note):
    _guard(request, side)
    _clear(request)
    request.state, request.decision_note = state, note
    request.decided_by, request.decided_at = by, timezone.now()
    request.save()


def send_back(request, *, side, by, note):
    """Send ``request`` back to the volunteer with ``note``; their next save asks again."""
    _decide(request, State.REWORK, side=side, by=by, note=note)


def decline(request, *, side, by, note=""):
    """Decline ``request``: it holds no bed any more."""
    _decide(request, State.DECLINED, side=side, by=by, note=note)


def undo(request, *, side):
    """Take back the decisions on ``request``: it is asked again."""
    _guard(request, side)
    _clear(request)
    request.state = State.ASKED
    request.save()


def to_confirm(requests, side) -> int:
    """How many of ``requests`` wait for ``side``: the LOC confirms what the international side
    confirmed too."""
    waiting = {State.ASKED} | ({State.CONFIRMED_INTERNATIONAL} if side == Side.LOCAL else set())
    return sum(1 for request in requests if request.state in waiting)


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
