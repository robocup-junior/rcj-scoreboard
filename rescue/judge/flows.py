"""The flows of a judge screen (version 3): the *Run flow*, which decides when each group shows and how
often it repeats, and one flow per group, which says what its blocks do (show or hide a block, switch
the tile to another group, advance to the next stretch, change a score).

A flow is ``{"nodes": [node], "links": [{"from", "to"}]}``; a node ``{"id", "type", "x", "y", ...}``:

* ``loop`` (Run flow): ``over`` ``stretches`` | ``tiles`` | ``once``, ``until`` ``end`` | ``sign`` | ``never``;
* ``src``: ``key`` (:data:`SOURCES`); ``answer`` also names a ``block``;
* ``cond`` ("is"): ``val``, one of its source's options (Yes or No for a question); ``cmp``: ``op`` and ``n``; ``and``, ``or``, ``not``;
* ``act``: ``do`` (:data:`ACTS`), ``tgt`` (``b:<block>``, ``g:<group>`` or ``i:<input>[.<field>]``),
  ``scope`` ``stretch`` | ``tile`` | ``run`` and ``n``.

Wiring: source -> condition or comparison -> and / or / not -> action; a loop feeds an action. An action runs
when *any* of its inputs is true; a loop is always true. This module holds the shape, the walk from an
action back to its loop and what it gives (:func:`repeat_of`); the Checks are in :mod:`rescue.judge.flow_checks`.
"""

from __future__ import annotations

import re

RUN = "run"
NODE_TYPES = ("loop", "src", "cond", "cmp", "and", "or", "not", "act")
OVERS = ("stretches", "tiles", "once")
UNTILS = ("end", "sign", "never")
OPS_CMP = ("<", "≤", "=", "≥", ">")
#: Every action's name in a menu or a title; a score action changes scores, the rest only the screen.
ACT_LABELS = {
    "show": "Show",
    "hide": "Hide",
    "enable": "Enable",
    "disable": "Disable",
    "switch": "Switch group",
    "advance": "Advance to next stretch",
    "back": "Go back one stretch",
    "set": "Set … to N",
    "add": "Add N to …",
    "raise": "Raise … to at least N",
}
ACTS = tuple(ACT_LABELS)
SCORE_ACTS = ("set", "add", "raise")
SCOPES = ("stretch", "tile", "run")
YES_NO = [["yes", "Yes"], ["no", "No"]]
LINE, MAZE = ("line",), ("maze",)
BOTH = LINE + MAZE
#: What a flow may read: ``type`` is ``enum`` (a condition: *is* one of ``options``) or ``num`` (a comparison);
#: ``leagues`` are the league types of the stages (and templates) that offer it: Line has stretches and a
#: zone, Maze has tiles of a kind. The designer's palette, the source pick lists and the Checks all read this.
SOURCES = {
    "answer": {
        "label": "Block answer",
        "type": "enum",
        "options": YES_NO,
        "cat": "Block",
        "leagues": BOTH,
    },
    "m_kind": {
        "label": "This tile's kind",
        "type": "enum",
        "options": [["normal", "Normal tile"], ["blue", "Blue tile"], ["black", "Black tile"]],
        "cat": "Map fact (from the map)",
        "leagues": MAZE,
    },
    "m_zone": {
        "label": "This stretch holds the evacuation zone",
        "type": "enum",
        "options": YES_NO,
        "cat": "Map fact (from the map)",
        "leagues": LINE,
    },
    "m_has_zone": {
        "label": "The map has an evacuation zone",
        "type": "enum",
        "options": YES_NO,
        "cat": "Map fact (from the map)",
        "leagues": LINE,
    },
    "m_victims": {
        "label": "Number of victims on the map",
        "type": "num",
        "cat": "Map fact (from the map)",
        "leagues": BOTH,
    },
    "m_linear": {
        "label": "Tile is linear or floating",
        "type": "enum",
        "options": [["linear", "Linear"], ["floating", "Floating"]],
        "cat": "Map fact (from the map)",
        "leagues": MAZE,
    },
    "r_clock": {
        "label": "Clock is running",
        "type": "enum",
        "options": YES_NO,
        "cat": "Run fact",
        "leagues": BOTH,
    },
    "r_left": {
        "label": "Time left (seconds)",
        "type": "num",
        "cat": "Run fact",
        "leagues": BOTH,
    },
    "r_round": {"label": "Round number", "type": "num", "cat": "Run fact", "leagues": BOTH},
    "r_last": {
        "label": "This is the last stretch",
        "type": "enum",
        "options": YES_NO,
        "cat": "Run fact",
        "leagues": LINE,
    },
}
MAX_NODES, MAX_LINKS = 200, 400  # per flow
MAX_FLOWS, MAX_TOTAL_NODES = 60, 2000  # flows that hold nodes, and nodes in all of them
#: A group's repeat by the loop its Run flow action hangs on.
REPEAT_OF_LOOP = {"stretches": "stretch", "tiles": "tile", "once": "once"}


