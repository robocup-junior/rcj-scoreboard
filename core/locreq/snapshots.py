"""A copy of one node's list, kept as it was: last year's list, the list at the deadline.

The copy is plain JSON a template prints without the live rows: items by name, numbers as
text, totals as they were counted when it was taken.
"""

from core.locreq.models import ReqLine, ReqNode, ReqSnapshot
from core.locreq.text import amount, plain
from core.locreq.totals import Tree


def _line(tree: Tree, line: ReqLine) -> dict:
    return {
        "item": line.item.name,
        "specification": line.specification,
        "counting": line.counting,
        "reach": line.get_reach_display() if line.reach != ReqLine.Reach.HERE else "",
        "provider": line.provider,
        "priority": line.get_priority_display(),
        "total": amount(tree.total(line), line.unit),
        "parts": [_line(tree, part) for part in tree.parts(line)],
    }


def _lines(tree: Tree, node: ReqNode, place: str) -> list[dict]:
    return [
        _line(tree, line)
        for line in tree.lines_of(node)
        if not line.parent_id and line.place == place
    ]


def _area(tree: Tree, area: ReqNode) -> dict:
    return {
        "name": area.name,
        "count": area.count,
        "count_min": area.count_min,
        "size": f"{plain(area.length_m)} x {plain(area.width_m)} m" if area.length_m else "",
        "divisions": [e.label for e in tree.tagged.get(area.pk, [])],
        "lines": _lines(tree, area, ReqLine.Place.AREA),
        "areas": [_area(tree, variant) for variant in tree.variants(area)],
    }


def content(tree: Tree, node: ReqNode) -> dict:
    """What a snapshot of ``node`` holds."""
    groups = [
        {"title": label, "lines": lines}
        for place, label in ReqLine.Place.choices
        if (lines := _lines(tree, node, place))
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
        "areas": [_area(tree, area) for area in tree.areas(node)],
    }


def take(tree: Tree, node: ReqNode, kind: str, label: str, user) -> ReqSnapshot:
    return ReqSnapshot.objects.create(
        node=node, kind=kind, label=label, data=content(tree, node), taken_by=user
    )
