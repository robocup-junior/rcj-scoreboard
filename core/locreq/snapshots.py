"""A copy of one node's list, kept as it was: last year's list, the list at the deadline.

The copy is plain JSON a template prints without the live rows: items by name, numbers as
text, totals as they were counted when it was taken, and with each line the single competition
areas that differed and what the same areas built another way added. A level's or league's own
lines sit under the headings this year's page has (``page.own_groups``), by how far each line
reached when the copy was taken.
"""

from core.locreq.models import ReqDifference, ReqLine, ReqNode, ReqSnapshot
from core.locreq.page import own_groups
from core.locreq.text import amount, plain
from core.locreq.totals import Received, Tree


def _singles(line: ReqLine, singles: list[ReqDifference]) -> list[dict]:
    """The single competition areas that differed: "No. 2: not needed"."""
    return [
        {
            "no": single.field_no,
            "text": "not needed" if single.not_needed else amount(single.quantity, line.unit),
        }
        for single in singles
    ]


def _below(tree: Tree, line: ReqLine, area: ReqNode) -> list[dict]:
    """What the same areas built another way add to ``line``: "Finals adds 1", and the single
    areas of them that differ. ``adds`` is empty where only single areas add something."""
    if not area.is_area or line.parent_id:
        return []
    found = []
    for variant in tree.variants(area):
        quantity = tree.variant_quantity(line, variant)
        singles = _singles(line, tree.singles(line, variant))
        if quantity is not None or singles:
            adds = "" if quantity is None else amount(quantity, line.unit)
            found.append({"name": variant.name, "adds": adds, "singles": singles})
    return found


def _line(tree: Tree, line: ReqLine) -> dict:
    owner = tree.owner(line)
    return {
        "item": line.item.name,
        "specification": line.specification,
        "counting": line.counting,
        "provider": line.provider,
        "priority": line.get_priority_display(),
        "total": amount(tree.total(line), line.unit),
        "singles": _singles(line, tree.singles(line, owner)),
        "below": _below(tree, line, owner),
        "parts": [_line(tree, part) for part in tree.parts(line)],
    }


def _received(tree: Tree, node: ReqNode) -> list[dict]:
    """The lines of the levels and the league above, as ``node`` got them: with its own number
    where it differed."""
    return [_from_above(tree, row) for row in tree.received(node)]


def _from_above(tree: Tree, row: Received) -> dict:
    line = row.line
    return {
        "item": line.item.name,
        "specification": line.specification,
        "from": row.owner.name,
        "part": bool(line.parent_id),
        "counting": "Not needed" if row.not_needed else line.counting_of(row.quantity),
        "provider": line.provider,
        "priority": line.get_priority_display(),
        "total": amount(row.total, line.unit),
        "differs": row.differs,
        "singles": _singles(line, row.singles),
        "below": _below(tree, line, row.node),
    }


def _area(tree: Tree, area: ReqNode) -> dict:
    return {
        "name": area.name,
        "count": area.count,
        "count_min": area.count_min,
        "size": (
            f"{plain(area.length_m)} m x {plain(area.width_m)} m"
            if area.length_m and area.width_m
            else ""
        ),
        "divisions": [e.label for e in tree.tagged.get(area.pk, [])],
        "lines": [_line(tree, line) for line in tree.lines_of(area) if not line.parent_id],
        # An area built differently only adds to the area above: that total is in the lines there.
        "received": [] if tree.is_variant(area) else _received(tree, area),
        "areas": [_area(tree, variant) for variant in tree.variants(area)],
    }


def content(tree: Tree, node: ReqNode) -> dict:
    """What a snapshot of ``node`` holds."""
    # Under this year's kind of headings, as each line was set when the copy was taken.
    groups = [
        {"title": group.title, "lines": [_line(tree, row.line) for row in group.rows]}
        for group in own_groups(tree, node)
    ]
    return {
        "teams": [
            {
                "label": e.label,
                "registered_last_season": e.registered_last_season,
                "teams_min": e.teams_min,
                "teams_expected": e.teams_expected,
                "teams_max": e.teams_max,
                "members_per_team": plain(e.members_per_team),
            }
            for e in tree.estimates.get(node.pk, [])
        ],
        "groups": groups,
        "received": _received(tree, node),
        "areas": [_area(tree, area) for area in tree.areas(node)],
    }


def take(tree: Tree, node: ReqNode, kind: str, label: str, user) -> ReqSnapshot:
    return ReqSnapshot.objects.create(
        node=node, kind=kind, label=label, data=content(tree, node), taken_by=user
    )