def sources_for(league: str | None) -> dict:
    """The sources a stage (or template) of league type ``league`` offers; every source for ``None``."""
    return {k: v for k, v in SOURCES.items() if league is None or league in v["leagues"]}


def sources_json(league: str | None = None) -> dict:
    """:func:`sources_for` as the designer reads it: ``{key: {label, type, options?, cat, leagues}}``."""
    return {k: {**v, "leagues": list(v["leagues"])} for k, v in sources_for(league).items()}


def empty_flow() -> dict:
    return {"nodes": [], "links": []}


_ID = re.compile(
    r"[A-Za-z0-9_.-]{1,60}"
)  # a node id or a flow key: it ends up in rule ids and selectors
_DIGITS = re.compile(r"-?[0-9]{1,12}")  # ASCII digits only: "²" is no number, a long string no int


def _int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _whole(value):
    """``value`` as a whole number when it is one (a number or its digits), else None."""
    if _int(value):
        return value
    if isinstance(value, str) and _DIGITS.fullmatch(value.strip()):
        return int(value)
    return None


def _node(n: dict) -> dict:
    """The canonical node: only the fields its type has."""
    out = {"id": n["id"], "type": n["type"], "x": n.get("x", 0), "y": n.get("y", 0)}
    match n["type"]:
        case "loop":
            out |= {"over": n["over"], "until": n["until"]}
        case "src":
            out["key"] = n["key"]
            if n["key"] == "answer":
                out["block"] = n.get("block") or None
        case "cond":
            out["val"] = n.get("val")
        case "cmp":
            out |= {"op": n["op"], "n": _whole(n.get("n"))}
        case "act":
            out["do"] = n["do"]
            out["tgt"] = n.get("tgt") or None
            if n["do"] in SCORE_ACTS or n["do"] == "switch":
                out["scope"] = n.get("scope") or None
            if n["do"] in SCORE_ACTS:
                out["n"] = _whole(n.get("n"))
    return out


def canonical(flows, group_ids) -> dict:
    """``flows`` with a flow for the Run flow and each of ``group_ids`` (in that order), each node
    holding only its fields; a flow of a group that is gone is dropped. Meant for flows
    :func:`problem` accepts."""
    flows = flows if isinstance(flows, dict) else {}
    out = {}
    for key in (RUN, *group_ids):
        flow = flows.get(key) or empty_flow()
        out[key] = {
            "nodes": [_node(n) for n in flow.get("nodes", [])],
            "links": [{"from": link["from"], "to": link["to"]} for link in flow.get("links", [])],
        }
    return out


def problem(flows, group_ids) -> str | None:
    """Why ``flows`` is not a usable set of flows (a plain sentence), or None. What a flow means
    (a missing target, a loop with no exit) is for the Checks: this refuses only what cannot be
    stored."""
    for key in (RUN, *group_ids):
        if not isinstance(key, str) or not _ID.fullmatch(key):
            return f"The group id “{key}” is not one a flow can use (letters, digits, _ . - only)."
    if flows is None:
        return None
    if not isinstance(flows, dict):
        return "The flows of the judge screen are malformed."
    total, held = 0, 0
    for key, flow in flows.items():
        if key != RUN and key not in group_ids:
            continue  # the flow of a group that is gone: dropped
        if found := _flow_problem(key, flow):
            return found
        count = len(flow.get("nodes", []))
        total += count
        held += bool(count)
    if held > MAX_FLOWS or total > MAX_TOTAL_NODES:
        return (
            f"The flows are too big (at most {MAX_FLOWS} flows with nodes and "
            f"{MAX_TOTAL_NODES} nodes in all)."
        )
    return None


def _flow_problem(key: str, flow) -> str | None:
    where = "The Run flow" if key == RUN else f"The flow of the group “{key}”"
    if (
        not isinstance(flow, dict)
        or not isinstance(flow.get("nodes", []), list)
        or not isinstance(flow.get("links", []), list)
    ):
        return f"{where} is malformed."
    nodes, links = flow.get("nodes", []), flow.get("links", [])
    if len(nodes) > MAX_NODES or len(links) > MAX_LINKS:
        return f"{where} is too big (at most {MAX_NODES} nodes and {MAX_LINKS} links)."
    ids = set()
    for n in nodes:
        if not isinstance(n, dict) or not isinstance(n.get("id"), str) or not n["id"]:
            return f"{where} has a node with no id."
        if not _ID.fullmatch(n["id"]):
            return (
                f"{where} has a node whose id is not one we can use (letters, digits, _ . - only)."
            )
        if n["id"] in ids:
            return f"{where} has two nodes called “{n['id']}”."
        ids.add(n["id"])
        if found := _node_problem(n, where):
            return found
    seen = set()
    for link in links:
        if not isinstance(link, dict) or not all(
            isinstance(end, str) and end in ids for end in (link.get("from"), link.get("to"))
        ):
            return f"{where} has a link between nodes that do not exist."
        if link["from"] == link["to"]:
            return f"{where} has a node linked to itself."
        if (link["from"], link["to"]) in seen:
            return f"{where} has the same link twice."
        seen.add((link["from"], link["to"]))
    return None


