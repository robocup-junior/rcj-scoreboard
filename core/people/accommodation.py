"""Accommodation (Shape 4): the form a volunteer answers, the beds each night, and the decisions.

The volunteer form asks only whether someone would like accommodation support
(``Person.accommodation_support``). Once they are accepted, the organizers open the accommodation
form for them (:func:`open_forms`), for one or many, with a day to answer by. There the volunteer
says whether they still come and need a bed (:func:`save_answer`). With "I can no longer come" they
withdraw (``core.people.withdraw``); without a need the request is settled. Else they give the days
they arrive and leave, within the nights offered (those between the first and the last day
volunteers can help), how they travel with a proof of it (needed for a flight or a train), which
room suits them and any special request.

The organizers and the LOC (:func:`confirms_beds`) confirm a bed, send the form
back with a note, or say there is no bed; several at once, and the email about no bed, are in
``core.people.bed_decisions``. An international event confirms a bed only once the volunteer
is registered (:func:`not_yet`). A confirmed form is read-only until an organizer opens it again
(:func:`reopen`). A reminder goes out before the day to answer by (:func:`remind_due`), and nothing
is released by itself.

The beds come in blocks (``AccommodationBlock``), which nest: a bed counts toward its block and
every block around it, so a block's beds cap its whole subtree. A block, and the total, has the
same beds each night unless the Blocks tab gives a night its own number. A volunteer's block is
the one picked when they were accepted (``Person.accommodation_block``), else the one their
first role names (in the order of the role list), else the default block. A confirmed request's
block is frozen on it, so a later role change does not move the bed; the organizers get a to-do
when the roles then name other blocks (:func:`beds_astray`). Only a confirmed bed is taken. A
confirmation that goes over the beds asks first (:class:`NeedsConfirm`).

The proof is deleted with the request and, for everyone, when the tournament is archived with the
site switch ``archive_deletes_data`` on or later through "Delete kept data" (:func:`delete_proofs`).
"""

import datetime
from collections import Counter
from dataclasses import dataclass
from functools import partial

from django.db.models import Prefetch, Q
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import gettext as _
from django.utils.translation import ngettext, pgettext

from core.calendar.hours import availability_days, day_label
from core.mail.models import MailTemplate, OutboundEmail
from core.mail.volunteer_texts import queue, send_now, volunteer_mail
from core.models.hours import tournament_tz
from core.people.accommodation_models import AccommodationBlock, AccommodationRequest, ProofFile
from core.people.approvers import on_loc
from core.people.models import Person, Role, RoleAssignment
from core.people.registration import offered as registration_offered
from core.people.registration import settled
from core.roles import Cap

State = AccommodationRequest.State
Purpose = MailTemplate.Purpose
#: The page an email about a bed links to.
BED_PAGE = "tournament:volunteer_accommodation"

#: A volunteer's proof of travel: at most this many files, each at most this large.
MAX_FILES = 10
MAX_FILE_MB = 50
MAX_FILE_BYTES = MAX_FILE_MB * 1024 * 1024
#: The posted block of an acceptance that leaves the bed to the volunteer's roles.
ROLE_BLOCK = "role"


class Refused(Exception):
    """A decision the rules do not allow; the message says why, to the confirmer."""


class NeedsConfirm(Exception):
    """A confirmation that goes over the beds: the organizer confirms it again with ``override`` set
    to :attr:`text`. ``lines``: one per block (or the total) and night over."""

    def __init__(self, lines):
        self.lines = lines
        super().__init__(self.text)

    @property
    def text(self) -> str:
        return "; ".join(self.lines)


# --- who --------------------------------------------------------------------------------------


def confirms_beds(user, staff, tournament) -> bool:
    """Whether ``user`` confirms the beds and reads the proof of travel: those who manage all
    volunteers and, while the tournament offers beds, the LOC of an international event with the
    same rights."""
    return Cap.TOURNAMENT_VOLUNTEERS_MANAGE in staff.caps() or (
        tournament.accommodation_enabled and on_loc(user, tournament)
    )


def request_of(person) -> AccommodationRequest | None:
    """``person``'s request for a bed, None before they asked."""
    try:
        return person.accommodation
    except AccommodationRequest.DoesNotExist:
        return None


