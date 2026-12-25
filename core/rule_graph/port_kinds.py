"""The kinds of link each port of a graph can still take or give, given how the graph is wired."""

from collections import deque

from core.rule_graph.catalogue import (
    COLUMN_IN,
    COMBINE_TYPES,
    LINK_TYPES,
    NODE_TYPES,
    REDUCERS,
    SCALAR_ONLY,
    ports_of,
)
from core.rule_graph.wiring import Wiring

ONE, ROWS = frozenset(("one",)), frozenset(("rows",))
EITHER = ONE | ROWS


def _passes_on(node) -> bool:
    """Whether the node's outputs are a column when an input is one."""
    kind = node["type"]
    return NODE_TYPES[kind].kind == "calc" and kind not in (*REDUCERS, *SCALAR_ONLY, *COMBINE_TYPES)


def _first_forms(node, port, allowed) -> frozenset:
    """The forms ``port`` can have before any wire counts."""
    kind, group = node["type"], NODE_TYPES[node["type"]].kind
    if port.shape == "row" or kind in COMBINE_TYPES:
        forms = ROWS if port.dir == "out" else EITHER
    elif port.dir == "in":
        only_one = kind in SCALAR_ONLY or group == "final"
        forms = ROWS if kind in COLUMN_IN else ONE if only_one else EITHER
    else:
        forms = EITHER if _passes_on(node) else ONE
    if port.type == "scores":
        return forms
    carried = (ONE if port.type in allowed else frozenset()) | (
        ROWS if f"{port.type}_rows" in allowed else frozenset()
    )
    return forms & carried or forms


def port_kinds(
    graph: dict, rows: list[str], allowed: tuple[str, ...]
) -> dict[str, dict[str, list[str]]]:
    """``{node id: {port id: [LINK_TYPES keys]}}`` in legend order. ``rows`` are the row nodes ``check.analyse``
    found; ``allowed`` (``catalogue.link_kinds(scope)``) are the kinds a graph of this scope can
    produce, so the editor never draws a kind its legend lacks.

    A value is one value or one per row. Statically: a column node (a List, Sum's inputs, ...) fixes it, a scalar
    node takes one value, any other node takes either and gives rows when any input is rows. Wiring narrows
    that until nothing changes: a column into a node leaves its outputs rows only, and an output wired into a
    one-value input leaves the node's inputs one-value only (and so on upstream, whichever end was wired last).
    A port of judges' scores has one kind whatever the form."""
    nodes = {n["id"]: n for n in graph["nodes"] if n["type"] in NODE_TYPES}
    ports = {(i, p.id): p for i, n in nodes.items() for p in ports_of(n)}
    form = {(i, p): _first_forms(nodes[i], port, allowed) for (i, p), port in ports.items()}
    ins: dict[str, list] = {i: [] for i in nodes}
    outs: dict[str, list] = {i: [] for i in nodes}
    for key, port in ports.items():
        (outs if port.dir == "out" else ins)[key[0]].append(key)

    def end(link, side):
        return link[side]["node"], link[side]["port"]

    def joins_ports(link) -> bool:
        a, b = ports.get(end(link, "from")), ports.get(end(link, "to"))
        return bool(a and b and a.dir == "out" and b.dir == "in")

    wiring = Wiring(link for link in graph["links"] if joins_ports(link))
    row_nodes = set(rows)

    def carries_rows(link) -> bool:
        return link["from"]["node"] in row_nodes or ports[end(link, "from")].shape == "row"

    def narrow(key, forms) -> bool:
        """Hold a port to ``forms`` unless that leaves it none; says whether it changed."""
        kept = form[key] & forms
        if not kept or kept == form[key]:
            return False
        form[key] = kept
        return True

    def settle(node_id) -> bool:
        """Bring the ports of one node in line with its wires; says whether one changed."""
        moved = []
        for key in ins[node_id]:  # a full input fed only one-value outputs is a one-value input
            fed, limit = wiring.into.get(key, ()), ports[key].max
            full = fed and limit is not None and len(fed) >= limit
            if full and all(form[end(link, "from")] == ONE for link in fed):
                moved.append(narrow(key, ONE))
        fed_rows = any(
            carries_rows(link) for key in ins[node_id] for link in wiring.into.get(key, ())
        )
        wanted = dict.fromkeys(outs[node_id], ROWS if fed_rows else EITHER)
        for link in wiring.out.get(node_id, ()):  # the input it feeds says what this output may be
            wanted[end(link, "from")] &= form[end(link, "to")]
        moved += [narrow(key, forms) for key, forms in wanted.items()]
        for these, those in ((outs, ins), (ins, outs)):  # no column on one side: none on the other
            if all(form[key] == ONE for key in these[node_id]):
                moved += [narrow(key, ONE) for key in those[node_id]]
        return any(moved)

    through = dict.fromkeys(i for i, n in nodes.items() if _passes_on(n))
    queue, queued = deque(through), set(through)
    while queue:
        node_id = queue.popleft()
        queued.discard(node_id)
        if settle(node_id):
            near = (*wiring.feeders.get(node_id, ()), *wiring.targets.get(node_id, ()), node_id)
            for other in near:
                if other in through and other not in queued:
                    queue.append(other)
                    queued.add(other)

    answer: dict[str, dict[str, list[str]]] = {i: {} for i in nodes}
    for (node_id, port_id), port in ports.items():
        kinds = {"one": port.type, "rows": f"{port.type}_rows"}
        found = {"scores"} if port.type == "scores" else {kinds[f] for f in form[node_id, port_id]}
        answer[node_id][port_id] = [k for k in LINK_TYPES if k in found and k in allowed] or [
            port.type
        ]
    return answer
