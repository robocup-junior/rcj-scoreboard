"""What a node's or a link's pop-up shows: its fields with their current values, the problems that
belong under each field (``_graph_node_form.html``), and the wires a node may still be given (its Connect pop-up, ``_graph_connect_form.html``).

The templates (``_graph_node_form.html``, ``_graph_link_form.html``) only draw what is built here.
"""

from __future__ import annotations

import json
from collections import Counter
from itertools import islice

from core.rule_graph import model
from core.rule_graph.catalogue import NODE_TYPES, label_of, port_of, ports_of
from core.rule_graph.check import Problem
from core.rule_graph.fields import LINK_FIELDS, Field, current_values, fields_for
from core.rule_graph.wiring import Wiring

TYPE_WORDS = {"number": "number", "yesno": "yes / no"}
SHAPE_WORDS = {"row": "per row"}


def _text(raw) -> str:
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
        "value": _text(raw),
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
        "value": _text(raw),
        "error": " ".join(errors),
        "choices": list(field.choices),
    }
    if field.kind == "rows":
        view.update(_rows_view(field, raw, field.key))
    return view


def _json(value) -> str:
    return json.dumps(value, separators=(",", ":"))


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
        if p.field in keys:
            by_field.setdefault(p.field, []).append(p.message)
        else:  # a port's problem ("needs a link into …") has no field here: it is the node's own
            general.append(p)
    return [_field_view(f, values, by_field.get(f.key, [])) for f in fields], general


MAX_BLOCKS = 50  # ports that get a Connect pick list
MAX_CHOICES = 1000  # entries of one Connect pick list (a graph has at most 400 nodes)


class Targets(list):
    """The Connect pick lists of a node; ``more_ports`` counts the ports that got none (see ``MAX_BLOCKS``)."""

    more_ports = 0


def _candidates(graph: dict, node_id: str, wiring: Wiring) -> tuple[dict, dict]:
    """The ports a wire of this node could end at, by type and sorted by name, each worked out once:
    ``to_in[type]`` the inputs of other nodes with room left (for this node's outputs), ``from_out[type]``
    the outputs of other nodes (for this node's inputs). A List has no inputs, so it is no ``to_in``."""
    upstream, downstream = wiring.reach([node_id], back=True), wiring.reach([node_id])
    to_in: dict[str, list] = {}
    from_out: dict[str, list] = {}
    for other in graph["nodes"]:
        if other["id"] == node_id:
            continue
        for far in ports_of(other):
            shape = SHAPE_WORDS.get(far.shape)
            name = f"“{label_of(other)}” · {far.label}" + (f" ({shape})" if shape else "")
            entry = (other["id"], far.id, f"{other['id']}/{far.id}", name)
            if far.dir == "in":
                wired = len(wiring.into.get((other["id"], far.id), ()))
                if other["id"] not in upstream and (far.max is None or wired < far.max):
                    to_in.setdefault(far.type, []).append(entry)
            elif other["id"] not in downstream:
                from_out.setdefault(far.type, []).append(entry)
    for entries in (*to_in.values(), *from_out.values()):
        entries.sort(key=lambda e: e[3].lower())
    return to_in, from_out


def _targets(node: dict, graph: dict) -> Targets:
    """The wires this node may still be given, one pick list per port that has any.

    The same answer ``can_connect`` gives for every pair of ports, worked out once: the nodes that
    feed this one and the nodes it feeds are found a single time, and so is every other node's list of
    ports. A huge List stays bounded: at most ``MAX_BLOCKS`` ports get a pick list, each with at most
    ``MAX_CHOICES`` entries (the rest is counted, and dragging on the canvas still reaches it).
    """
    node_id = node["id"]
    wiring = Wiring(graph["links"])
    to_in, from_out = _candidates(graph, node_id, wiring)
    wired: dict[str, set] = {"in": set(), "out": set()}  # (port, other node, its port) of its wires
    for link in graph["links"]:
        a, b = link["from"], link["to"]
        if a["node"] == node_id:
            wired["out"].add((a["port"], b["node"], b["port"]))
        if b["node"] == node_id:
            wired["in"].add((b["port"], a["node"], a["port"]))
    given = Counter(link["from"]["port"] for link in wiring.out.get(node_id, ()))
    blocks = Targets()
    for port in ports_of(node):
        out = port.dir == "out"
        count = given[port.id] if out else len(wiring.into.get((node_id, port.id), ()))
        if not out and port.max is not None and count >= port.max:
            continue
        free = (
            (value, name)
            for other, far, value, name in (to_in if out else from_out).get(port.type, ())
            if (port.id, other, far) not in wired[port.dir]
        )
        if len(blocks) >= MAX_BLOCKS:  # counted only if something is left to connect
            blocks.more_ports += next(free, None) is not None
            continue
        if choices := list(islice(free, MAX_CHOICES)):
            blocks.append(
                {
                    "port": port,
                    "direction": "to" if out else "from",
                    "name": f"connect-{port.dir}-{port.id}",
                    "state": _state(port, count),
                    "choices": choices,
                    "more": sum(1 for _ in free),
                }
            )
    return blocks


def _state(port, count: int) -> str:
    """How full a port is, for its Connect pick list: "terms, 1 linked, no limit"."""
    if port.dir == "out":
        return f"{port.label}, output, {count} link{'' if count == 1 else 's'}"
    if port.max is None:
        return f"{port.label}, {count} linked, no limit"
    return f"{port.label}, {count} of {port.max}, can take {port.max - count} more"


def connect_popup(node: dict, graph: dict) -> dict:
    """The Connect pop-up of a node: one pick list for each port that can still take a link."""
    targets = _targets(node, graph)
    return {
        "node": node,
        "title": label_of(node),
        "targets": targets,
        "more_target_ports": targets.more_ports,
    }


def node_popup(node: dict, found: list[Problem], choices: dict | None = None) -> dict:
    spec = NODE_TYPES.get(node["type"])
    fields = fields_for(node, choices)
    fields_view, general = _field_views(fields, current_values(node), found, node["id"])
    return {
        "node": node,
        "type_label": spec.label if spec else node["type"],
        "blurb": spec.blurb if spec else "",
        "fields": fields_view,
        "errors": [p for p in general if p.level == "error"],
        "notes": [p for p in general if p.level == "note"],
        "can_remove": not (spec and spec.kind == "final"),
    }


def link_popup(link: dict, graph: dict, found: list[Problem]) -> dict:
    a, b = link["from"], link["to"]
    a_node, b_node = model.node(graph, a["node"]), model.node(graph, b["node"])
    a_port, b_port = (
        port_of(a_node, a["port"]) if a_node else None,
        port_of(b_node, b["port"]) if b_node else None,
    )
    values = {"label": link.get("settings", {}).get("label", "")}
    mine = [p for p in found if link["id"] in p.links]
    return {
        "link": link,
        "fields": [_field_view(f, values, []) for f in LINK_FIELDS],
        "from_node": label_of(a_node) if a_node else "a node",
        "from_port": a_port.label if a_port else a["port"],
        "to_node": label_of(b_node) if b_node else "a node",
        "to_port": b_port.label if b_port else b["port"],
        "type_label": TYPE_WORDS.get(link.get("type"), ""),
        "errors": [p for p in mine if p.level == "error"],
        "notes": [p for p in mine if p.level == "note"],
    }
