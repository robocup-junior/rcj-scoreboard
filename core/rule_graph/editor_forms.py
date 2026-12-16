"""What a node's or a link's pop-up shows: its fields with their current values, the problems that
belong under each field, the node's connections and the wires it may still be given.

The templates (``_graph_node_form.html``, ``_graph_link_form.html``) only draw what is built here.
"""

from __future__ import annotations

import json
from collections import Counter

from core.rule_graph import model
from core.rule_graph.catalogue import NODE_TYPES, port_of, ports_of
from core.rule_graph.check import Problem
from core.rule_graph.fields import Field, current_values, fields_for, link_fields

TYPE_WORDS = {"number": "number", "yesno": "yes / no"}
SHAPE_WORDS = {"row": "per row"}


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


def _show(col: Field, values: dict) -> dict:
    """The data a pop-up needs to show a column only for some value of an earlier column of its row."""
    if not col.shows:
        return {"show_field": "", "show_values": "", "hidden": False}
    other, wanted = next(iter(col.shows.items()))
    return {
        "show_field": other,
        "show_values": _json(wanted),
        "hidden": not all(values.get(k) in v for k, v in col.shows.items()),
    }


def _cell(col: Field, raw, name: str, row: dict, token: str) -> dict:
    cell = {
        "key": col.key,
        "label": col.label,
        "kind": col.kind,
        "name": f"{name}-{col.key}",
        "id": f"pf-{name}-{col.key}",
        "value": _text(col, raw),
        **_show(col, row),
    }
    if col.kind == "select":
        cell["choices"] = list(col.choices)
    if col.kind == "rows":
        cell.update(_rows_view(col, raw, cell["name"], "__j__" if token == "__i__" else token))
    return cell


def _row(columns, raw, name: str, token: str) -> dict:
    """One row of a rows field; ``name`` is the row's own name, ``token`` the index that
    stands in a template row of this depth."""
    raw = raw if isinstance(raw, dict) else {}
    return {"cells": [_cell(c, raw.get(c.key), name, raw, token) for c in columns]}


def _rows_view(field: Field, raw, name: str, token: str = "__i__") -> dict:
    rows = raw if isinstance(raw, list) else []
    return {
        "columns": [{"key": c.key, "label": c.label, "kind": c.kind} for c in field.columns],
        "rows": [
            {"index": i, **_row(field.columns, r, f"{name}-{i}", token)} for i, r in enumerate(rows)
        ],
        "template_row": {"index": token, **_row(field.columns, None, f"{name}-{token}", token)},
        "token": token,
    }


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
    }
    if field.kind == "rows":
        view.update(_rows_view(field, raw, field.key))
    return view


def _json(value) -> str:
    return json.dumps(value, separators=(",", ":"))


def _slot(problem: Problem, field_keys: set[str]) -> str:
    """The pop-up field a problem belongs under, or "" when it belongs to no field."""
    return problem.field if problem.field in field_keys else ""


def _mine(problem: Problem, node_id: str) -> bool:
    """A problem that names one field belongs to the first node it names; the rest to all."""
    if not problem.nodes:
        return False
    return node_id == problem.nodes[0] if problem.field else node_id in problem.nodes


def _field_views(fields, values, found, node_id) -> tuple[list[dict], list[Problem]]:
    keys = {f.key for f in fields}
    by_field: dict[str, list[str]] = {}
    general: list[Problem] = []
    for p in found:
        if not _mine(p, node_id):
            continue
        slot = _slot(p, keys)
        if slot:
            by_field.setdefault(slot, []).append(p.message)
        elif not p.field.startswith("port:"):
            general.append(p)
    return [_field_view(f, values, by_field.get(f.key, [])) for f in fields], general


MAX_PORT_ROWS = 200  # ports without a wire or a problem that the Connections list shows
MAX_BLOCKS = 50  # ports that get a Connect pick list
MAX_CHOICES = 1000  # entries of one Connect pick list (a graph has at most 400 nodes)


