"""Accommodation (Shape 4): who may ask for a bed, the beds each night, and the decisions.

A volunteer asks for a bed on the nights they need one, with their application or later on
their volunteer page. The nights offered are those between the first and the last day
volunteers can help (``availability_days``), each shown between the day it starts on and the
next (``Thu 8 - Fri 9``); the ones first ticked lie between two days they said they can help.
The request waits with the application: the confirmers see and decide it once the volunteer is
accepted (:func:`open_requests`). An accepted volunteer shows they travel to the tournament
with files, a link or both; a missing proof only warns. A confirmer can give other nights than
those asked (``confirmed_nights``). When they arrive and leave is asked of every volunteer and
stored on the person, not here.

The beds come in blocks (``AccommodationBlock``), which nest: a bed counts toward its block and
every block around it, so a block's beds cap its whole subtree. A block, and the total, has the
same beds each night unless the Blocks tab gives a night its own number. A volunteer's block is
the one picked when they were accepted (``Person.accommodation_block``), else the one their
first role names (in the order of the role list), else the default block. Once a side confirmed
a request its block is frozen on it, so a later role change does not move the bed; the LOC
gets a to-do when the roles then name other blocks (:func:`beds_astray`). A night's bed is
*taken* once a side confirmed it, on the confirmed nights; a request nobody confirmed yet, sent
back, declined or on the waiting list holds no bed. The Overview shows the nights asked for beside the taken beds.

The bed confirmers are those who manage all volunteers and, while the tournament offers beds,
the members of its approver groups. Each confirms for a side (:func:`confirm_side`). In the
regular approval mode everyone is the LOC, and its confirmation is final. In the international
mode a bed needs the LOC and the international side, in either order, unless the role of the
volunteer's block says "LOC confirms beds alone" (:meth:`Ledger.loc_alone`). The final
confirmation sends the saved text "Accommodation confirmed". A confirmation with other nights or
another block than the other side's clears that side's. A confirmation that puts a block (at any
level) or the total over its beds asks the LOC first (:class:`NeedsConfirm`) and is refused to
the international side.

Only the LOC changes a bed confirmed by all it needs. When the LOC confirms it alone the change
is final at once; else it takes the beds at once and waits for the international side, which
can only confirm it early, and it is final by itself after the tournament's hold hours
(``core.people.accommodation_change``). Until then the volunteer sees the bed as it was. A final
change of the nights sends "Accommodation confirmed" again.

A confirmer of either side can put a request on the waiting list for a bed (``core.people.accommodation_waiting_list``),
which mails the volunteer and does not touch the application. It counts in no night, neither as
taken nor as pending; nobody gets a bed automatically. New nights keep the place on the list.

A volunteer who changes their nights after another decision asks again (a new arrival or departure
time does not, as many learn it only later); one whose request was
sent back asks again with their next save. Proof of travel never changes the state.

The proof is deleted with the request (the volunteer unticks "I need a bed", or the application
is deleted) and, for everyone, when the tournament is archived with the site switch
``archive_deletes_data`` on or later through "Delete kept data" (:func:`delete_proofs`).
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
from core.mail.volunteer_texts import send_now, volunteer_mail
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
    """Whether ``person`` may change their request and show their proof on the volunteer page:
    an accepted volunteer of a tournament that offers beds."""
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


def open_requests(tournament):
    """The requests the confirmers see: those of accepted volunteers, and any already decided.
    One sent with an application waits for its decision."""
    return AccommodationRequest.objects.filter(person__tournament=tournament).filter(
        Q(person__status=Person.Status.APPROVED) | ~Q(state=State.ASKED)
    )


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


def prefilled_nights(person) -> list[str]:
    """The nights first ticked for ``person``: those between two days they can help."""
    from core.people.availability import day_picks

    helping = set(day_picks(person))
    return [
        night.key
        for night in offered_nights(person.tournament)
        if {night.day, night.day + _ONE_DAY} <= helping
    ]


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
    """The block ``request``'s bed is in: frozen once a side confirmed (a waiting change's
    block), else the one picked for its volunteer, else their role block, else ``default``.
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
    pks their roles named when the LOC confirmed their bed) leaves out those whose roles still
    name the same blocks: the LOC kept the bed knowing them."""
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


#: The states of a bed the LOC has yet to confirm or decline: its block can still move.
LOC_OPEN = (State.ASKED, State.REWORK, State.WAITLISTED, State.CONFIRMED_INTERNATIONAL)
#: The states of a bed the LOC confirmed: its block stays where the LOC left it.
LOC_CONFIRMED = (State.CONFIRMED_LOCAL, State.CONFIRMED)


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
    """The block ``bed`` is in for :func:`beds_astray`: the frozen one (a waiting change's) once
    a side confirmed it, else the one picked by hand."""
    if bed.state not in CONFIRMED_STATES:
        return bed.person.accommodation_block
    return bed.change_block if bed.changed_at is not None else bed.block


def beds_astray(tournament, people=None) -> list[tuple]:
    """``(request, block, role block names)`` for each bed whose block is :func:`astray`: one the
    LOC has yet to decide (:data:`LOC_OPEN`) whose block was picked by hand when its volunteer
    was accepted (or by the international side's confirmation), and one the LOC confirmed
    (:data:`LOC_CONFIRMED`) whose roles changed since (``role_blocks_seen``). A role change made
    by someone who does not handle beds leaves such a block where it was; the LOC checks it
    (``core.people.todo``). ``people``: only theirs. Empty while the tournament offers no
    beds."""
    if not tournament.accommodation_enabled:
        return []
    beds = AccommodationRequest.objects.filter(
        Q(state__in=LOC_OPEN, person__accommodation_block__isnull=False)
        | Q(state__in=LOC_CONFIRMED),
        person__tournament=tournament,
        person__status=Person.Status.APPROVED,
    ).select_related("person__accommodation_block", "block", "change_block")
    if people is not None:
        beds = beds.filter(person__in=people)
    # A bed the LOC confirmed before the tournament had blocks is in none: nothing to check.
    beds = [(bed, block) for bed in beds.order_by("pk") if (block := _bed_block(bed)) is not None]
    seen = {
        bed.person_id: set(bed.role_blocks_seen)
        for bed, _block in beds
        if bed.state in LOC_CONFIRMED
    }
    found = astray(tournament, {bed.person_id: block.pk for bed, block in beds}, seen)
    return [(bed, block, found[bed.person_id]) for bed, block in beds if bed.person_id in found]


def astray_where(bed, block) -> str:
    """Where an astray ``bed`` is (:func:`beds_astray`), for the to-do and the warnings."""
    if bed.state in LOC_CONFIRMED:
        return f"{block.name}, where the LOC confirmed it"
    return f"{block.name}, a block picked by hand"


def astray_pks(tournament, people) -> set[int]:
    """The pks of ``people`` whose bed is astray now (:func:`beds_astray`)."""
    return {bed.person_id for bed, _block, _names in beds_astray(tournament, people)}


def astray_warnings(tournament, people, before) -> list[str]:
    """A sentence for each of ``people`` whose bed a role change just left astray
    (:func:`beds_astray`): ``before`` holds the person pks astray before it (:func:`astray_pks`)."""
    return [
        f"{bed.person.full_name}'s bed is in {astray_where(bed, block)}, but their roles now "
        f"name {' and '.join(names)}. The LOC gets a to-do to check it."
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
    """One block's (or the total's) beds on a night: ``allocated`` (final) of ``beds`` (None:
    no limit of its own), ``pending`` (asked for, not final yet) and ``taken`` (a side
    confirmed them, which the checks count)."""

    allocated: int
    beds: int | None
    pending: int
    taken: int

    @property
    def over(self) -> bool:
        return self.beds is not None and self.taken > self.beds

    @property
    def full(self) -> bool:
        """The final beds alone go over the beds."""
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

    - ``taken`` / ``total``: the beds a side confirmed, a waiting change's from the moment the
      LOC saved it (the checks against the beds count these);
    - ``allocated`` / ``allocated_total``: the final beds, confirmed by all they need with no
      change waiting;
    - ``pending`` / ``pending_total``: the beds asked for that are not final yet: asked, one
      side's confirmation, and a change waiting out its hold hours (its new nights and block).

    So the beds minus the allocated and the pending ones are those free once all is confirmed.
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
            open_requests(tournament)
            .select_related("person", "international_by", "decided_by", "changed_by")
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
        self.allocated: Counter = Counter()
        self.allocated_total: Counter = Counter()
        self.pending: Counter = Counter()
        self.pending_total: Counter = Counter()
        for request in self.requests:
            taking = held(request)
            if taking is not None:
                self._count(self.taken, self.total, *taking)
            if request.state == State.CONFIRMED and request.changed_at is None:
                self._count(self.allocated, self.allocated_total, *taking)
            elif taking is not None:
                self._count(self.pending, self.pending_total, *taking)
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

    def beds_on(self, block_id, key) -> int | None:
        """The block's beds on the night ``key`` (None: no limit of its own)."""
        return block_beds(self.by_pk[block_id], key)

    def total_on(self, key) -> int:
        """The total beds on the night ``key``."""
        return total_beds(self.tournament, self.blocks, key)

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
        """Whether ``request`` waits for ``side``'s confirmation (the international side's of
        a change the LOC made)."""
        if request.state == State.ASKED:
            return True
        if request.state == State.CONFIRMED:
            return request.changed_at is not None and side == Side.INTERNATIONAL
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
                "cells": [
                    Cell(
                        self.allocated[block.pk, key],
                        block_beds(block, key),
                        self.pending[block.pk, key],
                        self.taken[block.pk, key],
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
                        self.allocated_total[key],
                        self.total_on(key),
                        self.pending_total[key],
                        self.total[key],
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
        for row in self.rows():
            over = [
                f"{night_label(key)} ({cell.taken} of {cell.beds})"
                for key, cell in zip(keys, row["cells"], strict=True)
                if cell.over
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


# --- the volunteer ----------------------------------------------------------------------------


def save_request(
    person, *, nights, note, proof_link=None, proof_note=None, uploads=(), remove=()
) -> tuple[AccommodationRequest, bool]:
    """Save ``person``'s request: the nights, the note, the proof (None keeps its link or note,
    ``uploads`` are added, the files of the pks ``remove`` deleted). Returns the request and
    whether a decision went back to "asked" (the nights changed after one, or it was sent
    back)."""
    request = request_of(person) or AccommodationRequest(person=person)
    nights = sorted(nights)
    reopened = request.pk is not None and (
        request.state == State.REWORK
        or (nights != request.nights and request.state not in (State.ASKED, State.WAITLISTED))
    )
    if reopened:
        _clear(request)
        request.state = State.ASKED
    request.nights, request.note = nights, note
    if proof_link is not None:
        request.proof_link = proof_link
    if proof_note is not None:
        request.proof_note = proof_note
    request.save()
    if remove:
        ProofFile.objects.filter(request=request, pk__in=remove).delete()
    for upload in uploads:
        ProofFile.objects.create(
            request=request, file=upload, original_name=upload.name[:255], size=upload.size
        )
    return request, reopened


def record_bed_request(person, asked: dict | None) -> None:
    """What an application says about a bed: ``asked`` holds the nights and the note, is empty
    for no bed, and None when the form did not ask (nothing changes)."""
    if asked:
        save_request(person, **asked)
    elif asked is not None:
        withdraw(person)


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
    ``mailed`` whether the e-mail went out (None: none was due), ``moved`` when a change of
    only the block moved the bed (no e-mail goes out for it)."""

    final: bool
    mailed: bool | None = None
    moved: bool = False


def _clear(request):
    request.international_by = request.international_at = None
    request.decided_by = request.decided_at = None
    request.block = None
    request.confirmed_nights = []
    request.decision_note = ""
    _drop_change(request)


def _drop_change(request):
    request.change_nights, request.change_block, request.change_note = [], None, ""
    request.changed_by = request.changed_at = None


def confirmed_mail(request, *, dedupe_key=None) -> OutboundEmail:
    """The unsaved "Accommodation confirmed" mail of ``request``, naming its confirmed nights
    (``${nights}``)."""
    return bed_mail(
        request,
        MailTemplate.Purpose.ACCOMMODATION_CONFIRMED,
        dedupe_key=dedupe_key,
        nights=partial(nights_count, request.confirmed_nights),
    )


def bed_mail(request, purpose, **kwargs) -> OutboundEmail:
    """The unsaved mail of ``purpose`` to the volunteer about their bed ``request``."""
    person = request.person
    return volunteer_mail(
        person.tournament,
        purpose,
        reader=person,
        applicant=person,
        page="tournament:volunteer_accommodation",
        **kwargs,
    )


def bed_locked(request, side) -> bool:
    """Whether the LOC confirmed ``request`` for good, so ``side`` cannot touch it."""
    return side != Side.LOCAL and request.state == State.CONFIRMED


def _guard(request, side):
    if bed_locked(request, side):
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
    if side == Side.LOCAL:
        request.role_blocks_seen = role_block_ids(request.person)
    if request.state == State.CONFIRMED:
        return _change(request, ledger, by=by, nights=nights, block_id=block_id, note=note)
    was = request.state
    same = (nights, block_id) == (request.confirmed_nights, request.block_id)
    request.confirmed_nights, request.block_id, request.decision_note = nights, block_id, note
    now = timezone.now()
    if side == Side.LOCAL:
        request.decided_by, request.decided_at = by, now
        other = was == State.CONFIRMED_INTERNATIONAL and same
        final = other or ledger.loc_alone(request, block_id)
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
    return Confirmed(final=True, mailed=send_now(confirmed_mail(request)))


def _change(request, ledger, *, by, nights, block_id, note) -> Confirmed:
    """The LOC changes a bed confirmed by all it needs. The same nights and block as now: any
    change waiting is dropped. The same nights in another block: final at once, with no
    e-mail, as no night's yes or no changes (the LOC tells the volunteer itself). Else the
    change is final at once when the LOC confirms it alone, and otherwise waits for the
    international side (``core.people.accommodation_change``), taking the beds meanwhile.
    Saving it again unchanged (a new note) keeps its hold time."""
    now = timezone.now()
    if (nights, block_id) == (request.confirmed_nights, request.block_id):
        _drop_change(request)
        request.decision_note, request.decided_by, request.decided_at = note, by, now
        request.save()
        return Confirmed(final=True)
    if nights == request.confirmed_nights:
        _drop_change(request)
        request.block_id, request.decision_note = block_id, note
        request.decided_by, request.decided_at = by, now
        request.save()
        return Confirmed(final=True, moved=True)
    again = request.changed_at is not None and (nights, block_id) == (
        request.change_nights,
        request.change_block_id,
    )
    request.change_nights, request.change_block_id, request.change_note = nights, block_id, note
    request.changed_by, request.changed_at = by, request.changed_at if again else now
    if ledger.loc_alone(request, block_id):
        changed = apply_change(request)
        return Confirmed(final=True, mailed=send_now(confirmed_mail(request)) if changed else None)
    request.save()
    return Confirmed(final=False)


def apply_change(request) -> bool:
    """Make the change waiting on ``request`` final and save it: its nights, block and note are
    the bed's, decided by the LOC member who made it. Returns whether the nights changed; the
    caller then tells the volunteer (:func:`confirmed_mail`)."""
    changed = request.change_nights != request.confirmed_nights
    request.confirmed_nights, request.block_id = request.change_nights, request.change_block_id
    request.decision_note = request.change_note
    request.decided_by, request.decided_at = request.changed_by, request.changed_at
    _drop_change(request)
    request.save()
    return changed


def decide(request, state, *, side, by, note=""):
    """Put ``request`` in ``state``, which holds no bed: what was confirmed is cleared."""
    _guard(request, side)
    _clear(request)
    request.state, request.decision_note = state, note
    request.decided_by, request.decided_at = by, timezone.now()
    request.save()


def send_back(request, *, side, by, note):
    """Send ``request`` back to the volunteer with ``note``; their next save asks again."""
    decide(request, State.REWORK, side=side, by=by, note=note)


def decline(request, *, side, by, note=""):
    """Decline ``request``: it holds no bed any more."""
    decide(request, State.DECLINED, side=side, by=by, note=note)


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
UNRETAINED_DETAILS = Q(accommodation__note__gt="")


def blank_details(people) -> None:
    """Blank the note of the requests of ``people``; the nights stay a record."""
    for request in AccommodationRequest.objects.filter(person__in=people):
        request.note = ""
        request.save(update_fields=["note", "updated_at"])
