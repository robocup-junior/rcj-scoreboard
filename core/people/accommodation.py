"""Accommodation (Shape 4): who may ask for a bed, the beds each night, and the decisions.

An accepted volunteer asks for a bed on the nights they need one. The nights offered are those
of the days volunteers can help (``availability_days``), a night named by the day it starts on;
the ones first ticked are the nights of the days they said they can help. They show they travel
to the tournament with files, a link or both; a missing proof only warns. A confirmer can give
other nights than those asked (``confirmed_nights``).

The beds come in blocks (``AccommodationBlock``), which nest: a bed counts toward its block and
every block around it, so a block's beds cap its whole subtree. A volunteer's block is the one
picked when they were accepted (``Person.accommodation_block``), else the one their first role
names (in the order of the role list), else the default block. Once a side confirmed a request
its block is frozen on it, so a later role change does not move the bed. A night's bed is
*taken* once a side confirmed it, on the confirmed nights; a request nobody confirmed yet, sent
back or declined holds no bed.

The bed confirmers are those who manage all volunteers and, while the tournament offers beds,
the members of its approver groups. Each confirms for a side (:func:`confirm_side`). In the
regular approval mode everyone is the LOC, and its confirmation is final. In the international
mode a bed needs the LOC and the international side, in either order, unless the role of the
volunteer's block says "LOC confirms beds alone" (:meth:`Ledger.loc_alone`). The final
confirmation sends the saved text "Accommodation confirmed". A confirmation with other nights or
another block than the other side's clears that side's. A confirmation that puts a block (at any
level) or the total over its beds asks the LOC first (:class:`NeedsConfirm`) and is refused to
the international side.

A volunteer who changes their nights or times after a decision asks again; one whose request was
sent back asks again with their next save. Proof of travel never changes the state.

The proof is deleted with the request (the volunteer unticks "I need a bed", or the application
is deleted) and, for everyone, when the tournament is archived with ``ARCHIVE_DELETES_DATA`` on
or later through "Delete kept data" (:func:`delete_proofs`).
"""

import datetime
from collections import Counter
from dataclasses import dataclass

from django.db.models import Prefetch, Q
from django.utils import timezone

from core.calendar.hours import availability_days, day_label
from core.mail.models import MailTemplate
from core.mail.volunteer_texts import address, send_now, volunteer_mail
from core.people.accommodation_models import AccommodationBlock, AccommodationRequest, ProofFile
from core.people.approval_models import ApprovalMode, Side
from core.people.approvers import group_sides
from core.people.models import Person, Role, RoleAssignment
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
#: The posted block of an acceptance that leaves the bed to the volunteer's roles.
ROLE_BLOCK = "role"


class Refused(Exception):
    """A decision the rules do not allow; the message says why, to the confirmer."""


class NeedsConfirm(Exception):
    """A confirmation that goes over the beds: the LOC confirms it again with ``override`` set
    to :attr:`text`. ``lines``: one per block (or the total) and night over."""

    def __init__(self, lines):
        self.lines = lines
        super().__init__(self.text)

    @property
    def text(self) -> str:
        return "; ".join(self.lines)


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
        return _short(self.day)


def _short(day) -> str:
    return f"{day:%a} {day.day}"


_ONE_DAY = datetime.timedelta(days=1)


def offered_nights(tournament) -> list[Night]:
    """The nights a volunteer can ask a bed for: the night of each day volunteers can help."""
    return [Night(day) for day in availability_days(tournament)]


def prefilled_nights(person) -> list[str]:
    """The nights first ticked for ``person``: the night of each day they can help."""
    from core.people.availability import day_picks

    offered = {night.key for night in offered_nights(person.tournament)}
    return sorted(key for key in (day.isoformat() for day in day_picks(person)) if key in offered)


def current_nights(request) -> list[str]:
    """The nights ``request`` is about: the confirmed ones once a side confirmed, else the
    asked."""
    return request.confirmed_nights if request.state in CONFIRMED_STATES else request.nights


