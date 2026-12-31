"""What a node's page shows of the lines that sit on it, read off the totals."""

from dataclasses import dataclass, field
from decimal import Decimal

from core.locreq.models import ReqDifference, ReqLine, ReqNode
from core.locreq.totals import ZERO, Received, Spread, Tree

_REACH = ReqLine.Reach
_REACH_ORDER = [_REACH.AREAS, _REACH.LEAGUES, _REACH.HERE]
_PLACE_ORDER = [value for value, _label in ReqLine.Place.choices]


@dataclass
class Row:
    """One line with its total over everything it is counted at."""

    line: ReqLine
    total: Decimal
    parts: list[Row] = field(default_factory=list)
    spread: Spread | None = None  # for a line that reaches below its node
    singles: list[ReqDifference] = field(default_factory=list)
    below: list[tuple[ReqNode, Decimal]] = field(default_factory=list)  # what areas below add


@dataclass
class Group:
    title: str
    reach: str
    place: str
    rows: list[Row] = field(default_factory=list)


def _title(node: ReqNode, reach: str, place: str) -> str:
    if node.is_area:
        return "Lines"
    if reach == _REACH.AREAS:
        return "For every competition area below"
    where = ReqLine.Place(place).label
    if reach == _REACH.LEAGUES:
        return f"For every league below · {where}"
    return where if node.kind == ReqNode.Kind.LEAGUE else f"Needed once for {node.name} · {where}"


def passing(tree: Tree, node: ReqNode) -> list[Received]:
    """The lines of nodes above that are counted below ``node``, not at it: a level or league
    can give its own number for everything of its own that such a line reaches."""
    if node.is_area:
        return []
    out = []
    for owner in reversed(tree.ancestors(node)):
        for line in tree.lines_of(owner):
            receivers = tree.receivers(line)
            if node in receivers or not tree.can_differ(line, node):
                continue
            found = tree.difference_at(line, node)
            below = [r for r in receivers if node in tree.ancestors(r)]
            out.append(
                Received(
                    line=line,
                    owner=owner,
                    node=node,
                    quantity=tree.quantity_at(line, node),
                    total=sum((tree.total_at(line, r) for r in below), ZERO),
                    own=tree.differences.get((line.pk, node.pk, 0)),
                    set_by=found[1] if found else None,
                    singles=[],
                )
            )
    return out


def own_groups(tree: Tree, node: ReqNode) -> list[Group]:
    """The lines of ``node`` by where they are counted and needed, parts under their line."""
    groups: dict[tuple[str, str], Group] = {}
    variants = tree.variants(node) if node.is_area else []
    row = None
    for line in tree.lines_of(node):
        if line.parent_id:
            row.parts.append(Row(line=line, total=tree.total(line)))
            continue
        row = Row(
            line=line,
            total=tree.total(line),
            spread=None if node.is_area or line.reach == _REACH.HERE else tree.spread(line),
            singles=tree.singles(line, node),
            below=[
                (variant, quantity)
                for variant in variants
                if (quantity := tree.variant_quantity(line, variant)) is not None
            ],
        )
        key = (line.reach, line.place)
        if key not in groups:
            groups[key] = Group(title=_title(node, *key), reach=key[0], place=key[1])
        groups[key].rows.append(row)
    return sorted(
        groups.values(),
        key=lambda g: (_REACH_ORDER.index(g.reach), _PLACE_ORDER.index(g.place)),
    )