def _node_problem(n: dict, where: str) -> str | None:
    name = f"The node “{n['id']}” of {where[0].lower()}{where[1:]}"
    if n.get("type") not in NODE_TYPES:
        return f"{name} is of a type we do not know."
    for axis in ("x", "y"):
        if axis in n and not _int(n[axis]):
            return f"{name} has a position that is not a number."
    ok = True
    match n["type"]:
        case "loop":
            ok = n.get("over") in OVERS and n.get("until") in UNTILS
        case "src":
            ok = (
                isinstance(n.get("key"), str)
                and n["key"] in SOURCES
                and (n.get("block") is None or isinstance(n["block"], str))
            )
        case "cond":
            ok = n.get("val") is None or isinstance(n["val"], str)
        case "cmp":
            ok = n.get("op") in OPS_CMP and (
                n.get("n") is None or _whole(n["n"]) is not None or isinstance(n["n"], str)
            )
        case "act":
            ok = (
                n.get("do") in ACTS
                and (n.get("tgt") is None or isinstance(n["tgt"], str))
                and n.get("scope") in (None, *SCOPES)
                and (n.get("n") is None or isinstance(n["n"], (int, str)))
                and not isinstance(n.get("n"), bool)
            )
    return None if ok else f"{name} is malformed."


# --- walking a flow -----------------------------------------------------------------------------


def in_index(flow: dict) -> dict[str, list[dict]]:
    """``{node id: the nodes that feed it}`` of a (validated) flow, in link order: build it once per
    flow and pass it to :func:`ins` and :func:`up_loop`."""
    by_id = {n["id"]: n for n in flow["nodes"]}
    out: dict[str, list[dict]] = {}
    for link in flow["links"]:
        out.setdefault(link["to"], []).append(by_id[link["from"]])
    return out


def ins(flow: dict, node_id: str, ix: dict | None = None) -> list[dict]:
    """The nodes that feed ``node_id`` (``ix``: :func:`in_index` of the flow, to not rebuild it)."""
    return (ix if ix is not None else in_index(flow)).get(node_id, [])


def up_loop(
    flow: dict, node_id: str, seen: set | None = None, ix: dict | None = None
) -> dict | None:
    """The loop upstream of ``node_id`` (the first found, walking its inputs back), or None."""
    ix = ix if ix is not None else in_index(flow)
    seen = seen if seen is not None else set()
    if node_id in seen:
        return None
    seen.add(node_id)
    for n in ins(flow, node_id, ix):
        if n["type"] == "loop":
            return n
        if found := up_loop(flow, n["id"], seen, ix):
            return found
    return None


def acts(flow: dict, do: str | None = None, tgt: str | None = None) -> list[dict]:
    return [
        n
        for n in flow["nodes"]
        if n["type"] == "act" and (do is None or n["do"] == do) and (tgt is None or n["tgt"] == tgt)
    ]


def placed_groups(doc: dict) -> set[str]:
    """The groups with a tile on some page and device."""
    return {
        t["ref"][2:]
        for devices in doc["layouts"].values()
        for tiles in devices.values()
        for t in tiles
        if t["ref"].startswith("g:")
    }


def upstream_answers(flow: dict, node_id: str, ix: dict, seen: set | None = None) -> set[str]:
    """The blocks whose answer feeds ``node_id``, through however many nodes."""
    seen = seen if seen is not None else set()
    if node_id in seen:
        return set()
    seen.add(node_id)
    found = set()
    for n in ins(flow, node_id, ix):
        if n["type"] == "src" and n["key"] == "answer" and n.get("block"):
            found.add(n["block"])
        found |= upstream_answers(flow, n["id"], ix, seen)
    return found


def run_host(doc: dict, placed: set) -> str | None:
    """The group whose tile a Run-flow switch takes: the first one the Run flow shows that has a
    tile."""
    run = doc["flows"][RUN]
    if not acts(run, "switch"):
        return None
    ix = in_index(run)
    shown = (
        a["tgt"][2:]
        for a in acts(run, "show")
        if (a["tgt"] or "")[:2] == "g:" and ins(run, a["id"], ix)
    )
    return next((g for g in shown if g in placed), None)