def night_words(keys, *, short=True) -> str:
    """``Thu 8, Fri 9`` (``short``) or ``Thu 8 Apr, Fri 9 Apr`` for the nights ``keys``."""
    days = [datetime.date.fromisoformat(key) for key in sorted(keys)]
    return ", ".join(_short(day) if short else day_label(day) for day in days)


# --- blocks and counts ------------------------------------------------------------------------


def block_tree(tournament) -> list[AccommodationBlock]:
    """``tournament``'s blocks depth first (each block's children by name after it), each with
    its ``depth`` (0: top level)."""
    blocks = list(AccommodationBlock.objects.filter(tournament=tournament))
    children: dict[int | None, list] = {}
    for block in blocks:
        children.setdefault(block.parent_id, []).append(block)
    ordered = []

    def visit(parent_id, depth):
        for block in children.get(parent_id, ()):
            block.depth = depth
            ordered.append(block)
            visit(block.pk, depth + 1)

    visit(None, 0)
    return ordered


def role_rank(tournament) -> dict[int, int]:
    """Role pk → its place in the role list."""
    pks = Role.objects.filter(tournament=tournament).values_list("pk", flat=True)
    return {pk: index for index, pk in enumerate(pks)}


def role_blocks(tournament, *, person=None, rank=None) -> dict[int, int]:
    """Person pk → the block of their first role (in the role list's order, ``rank``) that
    names one; a person missing here sleeps in the default block. ``person``: read only
    theirs."""
    rank = role_rank(tournament) if rank is None else rank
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


def block_of(request, blocks_by_person, default=None) -> int | None:
    """The block ``request``'s bed is in: frozen once a side confirmed, else the one picked for
    its volunteer, else their role block, else ``default``. None: no block (the tournament has
    none)."""
    if request.state in CONFIRMED_STATES:
        return request.block_id
    picked = request.person.accommodation_block_id
    return picked or blocks_by_person.get(request.person_id, default)


def block_choices(tournament) -> list[tuple[str, str]]:
    """The Accept dialog's blocks: "The role's block" first, then the blocks depth first; empty
    while the tournament offers no beds or has no block."""
    if not tournament.accommodation_enabled:
        return []
    blocks = block_tree(tournament)
    if not blocks:
        return []
    named = [(str(block.pk), block.name) for block in blocks]
    return [(ROLE_BLOCK, "The role's block"), *named]


def set_block(person, value) -> None:
    """Count ``person``'s bed in the block of the posted pk ``value``, picked when accepting
    them; :data:`ROLE_BLOCK` (or a pk not of their tournament): the block of their roles."""
    pk = int(value) if str(value).isdecimal() else None
    block = AccommodationBlock.objects.filter(tournament_id=person.tournament_id, pk=pk).first()
    if person.accommodation_block_id != (block.pk if block else None):
        person.accommodation_block = block
        person.save(update_fields=["accommodation_block"])


def _chain(parent, block_id) -> list[int]:
    """``block_id`` and every block around it, innermost first (``parent``: pk → parent pk)."""
    chain = []
    while block_id is not None and block_id in parent:
        chain.append(block_id)
        block_id = parent[block_id]
    return chain


def astray(tournament, picks) -> dict[int, list[str]]:
    """Person pk → the names of the blocks their roles name (none: the default block), for each
    of ``picks`` (person pk → the block picked for them by hand) whose block matches none of
    them: it is none of them, and lies inside none and around none."""
    picks = {person: block for person, block in picks.items() if block is not None}
    if not picks:
        return {}
    blocks = AccommodationBlock.objects.filter(tournament=tournament)
    parent, names, default = {}, {}, None
    for pk, parent_id, name, is_default in blocks.values_list(
        "pk", "parent_id", "name", "is_default"
    ):
        parent[pk], names[pk] = parent_id, name
        default = pk if is_default else default
    named: dict[int, set[int]] = {}
    for person_id, block_id in RoleAssignment.objects.filter(
        person_id__in=picks, role__accommodation_block__isnull=False
    ).values_list("person_id", "role__accommodation_block_id"):
        named.setdefault(person_id, set()).add(block_id)
    found = {}
    for person_id, block_id in picks.items():
        theirs = named.get(person_id) or ({default} if default else set())
        around = set(_chain(parent, block_id))
        if theirs and not any(pk in around or block_id in _chain(parent, pk) for pk in theirs):
            found[person_id] = sorted(names[pk] for pk in theirs)
    return found


