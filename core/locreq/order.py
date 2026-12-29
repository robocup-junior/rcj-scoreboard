"""The order list: what the organizers have to get, added up over every league.

One row per item, unit and size or kind (a line's specification): tables of two sizes are two
things to buy, each with its own ticks. A league-specific line gets a row of its own for every
league it is counted at, named after that league ("HSL goal"): two leagues' goals are different
things to buy. Lines a league brings itself stay out.
"""

import hashlib
from dataclasses import dataclass, field
from decimal import Decimal

from core.locreq.models import ReqItem, ReqLine, ReqNode, ReqOrderStatus
from core.locreq.totals import ZERO, Tree

_UNIT_NOTE = {
    ReqLine.Unit.METRES: " (in metres)",
    ReqLine.Unit.SQUARE_METRES: " (in square metres)",
}


def kind(specification: str) -> str:
    """What tells two sizes or kinds apart: the text without needless spaces, in any case."""
    return " ".join(specification.split()).casefold()


@dataclass
class OrderRow:
    item: ReqItem
    unit: str
    node: ReqNode | None  # whose it is, for a league-specific row
    specification: str = ""  # the size or kind, as the first line with it wrote it
    total: Decimal = ZERO
    shares: dict[int, Decimal] = field(default_factory=dict)  # by league or level
    status: ReqOrderStatus | None = None

    @property
    def kind(self) -> str:
        return kind(self.specification)

    @property
    def key(self) -> str:
        """Names the row in a form and in a link: item, unit, node and kind."""
        digest = hashlib.sha256(self.kind.encode()).hexdigest()[:10] if self.kind else "0"
        return f"{self.item.pk}-{self.unit}-{self.node.pk if self.node else 0}-{digest}"

    @property
    def name(self) -> str:
        name = self.item.name
        if self.node is not None:
            name = f"{self.node.short_name or self.node.name} {name[:1].lower()}{name[1:]}"
        return name + _UNIT_NOTE.get(self.unit, "")

    @property
    def title(self) -> str:
        """The row as a message names it: with its size or kind."""
        return f"{self.name} ({self.specification})" if self.specification else self.name

    def ticked_for(self, step: str) -> Decimal | None:
        """The total the row had when ``step`` was ticked; None when it is not ticked."""
        return getattr(self.status, f"{step}_total", None) if self.status else None

    def more_since(self, step: str) -> Decimal | None:
        """How much the row has grown since ``step`` was ticked; None when it has not."""
        was = self.ticked_for(step)
        return self.total - was if was is not None and self.total > was else None

    @property
    def acquired_more(self) -> Decimal | None:
        return self.more_since("acquired")

    @property
    def set_up_more(self) -> Decimal | None:
        return self.more_since("set_up")


def order_rows(tree: Tree) -> list[OrderRow]:
    """The rows with something to get, by item type, name and kind."""
    rows: dict[tuple[int, str, str, int | None], OrderRow] = {}
    for line in tree.lines:
        if line.provider != ReqLine.Provider.ORGANIZERS:
            continue
        for receiver in tree.receivers(line):
            total = tree.total_at(line, receiver)
            if not total:
                continue
            holder = tree.holder(receiver)
            whose = holder if line.league_specific else None
            key = (line.item_id, line.unit, kind(line.specification), whose.pk if whose else None)
            row = rows.get(key)
            if row is None:
                row = rows[key] = OrderRow(
                    item=line.item,
                    unit=line.unit,
                    node=whose,
                    specification=" ".join(line.specification.split()),
                )
            row.total += total
            row.shares[holder.pk] = row.shares.get(holder.pk, ZERO) + total
    statuses = ReqOrderStatus.objects.filter(item__tournament=tree.tournament)
    for status in statuses:
        row = rows.get((status.item_id, status.unit, status.kind, status.node_id))
        if row is not None:
            row.status = status
    return sorted(
        rows.values(), key=lambda r: (r.item.type.position, r.item.type.name, r.name, r.kind)
    )
