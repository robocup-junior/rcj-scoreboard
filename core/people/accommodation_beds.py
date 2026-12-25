"""The beds of a tournament's accommodation: the blocks they come in and how many are taken each
night (:class:`Ledger`).

The blocks (``AccommodationBlock``) nest: a bed counts toward its block and
every block around it, so a block's beds cap its whole subtree. A block, and the total, has the
same beds each night unless the Blocks tab gives a night its own number. A volunteer's block is
the one picked when they were accepted (``Person.accommodation_block``), else the one their
first role names (in the order of the role list), else the default block. Once a side confirmed
a request its block is frozen on it, so a later role change does not move the bed; the LOC
gets a to-do when the roles then name other blocks (:func:`beds_astray`). A night's bed is
*taken* once a side confirmed it, on the confirmed nights; a request nobody confirmed yet, sent
back or declined holds no bed. The Overview shows the nights asked for beside the taken beds.
"""

from collections import Counter
from dataclasses import dataclass

from django.db.models import Prefetch, Q

from core.concurrency import snapshot_token
from core.people.accommodation import (
    CONFIRMED_STATES,
    State,
    held,
    joined,
    night_label,
    offered_nights,
)
from core.people.accommodation_models import AccommodationBlock, AccommodationRequest
from core.people.approval_models import ApprovalMode, Side
from core.people.models import Person, Role, RoleAssignment

#: The posted block of an acceptance that leaves the bed to the volunteer's roles.
ROLE_BLOCK = "role"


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


def role_blocks(tournament, rank) -> dict[int, int]:
    """Person pk → the block of their first role (in the role list's order, ``rank``) that
    names one; a person missing here sleeps in the default block."""
    assignments = RoleAssignment.objects.filter(
        role__tournament=tournament, role__accommodation_block__isnull=False
    )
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


#: The states of a bed the LOC has yet to confirm or decline: its block can still move.
LOC_OPEN = (State.ASKED, State.REWORK, State.CONFIRMED_INTERNATIONAL)
#: The states of a bed the LOC confirmed: its block stays where the LOC left it.
LOC_CONFIRMED = (State.CONFIRMED_LOCAL, State.CONFIRMED)


def named_blocks(people) -> dict[int, set[int]]:
    """Person pk → the pks of the blocks their roles name, for those of ``people`` (person pks)
    whose roles name one."""
    named: dict[int, set[int]] = {}
    for person_id, block_id in RoleAssignment.objects.filter(
        person_id__in=people, role__accommodation_block__isnull=False
    ).values_list("person_id", "role__accommodation_block_id"):
        named.setdefault(person_id, set()).add(block_id)
    return named