#: The states of a bed the LOC has yet to confirm or decline: its block can still move.
LOC_OPEN = (State.ASKED, State.REWORK, State.CONFIRMED_INTERNATIONAL)


def beds_astray(tournament, people=None) -> list[tuple]:
    """``(request, block, role block names)`` for each bed the LOC has yet to decide
    (:data:`LOC_OPEN`) whose block was picked by hand when its volunteer was accepted (or by the
    international side's confirmation) and is :func:`astray`. A role change made by someone who
    does not handle beds leaves such a block where it was; the LOC checks it
    (``core.people.todo``). ``people``: only theirs. Empty while the tournament offers no
    beds."""
    if not tournament.accommodation_enabled:
        return []
    beds = AccommodationRequest.objects.filter(
        person__tournament=tournament,
        person__status=Person.Status.APPROVED,
        person__accommodation_block__isnull=False,
        state__in=LOC_OPEN,
    ).select_related("person__accommodation_block", "block")
    if people is not None:
        beds = beds.filter(person__in=people)
    beds = list(beds.order_by("pk"))
    blocks = {
        bed.pk: bed.block if bed.state in CONFIRMED_STATES else bed.person.accommodation_block
        for bed in beds
    }
    found = astray(tournament, {bed.person_id: getattr(blocks[bed.pk], "pk", None) for bed in beds})
    return [(bed, blocks[bed.pk], found[bed.person_id]) for bed in beds if bed.person_id in found]


def astray_pks(tournament, people) -> set[int]:
    """The pks of ``people`` whose bed is astray now (:func:`beds_astray`)."""
    return {bed.person_id for bed, _block, _names in beds_astray(tournament, people)}


def astray_warnings(tournament, people, before) -> list[str]:
    """A sentence for each of ``people`` whose bed a role change just left astray
    (:func:`beds_astray`): ``before`` holds the person pks astray before it (:func:`astray_pks`)."""
    return [
        f"{bed.person.full_name}'s bed is in {block.name}, a block picked by hand, but their "
        f"roles now name {' and '.join(names)}. The LOC gets a to-do to check it."
        for bed, block, names in beds_astray(tournament, people)
        if bed.person_id not in before
    ]


def total_beds(tournament, blocks) -> int:
    """The most beds anyone may confirm on one night: the tournament's total, else the beds of
    the top-level ``blocks`` together."""
    if tournament.accommodation_total_beds is not None:
        return tournament.accommodation_total_beds
    return sum(block.beds or 0 for block in blocks if block.parent_id is None)


@dataclass(frozen=True)
class Cell:
    """One block's (or the total's) beds on a night; ``beds`` None: no limit of its own."""

    taken: int
    beds: int | None

    @property
    def over(self) -> bool:
        return self.beds is not None and self.taken > self.beds


