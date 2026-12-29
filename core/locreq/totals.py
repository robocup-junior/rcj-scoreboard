"""The tree of one tournament's venue requirements, and what its lines add up to.

``load`` reads everything in five queries; the rest of this module only computes. Nothing
counted is stored: a total is the line's quantity (or the difference a node set) times what its
basis counts there, divided by ``per_n`` and rounded up, plus the spare. Pieces round up to whole
ones; metres and square metres to the hundredth a quantity is stored with.

Where a line is counted (``receivers``):

* a line of a competition area: at that area;
* reach "here": at its node;
* reach "leagues": at every league below its node;
* reach "areas": at every competition area of every league below its node.

An area below an area is the same area used another way (another division plays on it, a
practice copy). The lines of the area above are not counted again for it: it adds to a line
only where a difference gives it a number of its own. That number is counted inside the area
above, rounded up on its own, and the spare is added once for both.
"""

from dataclasses import dataclass, field
from decimal import ROUND_CEILING, ROUND_HALF_UP, Context, Decimal
from fractions import Fraction
from math import ceil

from core.locreq.models import ReqDifference, ReqLine, ReqNode, ReqTeamEstimate

ZERO = Decimal(0)
_CENT = Decimal("0.01")
# The largest numbers the fields take multiply to more digits than the default 28, which
# ``quantize`` refuses with an error.
_WIDE = Context(prec=60)
_B = ReqLine.Basis
_K = ReqNode.Kind