def run_switches(doc: dict) -> set[str]:
    """The groups a Run-flow switch on map and run facts draws (one that reads an answer has no tile
    to act in)."""
    run = doc["flows"][RUN]
    if not acts(run, "switch"):
        return set()
    ix = in_index(run)
    return {
        a["tgt"][2:]
        for a in acts(run, "switch")
        if (a["tgt"] or "")[:2] == "g:"
        and ins(run, a["id"], ix)
        and not upstream_answers(run, a["id"], ix)
    }


def root_slot(doc: dict, group_id: str, placed: set | None = None, depth: int = 0) -> str:
    """The group whose tile ``group_id`` is drawn in: itself when it has a tile, else the group
    whose flow switches to it (a group reached only by a switch takes its place)."""
    placed = placed if placed is not None else placed_groups(doc)
    if group_id in placed or depth > 6:
        return group_id
    for key, flow in doc["flows"].items():
        if key != RUN and acts(flow, "switch", f"g:{group_id}"):
            return root_slot(doc, key, placed, depth + 1)
    if acts(doc["flows"][RUN], "switch", f"g:{group_id}") and group_id in run_switches(doc):
        return run_host(doc, placed) or group_id
    return group_id


def run_shows(doc: dict, group_id: str, ix: dict | None = None) -> list[dict]:
    """The Run flow's connected ``show`` actions for the group."""
    run = doc["flows"][RUN]
    ix = ix if ix is not None else in_index(run)
    return [a for a in acts(run, "show", f"g:{group_id}") if ins(run, a["id"], ix)]


def repeat_of(
    doc: dict,
    group_id: str,
    *,
    ix: dict | None = None,
    placed: set | None = None,
    per_stretch: set = frozenset(),
) -> str | None:
    """How often the Run flow draws the group: ``stretch`` (once per stretch), ``tile`` (once per
    tile the judge opens), ``once``, or None when nothing in the Run flow shows it. A group shown by
    several actions takes the loop of the first one that hangs on a loop. Without a loop over
    stretches or tiles, a group whose tile draws a block of ``per_stretch``
    (:meth:`rescue.judge.screen.Targets.per_stretch`) is ``stretch``. A group drawn in another
    group's tile (a switch) repeats as that tile does. ``ix``, ``placed``: what :func:`repeats`
    works out once."""
    run = doc["flows"][RUN]
    ix = ix if ix is not None else in_index(run)
    placed = placed if placed is not None else placed_groups(doc)
    slot = root_slot(doc, group_id, placed)
    shows = run_shows(doc, slot, ix)
    if not shows:
        return None
    loop = next((found for a in shows if (found := up_loop(run, a["id"], None, ix))), None)
    over = REPEAT_OF_LOOP[loop["over"]] if loop else "once"
    if over == "once" and any(
        root_slot(doc, g["id"], placed) == slot and per_stretch & set(g["members"])
        for g in doc["groups"]
    ):
        return "stretch"
    return over


def repeats(doc: dict) -> dict[str, str | None]:
    """:func:`repeat_of` of every group."""
    ix, placed = in_index(doc["flows"][RUN]), placed_groups(doc)
    return {g["id"]: repeat_of(doc, g["id"], ix=ix, placed=placed) for g in doc["groups"]}


def shown_groups(doc: dict) -> set[str]:
    """The groups some connected Run flow action shows, and those reached from them by a switch (or
    by a Run-flow switch on map and run facts)."""
    run = doc["flows"][RUN]
    ix = in_index(run)
    shown = {
        a["tgt"][2:]
        for a in acts(run, "show")
        if (a["tgt"] or "")[:2] == "g:" and ins(run, a["id"], ix)
    }
    if run_host(doc, placed_groups(doc)):
        shown |= run_switches(doc)
    grew = True
    while grew:
        grew = False
        for key in list(shown):
            for a in acts(doc["flows"].get(key) or empty_flow(), "switch"):
                to = (a["tgt"] or "")[2:] if (a["tgt"] or "")[:2] == "g:" else None
                if to and to not in shown:
                    shown.add(to)
                    grew = True
    return shown


def per_of(doc: dict, block_id: str, per_stretch: set = frozenset()) -> str:
    """How a Yes/No question's answer is kept for the block: ``round`` (per stretch), ``tile`` or
    ``run``, from the group it sits in."""
    for g in doc["groups"]:
        if block_id in g["members"]:
            repeat = repeat_of(doc, g["id"], per_stretch=per_stretch)
            return {"stretch": "round", "tile": "tile"}.get(repeat, "run")
    return "run"