class Ledger:
    """The beds of ``tournament`` and the requests that hold them, read once: for each block
    (depth first; a block counts the beds of the blocks inside it) and in total, the beds a
    side confirmed on each night."""

    def __init__(self, tournament):
        self.tournament = tournament
        self.nights = offered_nights(tournament)
        self.blocks = block_tree(tournament)
        self.names = {block.pk: block.name for block in self.blocks}
        self.beds = {block.pk: block.beds for block in self.blocks}
        self.parent = {block.pk: block.parent_id for block in self.blocks}
        self.default = next((block.pk for block in self.blocks if block.is_default), None)
        self.total_beds = total_beds(tournament, self.blocks)
        self.rank = role_rank(tournament)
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
        by_person = role_blocks(tournament, rank=self.rank)
        self.block_of = {
            request.pk: block_of(request, by_person, self.default) for request in self.requests
        }
        self.taken: Counter = Counter()
        self.total: Counter = Counter()
        for request in self.requests:
            if request.state in CONFIRMED_STATES:
                self._count(request.block_id, request.confirmed_nights, 1)

    def chain(self, block_id) -> list[int]:
        """``block_id`` and every block around it, innermost first."""
        return _chain(self.parent, block_id)

    def _count(self, block_id, nights, step):
        chain = self.chain(block_id)
        for night in nights:
            for pk in chain:
                self.taken[pk, night] += step
            self.total[night] += step

    def loc_alone(self, request, block_id) -> bool:
        """Whether the LOC's confirmation of ``request`` in ``block_id`` is final: always in
        the regular approval mode; in the international one when the volunteer's role of that
        block (the one naming it or the nearest block around it; else their first role) says
        "LOC confirms beds alone"."""
        if self.tournament.approval_mode != ApprovalMode.INTERNATIONAL:
            return True
        roles = [assignment.role for assignment in request.person.assignments.all()]
        if not roles:
            return False
        chain = self.chain(block_id)

        def nearness(role):
            block = role.accommodation_block_id
            return (chain.index(block) if block in chain else len(chain), self.rank.get(role.pk))

        return min(roles, key=nearness).beds_loc_only

    def waits_for(self, request, side) -> bool:
        """Whether ``request`` waits for ``side``'s confirmation."""
        if request.state == State.ASKED:
            return True
        if request.state == State.CONFIRMED_INTERNATIONAL:
            return side == Side.LOCAL
        if request.state == State.CONFIRMED_LOCAL:
            alone = self.loc_alone(request, request.block_id)
            return side == (Side.LOCAL if alone else Side.INTERNATIONAL)
        return False

    def rows(self) -> list[dict]:
        """The table "Beds per night": a row per block (depth first), then the total."""
        keys = [night.key for night in self.nights]
        rows = [
            {
                "name": block.name,
                "depth": block.depth,
                "default": block.is_default,
                "cells": [Cell(self.taken[block.pk, key], block.beds) for key in keys],
            }
            for block in self.blocks
        ]
        rows.append(
            {
                "name": "Total",
                "total": True,
                "cells": [Cell(self.total[key], self.total_beds) for key in keys],
            }
        )
        return rows

    def over(self, request, block_id, nights) -> list[str]:
        """``Soccer, Sat 10 Apr: 1 bed over (31 of 30)``: a line for each block of the chain of
        ``block_id`` (innermost first), then the total, and each of ``nights`` that confirming
        ``request`` there would take over its beds. A night the request already takes in that
        block adds no bed."""
        held = set(request.confirmed_nights) if request.state in CONFIRMED_STATES else set()
        held_in = set(self.chain(request.block_id)) if held else set()
        lines = []
        for pk in self.chain(block_id):
            for night in nights:
                if not (pk in held_in and night in held):
                    lines += _over_line(self.names[pk], night, self.taken[pk, night], self.beds[pk])
        for night in nights:
            if night not in held:
                lines += _over_line("Total", night, self.total[night], self.total_beds)
        return lines

    def full_nights(self, request) -> list[str]:
        """The nights of a request nobody confirmed yet that would go over the beds of its
        block, one around it or the total."""
        if request.state in CONFIRMED_STATES:
            return []
        nights = []
        for night in request.nights:
            if self.over(request, self.block_of[request.pk], [night]):
                nights.append(night)
        return nights

    def alerts(self) -> list[str]:
        """A sentence for each block over its beds, and for the nights over the total."""
        keys = [night.key for night in self.nights]
        said = []
        for block in self.blocks:
            over = [
                f"{_day(key)} ({self.taken[block.pk, key]} of {block.beds})"
                for key in keys
                if block.beds is not None and self.taken[block.pk, key] > block.beds
            ]
            if over:
                said.append(f"Block {block.name} is over its beds on {', '.join(over)}.")
        over = [
            f"{_day(key)} ({self.total[key]} of {self.total_beds})"
            for key in keys
            if self.total[key] > self.total_beds
        ]
        if over:
            said.append(f"More beds are confirmed than the total on {', '.join(over)}.")
        return said