@dataclass
class Tree:
    """Every node, estimate, line and difference of one tournament, indexed."""

    tournament: object
    nodes: dict[int, ReqNode] = field(default_factory=dict)
    kids: dict[int | None, list[ReqNode]] = field(default_factory=dict)
    estimates: dict[int, list[ReqTeamEstimate]] = field(default_factory=dict)
    tagged: dict[int, list[ReqTeamEstimate]] = field(default_factory=dict)
    lines: list[ReqLine] = field(default_factory=list)
    lines_by_pk: dict[int, ReqLine] = field(default_factory=dict)
    differences: dict[tuple[int, int, int], ReqDifference] = field(default_factory=dict)
    # (line, area) -> the differences of its single areas, by their number
    single_differences: dict[tuple[int, int], list[ReqDifference]] = field(default_factory=dict)
    _totals: dict[tuple[int, int], Decimal] = field(default_factory=dict)

    # --- the tree ------------------------------------------------------------------------------

    @property
    def root(self) -> ReqNode | None:
        roots = self.kids.get(None)
        return roots[0] if roots else None

    @property
    def days(self) -> int:
        return (self.tournament.end_date - self.tournament.start_date).days + 1

    def children(self, node: ReqNode) -> list[ReqNode]:
        return self.kids.get(node.pk, [])

    def parent(self, node: ReqNode) -> ReqNode | None:
        return self.nodes.get(node.parent_id)

    def ancestors(self, node: ReqNode) -> list[ReqNode]:
        """The nodes above ``node``, nearest first."""
        out = []
        while (node := self.parent(node)) is not None:
            out.append(node)
        return out

    def walk(self, node: ReqNode | None = None, depth: int = 0):
        """``(node, depth)`` of ``node`` (the root by default) and everything below it."""
        node = node or self.root
        if node is None:
            return
        yield node, depth
        for child in self.children(node):
            yield from self.walk(child, depth + 1)

    def league_of(self, node: ReqNode) -> ReqNode | None:
        """The league ``node`` is or belongs to; None for a level."""
        for candidate in (node, *self.ancestors(node)):
            if candidate.kind == _K.LEAGUE:
                return candidate
        return None

    def holder(self, node: ReqNode) -> ReqNode:
        """``node`` itself, or for a competition area the league it belongs to."""
        return self.league_of(node) or node

    def leagues_below(self, node: ReqNode) -> list[ReqNode]:
        return [n for n, _ in self.walk(node) if n.kind == _K.LEAGUE]

    def areas(self, league: ReqNode) -> list[ReqNode]:
        """The competition areas of a league (not the ones built differently below them)."""
        return [n for n in self.children(league) if n.is_area]

    def variants(self, area: ReqNode) -> list[ReqNode]:
        return [n for n in self.children(area) if n.is_area]

    def is_variant(self, node: ReqNode) -> bool:
        parent = self.parent(node)
        return node.is_area and parent is not None and parent.is_area

    # --- what a basis counts -------------------------------------------------------------------

    def fields(self, node: ReqNode) -> int:
        """How many single competition areas there are at ``node`` or below it.

        An area below an area is the same area used another way, so it is not counted again.
        """
        if node.is_area:
            return node.count
        return sum(n.count for n, _ in self.walk(node) if n.is_area and not self.is_variant(n))

    def _estimates(self, node: ReqNode) -> list[ReqTeamEstimate]:
        if node.is_area:
            return self.tagged.get(node.pk) or self.estimates.get(self.league_of(node).pk, [])
        return [e for league in self.leagues_below(node) for e in self.estimates.get(league.pk, [])]

    def teams(self, node: ReqNode) -> int:
        """Expected teams: of an area's divisions, of a league, or of every league below."""
        return sum(e.teams_expected for e in self._estimates(node))

    def members(self, node: ReqNode) -> int:
        """Expected people: each division's teams times its average team size, as whole people."""
        return sum(
            int((e.teams_expected * e.members_per_team).quantize(Decimal(1), ROUND_HALF_UP))
            for e in self._estimates(node)
        )

    def count(self, basis: str, place: ReqNode) -> int:
        """What one of ``basis`` multiplies by at ``place``."""
        if basis == _B.AREA:
            return self.fields(place)
        if basis == _B.TEAM:
            return self.teams(place)
        if basis == _B.MEMBER:
            return self.members(place)
        if basis == _B.DAY:
            return self.days
        return 1

    # --- lines ---------------------------------------------------------------------------------

    def owner(self, line: ReqLine) -> ReqNode:
        return self.nodes[line.node_id]

    def receivers(self, line: ReqLine) -> list[ReqNode]:
        """The nodes ``line`` is counted at."""
        owner = self.owner(line)
        if owner.is_area or line.reach == ReqLine.Reach.HERE:
            return [owner]
        leagues = self.leagues_below(owner)
        if line.reach == ReqLine.Reach.LEAGUES:
            return leagues
        return [area for league in leagues for area in self.areas(league)]

    def difference_at(self, line: ReqLine, node: ReqNode) -> tuple[ReqDifference, ReqNode] | None:
        """The difference that holds for ``line`` at ``node``, and the node that set it: the
        nearest one from ``node`` up to (not including) the line's own node."""
        for candidate in (node, *self.ancestors(node)):
            if candidate.pk == line.node_id:
                break
            found = self.differences.get((line.pk, candidate.pk, 0))
            if found is not None:
                return found, candidate
        return None

    def can_differ(self, line: ReqLine, node: ReqNode, field_no: int = 0) -> bool:
        """Whether ``node`` (or its single area ``field_no``) can differ from ``line``.

        A node below the line's own that the line reaches or passes through can; so can an area
        below an area the line is counted at. A single area can for a line counted per area,
        at the line's own area too.
        """
        receivers = self.receivers(line)
        counted_here = node in receivers or (
            self.is_variant(node) and self.parent(node) in receivers and not line.parent_id
        )
        if field_no:
            return (
                counted_here and node.is_area and line.basis == _B.AREA and field_no <= node.count
            )
        if node.pk == line.node_id:
            return False
        if counted_here:
            return True
        above = {n.pk for receiver in receivers for n in self.ancestors(receiver)}
        return node.pk in above and line.node_id in {n.pk for n in self.ancestors(node)}

    def quantity_at(self, line: ReqLine, node: ReqNode) -> Decimal | None:
        """The quantity ``line`` has at ``node``; None where it is not needed."""
        found = self.difference_at(line, node)
        if found is None:
            return line.quantity
        return None if found[0].not_needed else found[0].quantity

    def _units(self, line: ReqLine, quantity: Decimal | None, place: ReqNode, receiver: ReqNode):
        """``quantity`` times what the line's basis counts at ``place``, before ``per_n``."""
        if line.parent_id:
            if quantity is None:
                return ZERO
            return quantity * self.total_at(self.lines_by_pk[line.parent_id], receiver)
        if singles := self.singles(line, place):
            # One by one: a single area may differ from the others.
            units = (quantity or ZERO) * (place.count - len(singles))
            return units + sum((s.quantity for s in singles if not s.not_needed), ZERO)
        return ZERO if quantity is None else quantity * self.count(line.basis, place)

    def variant_quantity(self, line: ReqLine, variant: ReqNode) -> Decimal | None:
        own = self.differences.get((line.pk, variant.pk, 0))
        return None if own is None or own.not_needed else own.quantity

    def total_at(self, line: ReqLine, receiver: ReqNode) -> Decimal:
        """What ``line`` adds at one node it is counted at, spare included; 0 where it is not
        needed."""
        key = (line.pk, receiver.pk)
        if key not in self._totals:
            self._totals[key] = self._total_at(line, receiver)
        return self._totals[key]

    def _total_at(self, line: ReqLine, receiver: ReqNode) -> Decimal:
        quantity = self.quantity_at(line, receiver)
        places = [(receiver, quantity)]
        if line.parent_id:
            if not self.total_at(self.lines_by_pk[line.parent_id], receiver):
                return ZERO
        elif receiver.is_area:
            places += [
                (variant, self.variant_quantity(line, variant))
                for variant in self.variants(receiver)
            ]
        if not any(self._needs(line, q, place) for place, q in places):
            return ZERO
        counted = sum((self.counted(line, q, place, receiver) for place, q in places), ZERO)
        return counted + line.spare

    def counted(self, line: ReqLine, quantity, place: ReqNode, receiver: ReqNode) -> Decimal:
        """The rounded-up count of ``line`` at one place, without the spare."""
        units = self._units(line, quantity, place, receiver)
        if line.unit == ReqLine.Unit.PIECES:
            return Decimal(ceil(Fraction(units) / line.per_n))
        return (units / line.per_n).quantize(_CENT, rounding=ROUND_CEILING, context=_WIDE)

    def singles(self, line: ReqLine, node: ReqNode) -> list[ReqDifference]:
        """The differences of single competition areas of ``node`` (the 2nd of 4)."""
        if line.basis != _B.AREA or not node.is_area:
            return []
        stored = self.single_differences.get((line.pk, node.pk), ())
        return [single for single in stored if single.field_no <= node.count]

    def total(self, line: ReqLine) -> Decimal:
        return sum((self.total_at(line, node) for node in self.receivers(line)), ZERO)

    def _needs(self, line: ReqLine, quantity: Decimal | None, place: ReqNode) -> bool:
        """Whether ``place`` needs the line at all: a single area with a number, or the place's
        own number while not every one of its areas is taken out one by one."""
        singles = self.singles(line, place)
        if any(not s.not_needed for s in singles):
            return True
        return quantity is not None and (not singles or len(singles) < place.count)

    def parts(self, line: ReqLine) -> list[ReqLine]:
        return [part for part in self.lines if part.parent_id == line.pk]

    def lines_of(self, node: ReqNode) -> list[ReqLine]:
        """The lines that sit on ``node``, a part right after its line."""
        out = []
        for line in self.lines:
            if line.node_id == node.pk and not line.parent_id:
                out.extend((line, *self.parts(line)))
        return out

    # --- a line seen from a node it reaches ----------------------------------------------------

    def received(self, node: ReqNode) -> list[Received]:
        """The lines of nodes above that are counted at ``node``, farthest owner first. For an
        area built differently, the lines of the area above it."""
        if self.is_variant(node):
            area = self.parent(node)
            # No parts: a part follows its line here and cannot differ on its own.
            lines = [r.line for r in self.received(area) if not r.line.parent_id] + [
                line for line in self.lines_of(area) if not line.parent_id
            ]
            return [self._received(line, node, area) for line in lines]
        if node.kind == _K.LEAGUE:
            reach = ReqLine.Reach.LEAGUES
        elif node.is_area:
            reach = ReqLine.Reach.AREAS
        else:
            return []
        out = []
        for owner in reversed(self.ancestors(node)):
            out.extend(
                self._received(line, node, node)
                for line in self.lines_of(owner)
                if line.reach == reach
            )
        return out

    def _received(self, line: ReqLine, node: ReqNode, receiver: ReqNode) -> Received:
        own = self.differences.get((line.pk, node.pk, 0))
        if node is receiver:
            found = self.difference_at(line, node)
            set_by = found[1] if found else None
            quantity = self.quantity_at(line, node)
            total = self.total_at(line, node)
        else:  # the same area used another way: what it adds to the area's total
            set_by = node if own else None  # a number from above does not hold here
            quantity = self.variant_quantity(line, node)
            total = self.counted(line, quantity, node, receiver)
        return Received(
            line=line,
            owner=self.owner(line),
            node=node,
            quantity=quantity,
            total=total,
            own=own,
            set_by=set_by,
            singles=self.singles(line, node),
        )

    def spread(self, line: ReqLine) -> Spread:
        """Where a line that reaches below its node is counted, and who differs from it."""
        reached = self.receivers(line)
        differing, not_needed = [], []
        for node in reached:
            quantity = self.quantity_at(line, node)
            if quantity is None:
                not_needed.append(node)
            elif quantity != line.quantity:
                differing.append((node, quantity))
        return Spread(reached=reached, differing=differing, not_needed=not_needed)