class PortIndex:
    """The ports of each node, built once per request: a List can have tens of thousands, and every
    lookup of a port would otherwise rebuild all of them."""

    def __init__(self):
        self._ports: dict[object, list] = {}
        self._by_id: dict[object, dict] = {}

    def ports(self, node: dict) -> list:
        key = node["id"]
        if key not in self._ports:
            self._ports[key] = ports_of(node)
        return self._ports[key]

    def port(self, node: dict, port_id):
        key = node["id"]
        if key not in self._by_id:
            self._by_id[key] = {p.id: p for p in self.ports(node)}
        return self._by_id[key].get(port_id)


def _range(port) -> str:
    return f"{port.min}..{'∞' if port.max is None else port.max}"


def _ends(link: dict) -> tuple[dict, dict]:
    return link["from"], link["to"]


def _connections(
    node: dict, graph: dict, found: list[Problem], index: PortIndex
) -> tuple[list[dict], int]:
    """One row per port: its wires (each with the node at the other end) and its problems.

    Every port with a wire or a problem gets its row, and the first ``MAX_PORT_ROWS`` others; the
    count of the rest comes back too (a List can have tens of thousands of ports)."""
    node_id = node["id"]
    wires: dict[tuple[str, str], list[dict]] = {}
    for link in graph["links"]:
        a, b = _ends(link)
        for mine, other, direction in ((a, b, "out"), (b, a, "in")):
            if mine["node"] != node_id:
                continue
            far = model.node(graph, other["node"])
            far_port = index.port(far, other["port"]) if far else None
            wires.setdefault((direction, mine["port"]), []).append(
                {
                    "id": link["id"],
                    "node": label_of(far),
                    "port": far_port.label if far_port else other["port"],
                }
            )
    problems: dict[str, list[str]] = {}
    for p in found:
        if p.field.startswith("port:") and _mine(p, node_id):
            problems.setdefault(p.field[len("port:") :], []).append(p.message)
    rows, hidden = [], 0
    for port in index.ports(node):
        mine = wires.get((port.dir, port.id), [])
        said = problems.get(port.id, [])
        if not mine and not said and len(rows) >= MAX_PORT_ROWS:
            hidden += 1
            continue
        rows.append(
            {
                "port": port,
                "range": _range(port) if port.dir == "in" else "",
                "type": TYPE_WORDS.get(port.type, port.type),
                "shape": SHAPE_WORDS.get(port.shape, ""),
                "wires": mine,
                "problems": said,
            }
        )
    return rows, hidden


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


class Targets(list):
    """The Connect pick lists of a node; ``more_ports`` counts the ports that got none (see ``MAX_BLOCKS``)."""

    more_ports = 0


def _candidates(
    graph: dict, node_id: str, index: PortIndex, upstream, downstream
) -> tuple[dict, dict]:
    """The ports a wire of this node could end at, by type and sorted by name, each worked out once:
    ``to_in[type]`` the inputs of other nodes with room left (for this node's outputs), ``from_out[type]``
    the outputs of other nodes (for this node's inputs). A List has no inputs, so it is no ``to_in``."""
    taken: dict[tuple[str, str], int] = {}
    for link in graph["links"]:
        end = (link["to"]["node"], link["to"]["port"])
        taken[end] = taken.get(end, 0) + 1
    to_in: dict[str, list] = {}
    from_out: dict[str, list] = {}
    for other in graph["nodes"]:
        if other["id"] == node_id:
            continue
        for far in index.ports(other):
            shape = SHAPE_WORDS.get(far.shape)
            name = f"“{label_of(other)}” · {far.label}" + (f" ({shape})" if shape else "")
            entry = (other["id"], far.id, f"{other['id']}/{far.id}", name)
            if far.dir == "in":
                full = far.max is not None and taken.get((other["id"], far.id), 0) >= far.max
                if other["id"] not in upstream and not full:
                    to_in.setdefault(far.type, []).append(entry)
            elif other["id"] not in downstream:
                from_out.setdefault(far.type, []).append(entry)
    for entries in (*to_in.values(), *from_out.values()):
        entries.sort(key=lambda e: e[3].lower())
    return to_in, from_out