def _day(key) -> str:
    return day_label(datetime.date.fromisoformat(key))


def _over_line(name, night, taken, beds) -> list[str]:
    """The line for one more bed on ``night`` where ``taken`` of ``beds`` are taken; none while
    it fits (``beds`` None: no limit of its own)."""
    if beds is None or taken + 1 <= beds:
        return []
    excess = taken + 1 - beds
    return [
        f"{name}, {_day(night)}: {excess} bed{'s' * (excess != 1)} over ({taken + 1} of {beds})"
    ]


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
    """What :func:`confirm` did: ``final`` when the bed is now confirmed by all it needs,
    ``mailed`` whether the e-mail went out (None: none was due)."""

    final: bool
    mailed: bool | None = None


def _clear(request):
    request.international_by = request.international_at = None
    request.decided_by = request.decided_at = None
    request.block = None
    request.confirmed_nights = []
    request.decision_note = ""


def _guard(request, side):
    if side != Side.LOCAL and request.state == State.CONFIRMED:
        raise Refused("The LOC confirmed this bed. Only the LOC can change it now.")


def confirm(
    request, *, side, by, nights=None, block=_KEEP, note="", ledger=None, override=""
) -> Confirmed:
    """Confirm ``request`` for ``side``, with the ``nights`` and ``block`` (a block pk, None
    when the tournament has none) a confirmer changed; the nights default to those it is about
    (the other side's, when it confirmed first). Raises :class:`Refused` when the rules say no,
    and :class:`NeedsConfirm` when the LOC goes over the beds without ``override`` naming each
    bed over as the question did."""
    _guard(request, side)
    ledger = ledger or Ledger(request.person.tournament)
    nights = current_nights(request) if nights is None else sorted(nights)
    block_id = ledger.block_of.get(request.pk) if block is _KEEP else block
    lines = ledger.over(request, block_id, nights)
    if lines and side != Side.LOCAL:
        raise Refused(f"{'; '.join(lines)}. Only the LOC can confirm more beds than there are.")
    if lines and override != "; ".join(lines):
        raise NeedsConfirm(lines)
    was = request.state
    same = (nights, block_id) == (request.confirmed_nights, request.block_id)
    request.confirmed_nights, request.block_id, request.decision_note = nights, block_id, note
    now = timezone.now()
    if side == Side.LOCAL:
        request.decided_by, request.decided_at = by, now
        other = was == State.CONFIRMED_INTERNATIONAL and same
        final = was == State.CONFIRMED or other or ledger.loc_alone(request, block_id)
        request.state = State.CONFIRMED if final else State.CONFIRMED_LOCAL
        if was == State.CONFIRMED_INTERNATIONAL and not same:
            request.international_by = request.international_at = None
    else:
        request.international_by, request.international_at = by, now
        final = was == State.CONFIRMED_LOCAL and same
        request.state = State.CONFIRMED if final else State.CONFIRMED_INTERNATIONAL
        if was == State.CONFIRMED_LOCAL and not same:
            request.decided_by = request.decided_at = None
    request.save()
    if not final:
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
    return Confirmed(final=True, mailed=mailed)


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
    """Take back the decisions on ``request``: it is asked again. The international side cannot
    take back the LOC's confirmation; it can decline the bed."""
    _guard(request, side)
    if side != Side.LOCAL and request.state == State.CONFIRMED_LOCAL:
        raise Refused("The LOC confirmed this bed. You can confirm or decline it.")
    _clear(request)
    request.state = State.ASKED
    request.save()


def to_confirm(ledger, side) -> int:
    """How many of the ledger's requests wait for ``side``'s confirmation."""
    return sum(1 for request in ledger.requests if ledger.waits_for(request, side))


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