@dataclass(frozen=True)
class Received:
    """A line of a node above, as ``node`` gets it."""

    line: ReqLine
    owner: ReqNode
    node: ReqNode
    quantity: Decimal | None  # None: not needed here
    total: Decimal
    own: ReqDifference | None  # the difference ``node`` itself set
    set_by: ReqNode | None  # the node whose difference holds here
    singles: list[ReqDifference]  # differences of single areas of ``node``

    @property
    def differs(self) -> bool:
        return self.quantity is not None and self.quantity != self.line.quantity

    @property
    def not_needed(self) -> bool:
        return self.quantity is None


@dataclass(frozen=True)
class Spread:
    reached: list[ReqNode]
    differing: list[tuple[ReqNode, Decimal]]
    not_needed: list[ReqNode]


def load(tournament) -> Tree:
    tree = Tree(tournament=tournament)
    for node in ReqNode.objects.filter(tournament=tournament).order_by("position", "id"):
        tree.nodes[node.pk] = node
        tree.kids.setdefault(node.parent_id, []).append(node)
    by_pk = {}
    for estimate in ReqTeamEstimate.objects.filter(node__tournament=tournament):
        by_pk[estimate.pk] = estimate
        tree.estimates.setdefault(estimate.node_id, []).append(estimate)
    through = ReqNode.divisions.through.objects.filter(reqnode__tournament=tournament)
    for area_id, estimate_id in through.values_list("reqnode_id", "reqteamestimate_id"):
        tree.tagged.setdefault(area_id, []).append(by_pk[estimate_id])
    tree.lines = list(
        ReqLine.objects.filter(node__tournament=tournament).select_related("item__type")
    )
    tree.lines_by_pk = {line.pk: line for line in tree.lines}
    for line in tree.lines:
        if line.parent_id:
            line.parent = tree.lines_by_pk[line.parent_id]  # its counting names the line's item
    stored = ReqDifference.objects.filter(node__tournament=tournament).order_by("field_no")
    for difference in stored:
        tree.differences[(difference.line_id, difference.node_id, difference.field_no)] = difference
        if difference.field_no:
            key = (difference.line_id, difference.node_id)
            tree.single_differences.setdefault(key, []).append(difference)
    return tree
