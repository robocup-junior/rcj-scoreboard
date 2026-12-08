"""What a node's or a link's pop-up shows: its fields with their current values, the problems that
belong under each field, the node's connections and the wires it may still be given.

The templates (``_graph_node_form.html``, ``_graph_link_form.html``) only draw what is built here.
"""

from __future__ import annotations

import json

from rescue.rules.graph import model
from rescue.rules.graph.catalogue import LINK_TYPES, NODE_TYPES, port_of, ports_of
from rescue.rules.graph.check import Problem
from rescue.rules.graph.fields import Field, current_values, fields_for, link_fields

# Where a "table" problem belongs, by the table's lookup.
TABLE_FIELD = {
    "category": "tableMap",
    "quantity": "tableQty",
    "attempt": "tableList",
    "perTile": "tableList",
}


def label_of(node: dict | None) -> str:
    """The name users see for a node: its label, else its type's name."""
    if not node:
        return "a node"
    spec = NODE_TYPES.get(node.get("type"))
    return str(node.get("label") or (spec.label if spec else node.get("type")))


def _text(field: Field, raw) -> str | bool:
    if field.kind == "tick":
        return bool(raw)
    return "" if raw is None else str(raw)


def _cell(col: Field, raw, key: str, index) -> dict:
    cell = {
        "key": col.key,
        "label": col.label,
        "kind": col.kind,
        "name": f"{key}-{index}-{col.key}",
        "id": f"pf-{key}-{index}-{col.key}",
        "value": _text(col, raw),
    }
    if col.kind == "select":
        cell["choices"] = list(col.choices)
    return cell


def _row(columns, raw, key: str, index) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    return {"index": index, "cells": [_cell(c, raw.get(c.key), key, index) for c in columns]}


def _field_view(field: Field, values: dict, errors: list[str]) -> dict:
    raw = values.get(field.key)
    view = {
        "key": field.key,
        "id": f"pf-{field.key}",
        "label": field.label,
        "kind": field.kind,
        "help": field.help,
        "value": _text(field, raw),
        "error": " ".join(errors),
        "choices": list(field.choices),
        "show_field": "",
        "show_values": "",
        "hidden": False,
    }
    if field.shows:
        other, wanted = next(iter(field.shows.items()))
        view["show_field"] = other
        view["show_values"] = _json(wanted)
        view["hidden"] = not all(values.get(k) in v for k, v in field.shows.items())
    if field.kind == "rows":
        rows = raw if isinstance(raw, list) else []
        view["columns"] = [{"key": c.key, "label": c.label, "kind": c.kind} for c in field.columns]
        view["rows"] = [_row(field.columns, r, field.key, i) for i, r in enumerate(rows)]
        view["template_row"] = _row(field.columns, None, field.key, "__i__")
    return view


def _json(value) -> str:
    return json.dumps(value, separators=(",", ":"))


def _slot(problem: Problem, node: dict, field_keys: set[str]) -> str:
    """The pop-up field a problem belongs under, or "" when it belongs to no field."""
    key = problem.field
    if key.startswith("by") and key[2:].isdigit():
        key = "by"
    elif key == "table":
        lookup = (node.get("settings") or {}).get("lookup")
        key = TABLE_FIELD.get(lookup, "") if isinstance(lookup, str) else ""
    return key if key in field_keys else ""


def _mine(problem: Problem, node_id: str) -> bool:
    """A problem that names one field belongs to the first node it names; the rest to all."""
    if not problem.nodes:
        return False
    return node_id == problem.nodes[0] if problem.field else node_id in problem.nodes


def _field_views(fields, values, found, node, node_id) -> tuple[list[dict], list[Problem]]:
    keys = {f.key for f in fields}
    by_field: dict[str, list[str]] = {}
    general: list[Problem] = []
    for p in found:
        if not _mine(p, node_id):
            continue
        slot = _slot(p, node, keys)
        if slot:
            by_field.setdefault(slot, []).append(p.message)
        elif not p.field.startswith("port:"):
            general.append(p)
    return [_field_view(f, values, by_field.get(f.key, [])) for f in fields], general


def _range(port) -> str:
    return f"{port.min}..{'∞' if port.max is None else port.max}"


def _ends(link: dict) -> tuple[dict, dict]:
    return link["from"], link["to"]