def open_requests(tournament):
    """The forms the organizers opened."""
    return AccommodationRequest.objects.filter(
        person__tournament=tournament, person__status=Person.Status.APPROVED
    )


def kept_beds(tournament):
    """The confirmed beds of volunteers who are not accepted any more: a no-show keeps theirs
    until somebody frees it, as it cannot always be given to another volunteer."""
    return AccommodationRequest.objects.filter(
        person__tournament=tournament, state=State.CONFIRMED
    ).exclude(person__status=Person.Status.APPROVED)


#: The states in which the volunteer still changes their form.
ANSWERABLE = (State.FORM, State.ASKED, State.REWORK, State.WAITLISTED, State.NOT_NEEDED)
#: The states that wait for the volunteer's answer.
UNANSWERED = (State.FORM, State.REWORK)


def may_answer(person) -> bool:
    """Whether ``person`` may fill in their accommodation form now."""
    request = request_of(person) if person is not None else None
    return (
        request is not None
        and person.status == Person.Status.APPROVED
        and person.tournament.accommodation_enabled
        and not person.tournament.is_archived
        and request.state in ANSWERABLE
    )


def awaits_registration(person) -> bool:
    """Whether ``person`` still has to register before a bed can be confirmed."""
    return registration_offered(person.tournament) and not settled(person)


def not_yet(person) -> str:
    """Why no bed can be confirmed for ``person`` yet; empty when one can."""
    if not awaits_registration(person):
        return ""
    return (
        f"{person.full_name} is not registered yet. Their registration must be complete before "
        "their bed can be confirmed."
    )


def lacks_proof(request) -> bool:
    """Whether ``request`` is for a flight or a train and shows no ticket."""
    return request.travel_mode in request.TICKETED and not has_proof(request)


def needs_look(request) -> str:
    """Why ``request`` is not confirmed together with others; empty when it can be. One from before
    the form asked how they travel shows nothing to go by."""
    if not request.travel_mode:
        return "has not said how they travel"
    return "has no proof of travel" if lacks_proof(request) else ""


def deadline_passed(request) -> bool:
    """Whether the day to answer ``request`` by is over, so asking again needs a new one. A request
    from before the forms had one is due by the first tournament day."""
    due = request.due_on or request.person.tournament.start_date
    return due < timezone.localdate(timezone=tournament_tz(request.person.tournament))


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
        day = pgettext("date format", "D j")
        return f"{date_format(first, day)} \u2013 {date_format(last, day)}"
    same_month = (first.year, first.month) == (last.year, last.month)
    start = date_format(first, pgettext("date format", "D j")) if same_month else day_label(first)
    return f"{start} \u2013 {day_label(last)}"


def night_label(key) -> str:
    """``Thu 8 - Fri 9 Apr``: the night that starts on the ISO date ``key``."""
    return Night(datetime.date.fromisoformat(key)).label


def offered_nights(tournament) -> list[Night]:
    """The nights a volunteer can ask a bed for: those between the first and the last day
    volunteers can help."""
    return [Night(day) for day in availability_days(tournament)[:-1]]


def nights_with(tournament, keys) -> list[Night]:
    """The offered nights and those of ``keys`` (asked or confirmed before the days changed)."""
    days = {night.day for night in offered_nights(tournament)}
    days.update(datetime.date.fromisoformat(key) for key in keys)
    return [Night(day) for day in sorted(days)]


def nights_between(arrives, leaves) -> list[str]:
    """The nights from the day ``arrives`` to the morning of the day ``leaves``."""
    days = (leaves - arrives).days
    return [Night(arrives + _ONE_DAY * n).key for n in range(days)]


def offered_days(tournament) -> tuple | None:
    """The first day someone can check in and the last they can check out."""
    nights = offered_nights(tournament)
    return (nights[0].day, nights[-1].day + _ONE_DAY) if nights else None


def offered_words(tournament) -> str:
    """``Thu 8 - Mon 12 Apr``: the nights offered, as one stay."""
    return night_words([night.key for night in offered_nights(tournament)], long=True)


