"""The order list: what the organizers have to get, added up over every league.

One row per item and unit; a row says how much of it each specification ("8 ports") asks for. A league-specific line gets a row of its own for every league it is
counted at, named after that league ("HSL goal"): two leagues' goals are different things to
buy. Lines a league brings itself stay out.
"""

from dataclasses import dataclass, field
from decimal import Decimal

from core.locreq.models import ReqItem, ReqLine, ReqNode, ReqOrderStatus
from core.locreq.totals import ZERO, Tree

_UNIT_NOTE = {
    ReqLine.Unit.METRES: " (in metres)",
    ReqLine.Unit.SQUARE_METRES: " (in square metres)",
}


@dataclass
class OrderRow:
    item: ReqItem
    unit: str
    node: ReqNode | None  # whose it is, for a league-specific row
    total: Decimal = ZERO
    shares: dict[int, Decimal] = field(default_factory=dict)  # by league or level
    kinds: dict[str, Decimal] = field(default_factory=dict)  # by specification
    status: ReqOrderStatus | None = None

    @property
    def key(self) -> str:
        """Names the row in a form: item, unit and node."""
        return f"{self.item.pk}:{self.unit}:{self.node.pk if self.node else 0}"

    @property
    def name(self) -> str:
        name = self.item.name
        if self.node is not None:
            name = f"{self.node.short_name or self.node.name} {name[:1].lower()}{name[1:]}"
        return name + _UNIT_NOTE.get(self.unit, "")

    @property
    def kind_list(self) -> list[tuple[str, Decimal]]:
        """The total by specification, when a line gives one; what gives none comes last."""
        if not any(self.kinds):
            return []
        return sorted(self.kinds.items(), key=lambda kind: (not kind[0], kind[0].lower()))


def order_rows(tree: Tree) -> list[OrderRow]:
    """The rows with something to get, by item type and name."""
    rows: dict[tuple[int, str, int | None], OrderRow] = {}
    for line in tree.lines:
        if line.provider != ReqLine.Provider.ORGANIZERS:
            continue
        for receiver in tree.receivers(line):
            total = tree.total_at(line, receiver)
            if not total:
                continue
            holder = tree.holder(receiver)
            whose = holder if line.league_specific else None
            key = (line.item_id, line.unit, whose.pk if whose else None)
            row = rows.get(key)
            if row is None:
                row = rows[key] = OrderRow(item=line.item, unit=line.unit, node=whose)
            row.total += total
            row.shares[holder.pk] = row.shares.get(holder.pk, ZERO) + total
            kind = line.specification.strip()
            row.kinds[kind] = row.kinds.get(kind, ZERO) + total
    statuses = ReqOrderStatus.objects.filter(item__tournament=tree.tournament)
    for status in statuses:
        row = rows.get((status.item_id, status.unit, status.node_id))
        if row is not None:
            row.status = status
    return sorted(rows.values(), key=lambda r: (r.item.type.position, r.item.type.name, r.name))