def _connections(node: dict, graph: dict, found: list[Problem]) -> list[dict]:
    """One row per port: its wires (each with the node at the other end) and its problems."""
    node_id = node["id"]
    rows = []
    for port in ports_of(node):
        wires = []
        for link in graph["links"]:
            a, b = _ends(link)
            mine, other = (b, a) if port.dir == "in" else (a, b)
            if mine["node"] != node_id or mine["port"] != port.id:
                continue
            far = model.node(graph, other["node"])
            far_port = port_of(far, other["port"]) if far else None
            wires.append(
                {
                    "id": link["id"],
                    "node": label_of(far),
                    "port": far_port.label if far_port else other["port"],
                }
            )
        problems = [p.message for p in found if p.field == f"port:{port.id}" and _mine(p, node_id)]
        rows.append(
            {
                "port": port,
                "range": _range(port) if port.dir == "in" else "",
                "type": LINK_TYPES[port.type].label if port.type in LINK_TYPES else port.type,
                "wires": wires,
                "problems": problems,
            }
        )
    return rows


def _closure(graph: dict, start: str, forward: bool) -> set[str]:
    """The nodes reached from ``start`` along the links (``forward``), or against them."""
    near, far = ("from", "to") if forward else ("to", "from")
    step: dict[str, list[str]] = {}
    for link in graph["links"]:
        step.setdefault(link[near]["node"], []).append(link[far]["node"])
    seen, stack = set(), [start]
    while stack:
        for nxt in step.get(stack.pop(), ()):
            if nxt not in seen:
                seen.add(nxt)
                stack.append(nxt)
    return seen


def _targets(node: dict, graph: dict) -> list[dict]:
    """The wires this node may still be given, one pick list per port that has any.

    The same answer ``can_connect`` gives for every pair of ports, worked out once: the nodes that
    feed this one and the nodes it feeds are found a single time, so a big graph stays fast.
    """
    node_id = node["id"]
    upstream, downstream = _closure(graph, node_id, False), _closure(graph, node_id, True)
    wired = {(link["from"]["node"], link["from"]["port"], link["to"]["node"], link["to"]["port"])
             for link in graph["links"]}  # fmt: skip
    taken: dict[tuple[str, str], int] = {}
    for link in graph["links"]:
        end = (link["to"]["node"], link["to"]["port"])
        taken[end] = taken.get(end, 0) + 1
    blocks = []
    for port in ports_of(node):
        out = port.dir == "out"
        choices = []
        for other in graph["nodes"]:
            if other["id"] == node_id or other["id"] in (upstream if out else downstream):
                continue  # itself, or a node the wire would loop through
            for far in ports_of(other):
                if far.dir == port.dir or far.type != port.type:
                    continue
                pair = (node_id, port.id, other["id"], far.id) if out else (
                    other["id"], far.id, node_id, port.id)  # fmt: skip
                target = pair[2:]
                limit = far.max if out else port.max
                if pair in wired or (limit is not None and taken.get(target, 0) >= limit):
                    continue
                choices.append((f"{other['id']}/{far.id}", f"“{label_of(other)}” · {far.label}"))
        if not choices:
            continue
        choices.sort(key=lambda c: c[1].lower())
        blocks.append(
            {
                "port": port,
                "direction": "to" if out else "from",
                "name": f"connect-{port.dir}-{port.id}",
                "label": f"Connect {port.label} to…" if out else f"Connect to {port.label} from…",
                "choices": choices,
            }
        )
    return blocks


def node_popup(node: dict, graph: dict, found: list[Problem]) -> dict:
    spec = NODE_TYPES.get(node["type"])
    fields = fields_for(node, graph)
    fields_view, general = _field_views(
        fields, current_values(node, graph), found, node, node["id"]
    )
    return {
        "node": node,
        "type_label": spec.label if spec else node["type"],
        "blurb": spec.blurb if spec else "",
        "fields": fields_view,
        "errors": [p for p in general if p.level == "error"],
        "notes": [p for p in general if p.level == "note"],
        "connections": _connections(node, graph, found),
        "targets": _targets(node, graph),
        "can_remove": node["type"] != "final",
    }


def link_popup(link: dict, graph: dict, found: list[Problem]) -> dict:
    a, b = _ends(link)
    a_node, b_node = model.node(graph, a["node"]), model.node(graph, b["node"])
    a_port, b_port = (
        port_of(a_node, a["port"]) if a_node else None,
        port_of(b_node, b["port"]) if b_node else None,
    )
    settings = link.get("settings") if isinstance(link.get("settings"), dict) else {}
    fields = link_fields(link, graph)
    values = {"label": settings.get("label", ""), "cap": settings.get("cap")}
    mine = [p for p in found if link["id"] in p.links]
    return {
        "link": link,
        "fields": [_field_view(f, values, []) for f in fields],
        "from_node": label_of(a_node),
        "from_port": a_port.label if a_port else a["port"],
        "to_node": label_of(b_node),
        "to_port": b_port.label if b_port else b["port"],
        "type_label": LINK_TYPES[link["type"]].label if link.get("type") in LINK_TYPES else "",
        "errors": [p for p in mine if p.level == "error"],
        "notes": [p for p in mine if p.level == "note"],
    }