def suggested_days(person) -> tuple:
    """The days the form starts with: the travel plans of the application, else the first and the
    last day they can help, kept within those offered."""
    from core.people.availability import day_picks

    offered = offered_days(person.tournament)
    if offered is None:
        return None, None
    zone = tournament_tz(person.tournament)
    helping = sorted(day_picks(person))
    first = person.arrival_at.astimezone(zone).date() if person.arrival_at else None
    last = person.departure_at.astimezone(zone).date() if person.departure_at else None
    first = first or (helping[0] if helping else None)
    last = last or (helping[-1] if helping else None)
    return (
        min(max(first, offered[0]), offered[1]) if first else None,
        max(min(last, offered[1]), offered[0]) if last else None,
    )


def held(request) -> tuple[int | None, list[str]] | None:
    """The block and the nights ``request`` takes beds on; None while it takes no bed."""
    if request.state != State.CONFIRMED:
        return None
    return request.block_id, request.confirmed_nights


def current_nights(request) -> list[str]:
    """The nights ``request`` is about: those it takes beds on once confirmed, else the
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
    return _and([_span(first, last, long=long) for first, last in stays])


def nights_count(keys) -> str:
    """``3 nights: Thu 8 - Sat 10 Apr and Sun 11 - Mon 12 Apr``."""
    text = ngettext("%(count)s night: %(nights)s", "%(count)s nights: %(nights)s", len(keys))
    return text % {"count": len(keys), "nights": night_words(keys, long=True)}


def _and(words) -> str:
    """``A, B and C``."""
    if len(words) < 2:
        return "".join(words)
    return _("%(words)s and %(last)s") % {"words": ", ".join(words[:-1]), "last": words[-1]}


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
    """The block ``request``'s bed is in: frozen once confirmed, else the one picked for its volunteer, else their role block, else ``default``.
    None: no block (the tournament has none)."""
    taking = held(request)
    if taking is not None:
        return taking[0]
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


def astray(tournament, picks, seen=None) -> dict[int, list[str]]:
    """Person pk → the names of the blocks their roles name (none: the default block), for each
    of ``picks`` (person pk → the block of their bed) whose block matches none of them: it is
    none of them, and lies inside none and around none. ``seen`` (person pk → the set of block
    pks their roles named when their bed was confirmed) leaves out those whose roles still
    name the same blocks: the bed was kept knowing them."""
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
        if seen and seen.get(person_id) == named.get(person_id, set()):
            continue
        theirs = named.get(person_id) or ({default} if default else set())
        around = set(_chain(parent, block_id))
        if theirs and not any(pk in around or block_id in _chain(parent, pk) for pk in theirs):
            found[person_id] = sorted(names[pk] for pk in theirs)
    return found


#: The states of a bed nobody confirmed: its block can still move.
OPEN_STATES = (State.FORM, State.ASKED, State.REWORK, State.WAITLISTED)


def role_block_ids(person) -> list[int]:
    """The pks of the blocks ``person``'s roles name."""
    return sorted(
        set(
            RoleAssignment.objects.filter(
                person=person, role__accommodation_block__isnull=False
            ).values_list("role__accommodation_block_id", flat=True)
        )
    )


def _bed_block(bed):
    """The block ``bed`` is in for :func:`beds_astray`: the frozen one once it is confirmed, else
    the one picked by hand."""
    return bed.block if bed.state == State.CONFIRMED else bed.person.accommodation_block


def beds_astray(tournament, people=None) -> list[tuple]:
    """``(request, block, role block names)`` for each bed whose block is :func:`astray`: one
    nobody confirmed yet whose block was picked by hand when its volunteer was accepted, and a
    confirmed one whose roles changed since (``role_blocks_seen``). An organizer checks it
    (``core.people.todo``). ``people``: only theirs. Empty while the tournament offers no beds."""
    if not tournament.accommodation_enabled:
        return []
    beds = AccommodationRequest.objects.filter(
        Q(state__in=OPEN_STATES, person__accommodation_block__isnull=False)
        | Q(state=State.CONFIRMED),
        person__tournament=tournament,
        person__status=Person.Status.APPROVED,
    ).select_related("person__accommodation_block", "block")
    if people is not None:
        beds = beds.filter(person__in=people)
    # A bed confirmed before the tournament had blocks is in none: nothing to check.
    beds = [(bed, block) for bed in beds.order_by("pk") if (block := _bed_block(bed)) is not None]
    seen = {
        bed.person_id: set(bed.role_blocks_seen)
        for bed, _block in beds
        if bed.state == State.CONFIRMED
    }
    found = astray(tournament, {bed.person_id: block.pk for bed, block in beds}, seen)
    return [(bed, block, found[bed.person_id]) for bed, block in beds if bed.person_id in found]