def beds_astray(tournament, people=None) -> list[tuple]:
    """``(request, block, role block names)`` for each bed that is astray: its block matches none
    of the blocks its volunteer's roles name (none: the default block), so it is none of them and
    lies inside none and around none.

    Only two kinds of bed can be: one the LOC has yet to decide (:data:`LOC_OPEN`) whose block was
    picked by hand when its volunteer was accepted (or by the international side's
    confirmation), and one the LOC confirmed (:data:`LOC_CONFIRMED`) whose roles changed since
    (``role_blocks_seen``): the LOC kept the bed knowing the others. A role change made by
    someone who does not handle beds leaves such a block where it was; the LOC checks it
    (``core.people.todo``). ``people``: only theirs. Empty while the tournament offers no
    beds."""
    if not tournament.accommodation_enabled:
        return []
    beds = AccommodationRequest.objects.filter(
        Q(state__in=LOC_OPEN, person__accommodation_block__isnull=False)
        | Q(state__in=LOC_CONFIRMED),
        person__tournament=tournament,
        person__status=Person.Status.APPROVED,
    ).select_related("person")
    if people is not None:
        beds = beds.filter(person__in=people)
    # A bed the LOC confirmed before the tournament had blocks is in none: nothing to check.
    beds = [bed for bed in beds.order_by("pk") if block_of(bed, {}) is not None]
    if not beds:
        return []
    blocks = {block.pk: block for block in AccommodationBlock.objects.filter(tournament=tournament)}
    parent = {pk: block.parent_id for pk, block in blocks.items()}
    default = {pk for pk, block in blocks.items() if block.is_default}
    named = named_blocks([bed.person_id for bed in beds])
    found = []
    for bed in beds:
        theirs = named.get(bed.person_id, set())
        if bed.state in LOC_CONFIRMED and theirs == set(bed.role_blocks_seen):
            continue
        theirs = theirs or default
        block = blocks[block_of(bed, {})]
        around = _chain(parent, block.pk)
        if theirs and not any(pk in around or block.pk in _chain(parent, pk) for pk in theirs):
            found.append((bed, block, sorted(blocks[pk].name for pk in theirs)))
    return found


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

    - ``taken``: the beds a side confirmed, a waiting change's from the moment the LOC saved it
      (the checks against the beds count these);
    - ``allocated``: the final beds, confirmed by all they need with no change waiting;
    - ``pending``: the beds asked for that are not final yet: asked, one side's confirmation,
      and a change waiting out its hold hours (its new nights and block).

    Each is keyed by the block's pk and the night; the total is the block ``None`` around all
    blocks.
    So the beds minus the allocated and the pending ones are those free once all is confirmed.
    """

    def __init__(self, tournament):
        self.tournament = tournament
        self.nights = offered_nights(tournament)
        self.blocks = block_tree(tournament)
        self.by_pk = {block.pk: block for block in self.blocks}
        self.names = {block.pk: block.name for block in self.blocks}
        self.parent = {block.pk: block.parent_id for block in self.blocks}
        self.default = next((block.pk for block in self.blocks if block.is_default), None)
        self.rank = role_rank(tournament)
        self.requests = list(
            AccommodationRequest.objects.filter(person__tournament=tournament)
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
        by_person = role_blocks(tournament, self.rank)
        self.block_of = {
            request.pk: block_of(request, by_person, self.default) for request in self.requests
        }
        self.taken: Counter = Counter()
        self.allocated: Counter = Counter()
        self.pending: Counter = Counter()
        for request in self.requests:
            taking = held(request)
            if taking is not None:
                self._count(self.taken, *taking)
            if request.state == State.CONFIRMED and request.changed_at is None:
                self._count(self.allocated, *taking)
            elif taking is not None:
                self._count(self.pending, *taking)
            elif request.state == State.ASKED:
                self._count(self.pending, self.block_of[request.pk], request.nights)

    def chain(self, block_id) -> list[int | None]:
        """``block_id`` and every block around it, innermost first, then the total (None)."""
        return [*_chain(self.parent, block_id), None]

    def _count(self, counts, block_id, nights):
        counts.update((pk, night) for pk in self.chain(block_id) for night in nights)

    def beds_on(self, block_id, key) -> int | None:
        """The block's beds on the night ``key``: its own number for that night, else its beds
        each night (None: no limit of its own). The total's fall back to the beds of the
        top-level blocks that night together."""
        if block_id is not None:
            block = self.by_pk[block_id]
            return block.night_beds.get(key, block.beds)
        tour = self.tournament
        beds = tour.accommodation_night_beds.get(key, tour.accommodation_total_beds)
        if beds is not None:
            return beds
        return sum(self.beds_on(pk, key) or 0 for pk, around in self.parent.items() if not around)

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
        chain = _chain(self.parent, block_id)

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
        rows = [
            {
                "name": block.name,
                "depth": block.depth,
                "default": block.is_default,
                "cells": self._cells(block.pk),
            }
            for block in self.blocks
        ]
        return [*rows, {"name": "Total", "total": True, "cells": self._cells(None)}]

    def _cells(self, block_id) -> list[Cell]:
        return [
            Cell(
                self.allocated[block_id, night.key],
                self.beds_on(block_id, night.key),
                self.pending[block_id, night.key],
                self.taken[block_id, night.key],
            )
            for night in self.nights
        ]

    def over_by_level(self, request, block_id, nights) -> list[dict[str, str]]:
        """For each block of the chain of ``block_id`` (innermost first), then the total: the
        nights of ``nights`` that confirming ``request`` there would take over its beds, each
        with its line ``Soccer, Sat 10 - Sun 11 Apr: 1 bed over (31 of 30)``. A night the request
        already takes in that block adds no bed."""
        taken_block, taken_nights = held(request) or (None, [])
        taken_in = self.chain(taken_block)
        levels = []
        for pk in self.chain(block_id):
            lines = {}
            for night in nights:
                beds, taken = self.beds_on(pk, night), self.taken[pk, night] + 1
                if beds is None or taken <= beds or (pk in taken_in and night in taken_nights):
                    continue
                excess = taken - beds
                lines[night] = (
                    f"{self.names.get(pk, 'Total')}, {night_label(night)}: "
                    f"{excess} bed{'s' * (excess != 1)} over ({taken} of {beds})"
                )
            levels.append(lines)
        return levels

    def over(self, request, block_id, nights) -> list[str]:
        """The lines of :meth:`over_by_level`, a block after the other."""
        levels = self.over_by_level(request, block_id, nights)
        return [line for lines in levels for line in lines.values()]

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
                said.append(f"More beds are confirmed than the total on {joined(over)}.")
            else:
                said.append(f"Block {row['name']} is over its beds on {joined(over)}.")
        return said


def decision_token(request, ledger) -> str:
    """The token of what a confirmer decides on: the state of ``request``, its nights, times and
    block, and the change waiting on it (``core.concurrency``)."""
    return snapshot_token(
        request,
        [
            request.state,
            request.nights,
            request.arrival_at,
            request.departure_at,
            request.confirmed_nights,
            ledger.block_of[request.pk],
            request.change_nights,
            request.change_block_id,
        ],
    )


def roles_label(person) -> str:
    """``Soccer: Referee, Rescue: Judge``: the roles ``person`` has (assignments prefetched)."""
    return ", ".join(assignment.role.label for assignment in person.assignments.all())


def to_confirm(ledger, side) -> int:
    """How many of the ledger's requests wait for ``side``'s confirmation."""
    return sum(1 for request in ledger.requests if ledger.waits_for(request, side))