def _targets(node: dict, graph: dict, index: PortIndex | None = None) -> Targets:
    """The wires this node may still be given, one pick list per port that has any.

    The same answer ``can_connect`` gives for every pair of ports, worked out once: the nodes that
    feed this one and the nodes it feeds are found a single time, and so is every other node's list of
    ports. A huge List stays bounded: at most ``MAX_BLOCKS`` ports get a pick list, each with at most
    ``MAX_CHOICES`` entries (the rest is counted, and dragging on the canvas still reaches it).
    """
    index = index or PortIndex()
    node_id = node["id"]
    upstream, downstream = _closure(graph, node_id, False), _closure(graph, node_id, True)
    to_in, from_out = _candidates(graph, node_id, index, upstream, downstream)
    wired = {(link["from"]["node"], link["from"]["port"], link["to"]["node"], link["to"]["port"])
             for link in graph["links"]}  # fmt: skip
    mine_taken = Counter(
        link["to"]["port"] for link in graph["links"] if link["to"]["node"] == node_id
    )
    blocks = Targets()
    for port in index.ports(node):
        out = port.dir == "out"
        entries = (to_in if out else from_out).get(port.type, ())
        if not out and port.max is not None and mine_taken[port.id] >= port.max:
            continue
        if not entries:
            continue

        def pair_of(entry, port=port, out=out):
            return (
                (node_id, port.id, entry[0], entry[1])
                if out
                else (entry[0], entry[1], node_id, port.id)
            )

        if (
            len(blocks) >= MAX_BLOCKS
        ):  # counted only if something is left to connect (stops at the first)
            blocks.more_ports += any(pair_of(e) not in wired for e in entries)
            continue
        choices, more = [], 0
        for entry in entries:
            if pair_of(entry) in wired:
                continue
            _other_id, _far_id, value, name = entry
            if len(choices) < MAX_CHOICES:
                choices.append((value, name))
            else:
                more += 1
        if not choices:
            continue
        blocks.append(
            {
                "port": port,
                "direction": "to" if out else "from",
                "name": f"connect-{port.dir}-{port.id}",
                "label": f"Connect {port.label} to…" if out else f"Connect to {port.label} from…",
                "choices": choices,
                "more": more,
            }
        )
    return blocks


def node_popup(node: dict, graph: dict, found: list[Problem], choices: dict | None = None) -> dict:
    spec = NODE_TYPES.get(node["type"])
    fields = fields_for(node, choices)
    fields_view, general = _field_views(fields, current_values(node), found, node["id"])
    index = PortIndex()
    connections, hidden_ports = _connections(node, graph, found, index)
    targets = _targets(node, graph, index)
    return {
        "node": node,
        "type_label": spec.label if spec else node["type"],
        "blurb": spec.blurb if spec else "",
        "fields": fields_view,
        "errors": [p for p in general if p.level == "error"],
        "notes": [p for p in general if p.level == "note"],
        "connections": connections,
        "hidden_ports": hidden_ports,
        "targets": targets,
        "more_target_ports": targets.more_ports,
        "can_remove": not (spec and spec.kind == "final"),
    }


def link_popup(link: dict, graph: dict, found: list[Problem]) -> dict:
    a, b = _ends(link)
    a_node, b_node = model.node(graph, a["node"]), model.node(graph, b["node"])
    a_port, b_port = (
        port_of(a_node, a["port"]) if a_node else None,
        port_of(b_node, b["port"]) if b_node else None,
    )
    settings = link.get("settings") if isinstance(link.get("settings"), dict) else {}
    fields = link_fields(link)
    values = {"label": settings.get("label", "")}
    mine = [p for p in found if link["id"] in p.links]
    return {
        "link": link,
        "fields": [_field_view(f, values, []) for f in fields],
        "from_node": label_of(a_node),
        "from_port": a_port.label if a_port else a["port"],
        "to_node": label_of(b_node),
        "to_port": b_port.label if b_port else b["port"],
        "type_label": TYPE_WORDS.get(link.get("type"), ""),
        "errors": [p for p in mine if p.level == "error"],
        "notes": [p for p in mine if p.level == "note"],
    }