def astray_where(bed, block) -> str:
    """Where an astray ``bed`` is (:func:`beds_astray`), for the to-do and the warnings."""
    if bed.state == State.CONFIRMED:
        return f"{block.name}, where it was confirmed"
    return f"{block.name}, a block picked by hand"


def astray_pks(tournament, people) -> set[int]:
    """The pks of ``people`` whose bed is astray now (:func:`beds_astray`)."""
    return {bed.person_id for bed, _block, _names in beds_astray(tournament, people)}


def astray_warnings(tournament, people, before) -> list[str]:
    """A sentence for each of ``people`` whose bed a role change just left astray
    (:func:`beds_astray`): ``before`` holds the person pks astray before it (:func:`astray_pks`)."""
    return [
        f"{bed.person.full_name}'s bed is in {astray_where(bed, block)}, but their roles now "
        f"name {' and '.join(names)}. The organizers get a to-do to check it."
        for bed, block, names in beds_astray(tournament, people)
        if bed.person_id not in before
    ]


def block_beds(block, key) -> int | None:
    """``block``'s beds on the night ``key``: its own number for that night, else its beds each
    night (None: no limit of its own)."""
    return block.night_beds.get(key, block.beds)


def total_beds(tournament, blocks, key) -> int:
    """The most beds anyone may confirm on the night ``key``: the tournament's number for that
    night, else its total, else the beds of the top-level ``blocks`` that night together."""
    beds = tournament.accommodation_night_beds.get(key, tournament.accommodation_total_beds)
    if beds is not None:
        return beds
    return sum(block_beds(block, key) or 0 for block in blocks if block.parent_id is None)


@dataclass(frozen=True)
class Cell:
    """One block's (or the total's) beds on a night: ``allocated`` (confirmed) of ``beds``
    (None: no limit of its own), and ``pending`` (asked for, to confirm)."""

    allocated: int
    beds: int | None
    pending: int

    @property
    def full(self) -> bool:
        """More beds are confirmed than there are."""
        return self.beds is not None and self.allocated > self.beds

    @property
    def free_after(self) -> int | None:
        """The beds still free once every pending bed is confirmed (negative: over)."""
        return None if self.beds is None else self.beds - self.allocated - self.pending

    @property
    def after_over(self) -> int:
        """How many beds the allocated and the pending ones together go over (0: they fit)."""
        free = self.free_after
        return 0 if free is None else max(0, -free)


class Ledger:
    """The beds of ``tournament`` and the requests that hold them, read once: for each block
    (depth first; a block counts the beds of the blocks inside it) and in total, on each night:
    ``taken`` / ``total``, the confirmed beds, and ``pending`` / ``pending_total``, those asked
    for. So the beds minus both are those free once all is confirmed.
    """

    def __init__(self, tournament):
        self.tournament = tournament
        self.blocks = block_tree(tournament)
        self.by_pk = {block.pk: block for block in self.blocks}
        self.names = {block.pk: block.name for block in self.blocks}
        self.parent = {block.pk: block.parent_id for block in self.blocks}
        self.default = next((block.pk for block in self.blocks if block.is_default), None)
        self.rank = role_rank(tournament)
        self.requests = list(
            (open_requests(tournament) | kept_beds(tournament))
            .select_related("person__registration", "person__user", "decided_by")
            .prefetch_related(
                "files",
                Prefetch(
                    "person__assignments",
                    queryset=RoleAssignment.objects.select_related("role__league"),
                ),
            )
            .order_by("person__last_name", "person__first_name", "pk")
        )
        self.nights = nights_with(
            tournament, {key for request in self.requests for key in current_nights(request)}
        )
        by_person = role_blocks(tournament, rank=self.rank)
        self.block_of = {
            request.pk: block_of(request, by_person, self.default) for request in self.requests
        }
        self.taken: Counter = Counter()
        self.total: Counter = Counter()
        self.pending: Counter = Counter()
        self.pending_total: Counter = Counter()
        for request in self.requests:
            request.person.tournament = tournament
            taking = held(request)
            if taking is not None:
                self._count(self.taken, self.total, *taking)
            elif request.state == State.ASKED:
                block_id = self.block_of[request.pk]
                self._count(self.pending, self.pending_total, block_id, request.nights)

    def chain(self, block_id) -> list[int]:
        """``block_id`` and every block around it, innermost first."""
        return _chain(self.parent, block_id)

    def _count(self, counts, totals, block_id, nights):
        chain = self.chain(block_id)
        for night in nights:
            for pk in chain:
                counts[pk, night] += 1
            totals[night] += 1

    def take(self, request):
        """Count ``request``, confirmed since the ledger was read."""
        self._count(self.taken, self.total, *held(request))

    def beds_on(self, block_id, key) -> int | None:
        """The block's beds on the night ``key`` (None: no limit of its own)."""
        return block_beds(self.by_pk[block_id], key)

    def total_on(self, key) -> int:
        """The total beds on the night ``key``."""
        return total_beds(self.tournament, self.blocks, key)

    def rows(self) -> list[dict]:
        """The table "Beds per night": a row per block (depth first), then the total."""
        keys = [night.key for night in self.nights]
        rows = [
            {
                "name": block.name,
                "depth": block.depth,
                "default": block.is_default,
                "cells": [
                    Cell(
                        self.taken[block.pk, key],
                        block_beds(block, key),
                        self.pending[block.pk, key],
                    )
                    for key in keys
                ],
            }
            for block in self.blocks
        ]
        rows.append(
            {
                "name": "Total",
                "total": True,
                "cells": [
                    Cell(
                        self.total[key],
                        self.total_on(key),
                        self.pending_total[key],
                    )
                    for key in keys
                ],
            }
        )
        return rows

    def over(self, request, block_id, nights) -> list[str]:
        """``Soccer, Sat 10 - Sun 11 Apr: 1 bed over (31 of 30)``: a line for each block of the
        chain of ``block_id`` (innermost first), then the total, and each of ``nights`` that
        confirming ``request`` there would take over its beds. A night the request already takes
        in that block adds no bed."""
        taking = held(request)
        taken_nights = set(taking[1]) if taking else set()
        taken_in = set(self.chain(taking[0])) if taken_nights else set()
        lines = []
        for pk in self.chain(block_id):
            for night in nights:
                if not (pk in taken_in and night in taken_nights):
                    beds = self.beds_on(pk, night)
                    lines += _over_line(self.names[pk], night, self.taken[pk, night], beds)
        for night in nights:
            if night not in taken_nights:
                lines += _over_line("Total", night, self.total[night], self.total_on(night))
        return lines

    def full_nights(self, request) -> list[str]:
        """The nights of a request nobody confirmed yet that would go over the beds of its
        block, one around it or the total."""
        if request.state == State.CONFIRMED:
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
        for row in self.rows():
            over = [
                f"{night_label(key)} ({cell.allocated} of {cell.beds})"
                for key, cell in zip(keys, row["cells"], strict=True)
                if cell.full
            ]
            if not over:
                continue
            if row.get("total"):
                said.append(f"More beds are confirmed than the total on {_and(over)}.")
            else:
                said.append(f"Block {row['name']} is over its beds on {_and(over)}.")
        return said


def _over_line(name, night, taken, beds) -> list[str]:
    """The line for one more bed on ``night`` where ``taken`` of ``beds`` are taken; none while
    it fits (``beds`` None: no limit of its own)."""
    if beds is None or taken + 1 <= beds:
        return []
    excess = taken + 1 - beds
    return [
        f"{name}, {night_label(night)}: {excess} bed{'s' * (excess != 1)} over "
        f"({taken + 1} of {beds})"
    ]


def roles_label(person) -> str:
    """``Soccer: Referee, Rescue: Judge``: the roles ``person`` has (assignments prefetched)."""
    return ", ".join(assignment.role.label for assignment in person.assignments.all())


# --- the form -----------------------------------------------------------------------------------


def day_words(day) -> str:
    return date_format(day, "DATE_FORMAT")


def form_candidates(tournament) -> list[Person]:
    """The accepted volunteers without an open form, those who asked for support first."""
    return list(
        tournament.people.filter(status=Person.Status.APPROVED, accommodation__isnull=True)
        .select_related("user", "group_league")
        .order_by("-accommodation_support", "last_name", "first_name", "pk")
    )


def open_forms(people, *, due_on, by) -> int:
    """Open the accommodation form for each of ``people`` who has none, to be answered by
    ``due_on``, and queue the mail that says so. Returns how many were opened."""
    opened, now = 0, timezone.now()
    for person in people:
        request, created = AccommodationRequest.objects.get_or_create(
            person=person,
            defaults={
                "state": State.FORM,
                "opened_at": now,
                "opened_by": by,
                "due_on": due_on,
                "reminded_at": now if due_on else None,  # the mail names the day too
            },
        )
        if created:
            opened += 1
            queue(_form_mail(request))
    return opened


def move_deadline(requests, *, due_on) -> int:
    """Have the unanswered ``requests`` answered by ``due_on`` instead; returns how many. No mail
    goes out: the reminder follows the new day."""
    moved = [request for request in requests if request.state in UNANSWERED]
    for request in moved:
        request.due_on = due_on
        request.save(update_fields=["due_on", "updated_at"])
    return len(moved)


def _form_mail(request) -> OutboundEmail:
    return bed_mail(
        request,
        Purpose.ACCOMMODATION_FORM,
        due_date=partial(day_words, request.due_on) if request.due_on else "",
        dates=partial(offered_words, request.person.tournament),
        registration_note=partial(_registration_note, request.person),
    )


def _registration_note(person) -> str:
    if not awaits_registration(person):
        return ""
    return _(
        "Important: your registration in Cvent, RoboCup's registration system, must be complete "
        "before we can confirm your bed. It isn't complete yet."
    )


def save_answer(person, data, *, uploads=(), remove=()) -> AccommodationRequest:
    """Save what ``person`` answered on their form (``core.forms.accommodation``), which goes to
    the organizers: with a need for a bed it is to confirm, else settled, and what was asked for
    before is dropped with its proof. A request on the waiting list keeps its place."""
    request = request_of(person)
    now = timezone.now()
    request.answer, request.answered_at = data["answer"], now
    if data["answer"] != AccommodationRequest.Answer.NEEDED:
        request.files.all().delete()
        request.nights, request.arrives_on, request.leaves_on = [], None, None
        request.travel_mode = request.room = request.note = ""
        request.proof_link = request.proof_note = request.decision_note = ""
        request.state = State.NOT_NEEDED
        request.save()
        return request
    for name in (
        "travel_mode",
        "arrives_on",
        "leaves_on",
        "room",
        "note",
        "proof_link",
        "proof_note",
    ):
        setattr(request, name, data[name])
    request.nights = nights_between(data["arrives_on"], data["leaves_on"])
    request.consented_at = now
    if request.state != State.WAITLISTED:
        request.state, request.decision_note = State.ASKED, ""
    request.save()
    if remove:
        ProofFile.objects.filter(request=request, pk__in=remove).delete()
    for upload in uploads:
        ProofFile.objects.create(
            request=request, file=upload, original_name=upload.name[:255], size=upload.size
        )
    return request


def withdraw(person) -> bool:
    """``person`` needs no bed: their request and its proof are deleted. False: nothing to
    withdraw."""
    request = request_of(person)
    if request is None:
        return False
    request.delete()
    return True


# --- the organizers ---------------------------------------------------------------------------

_KEEP = object()


def bed_mail(request, purpose, **fill) -> OutboundEmail:
    """The unsaved mail of ``purpose`` to the volunteer about their ``request``."""
    person = request.person
    return volunteer_mail(
        person.tournament,
        purpose,
        reader=person,
        applicant=person,
        page=BED_PAGE,
        **fill,
    )


def confirmed_mail(request) -> OutboundEmail:
    """The unsaved "Accommodation confirmed" mail: where, the days, and what the block says
    about rooms and the shuttle."""
    nights = [datetime.date.fromisoformat(key) for key in request.confirmed_nights]
    block = request.block
    return bed_mail(
        request,
        Purpose.ACCOMMODATION_CONFIRMED,
        nights=partial(nights_count, request.confirmed_nights),
        place=(block.address or block.name) if block else "",
        check_in=partial(day_words, min(nights)),
        check_out=partial(day_words, max(nights) + _ONE_DAY),
        bed_details="\n".join(
            filter(None, [block.details if block else "", request.decision_note])
        ),
    )


def confirm(
    request, *, by, nights=None, block=_KEEP, note="", ledger=None, override="", deliver=send_now
) -> bool:
    """Confirm ``request`` with the ``nights`` and ``block`` (a block pk, None when the
    tournament has none) an organizer changed; else as asked. Confirming a confirmed bed again
    changes it. ``deliver`` sends or queues the email; returns what it answers. Raises
    :class:`Refused` when the volunteer is not registered or gave no nights, and :class:`NeedsConfirm` when it goes over the beds
    without ``override`` naming each bed over as the question did."""
    if why := not_yet(request.person):
        raise Refused(why)
    ledger = ledger or Ledger(request.person.tournament)
    nights = current_nights(request) if nights is None else sorted(nights)
    if not nights:
        raise Refused(f"{request.person.full_name} has not said which nights they need.")
    block_id = ledger.block_of.get(request.pk) if block is _KEEP else block
    lines = ledger.over(request, block_id, nights)
    if lines and override != "; ".join(lines):
        raise NeedsConfirm(lines)
    request.role_blocks_seen = role_block_ids(request.person)
    request.confirmed_nights, request.block_id, request.decision_note = nights, block_id, note
    request.state, request.decided_by, request.decided_at = State.CONFIRMED, by, timezone.now()
    request.save()
    return deliver(confirmed_mail(request))


def decide(request, state, *, by, note=""):
    """Put ``request`` in ``state``, which holds no bed: what was confirmed is cleared."""
    request.block, request.confirmed_nights = None, []
    request.state, request.decision_note = state, note
    request.decided_by, request.decided_at = by, timezone.now()
    request.reminded_at = None
    request.save()


# --- reminders --------------------------------------------------------------------------------


def unanswered(tournament):
    """The forms that wait for their volunteer."""
    return open_requests(tournament).filter(state__in=UNANSWERED).select_related("person__user")


def _remind(request, now, *, by_hand: bool) -> bool:
    if request.due_on is None:
        return False
    day = timezone.localdate(now, timezone=tournament_tz(request.person.tournament))
    key = f"accommodation-reminder:{request.pk}:{day if by_hand else request.due_on}"
    mail = bed_mail(
        request,
        Purpose.ACCOMMODATION_REMINDER,
        dedupe_key=key,
        due_date=partial(day_words, request.due_on),
    )
    if not queue(mail):
        return False
    request.reminded_at = now
    request.save(update_fields=["reminded_at", "updated_at"])
    return True


def remind(tournament) -> int:
    """Queue the reminder now, once a day, for every form that waits for its volunteer."""
    now = timezone.now()
    return sum(_remind(request, now, by_hand=True) for request in unanswered(tournament))


def remind_due(tournament, now) -> int:
    """Queue the reminder for each form whose day to answer by is within the event's reminder
    days. Nothing without reminder days. Returns how many were queued."""
    days = tournament.accommodation_reminder_days
    if days is None or not tournament.accommodation_enabled:
        return 0
    today = timezone.localdate(now, timezone=tournament_tz(tournament))
    due = unanswered(tournament).filter(due_on__gte=today, due_on__lte=today + _ONE_DAY * days)
    # A reminder in these days is the one of this deadline; an earlier one was of another.
    zone = tournament_tz(tournament)
    return sum(
        _remind(request, now, by_hand=False)
        for request in due
        if request.reminded_at is None
        or timezone.localdate(request.reminded_at, timezone=zone) < request.due_on - _ONE_DAY * days
    )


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
UNRETAINED_DETAILS = (
    Q(accommodation__note__gt="")
    | Q(accommodation__room__gt="")
    | Q(accommodation__travel_mode__gt="")
)


def blank_details(people) -> None:
    """Blank the note, room and way of travelling of the requests of ``people``; the nights stay
    a record."""
    for request in AccommodationRequest.objects.filter(person__in=people):
        request.note = request.room = request.travel_mode = ""
        request.save(update_fields=["note", "room", "travel_mode", "updated_at"])
