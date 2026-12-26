"""Static port-kind fixed-point propagation for rule graphs (split out of ``check.py``)."""

from collections import deque

from core.rule_graph.catalogue import COMBINE_TYPES, LINK_TYPES, NODE_TYPES, ports_of

REDUCERS = ("sum", "product", "count_yes")  # take a column, give one value
COLUMN_IN = (*REDUCERS, "running_count", "running_sum")  # take a column
SCALAR_ONLY = ("normalize", "places", "weighted", "mean", "part_score", "hand")


def port_kinds(
    graph: dict, rows: list[str], allowed: tuple[str, ...] | None = None
) -> dict[str, dict[str, list[str]]]:
    """For every port of every node: the kinds of link it can still take (an input) or give (an output), as
    ``LINK_TYPES`` keys in legend order, given how the graph is wired."""
    ONE, ROWS = "one", "rows"
    both = frozenset((ONE, ROWS))
    nodes = {
        n["id"]: n
        for n in graph["nodes"]
        if n.get("type") in NODE_TYPES and isinstance(n.get("id"), str)
    }
    ports = {i: {p.id: p for p in ports_of(n)} for i, n in nodes.items()}
    row_ids = set(rows)
    form: dict[tuple[str, str], frozenset] = {}
    through: set[str] = set()
    for i, n in nodes.items():
        spec, kind = NODE_TYPES[n["type"]], n["type"]
        passing = spec.kind == "calc" and kind not in REDUCERS + SCALAR_ONLY + COMBINE_TYPES
        if passing:
            through.add(i)
        for p in ports[i].values():
            if p.shape == "row" or kind in COMBINE_TYPES:
                fixed = {ROWS} if p.dir == "out" else both
            elif p.dir == "in":
                fixed = (
                    {ROWS}
                    if kind in COLUMN_IN
                    else {ONE}
                    if kind in SCALAR_ONLY or spec.kind == "final"
                    else both
                )
            elif spec.kind == "input":
                fixed = {ONE}
            else:
                fixed = both if passing else {ONE}
            if allowed is not None and p.type != "scores":
                carried = ({ONE} if p.type in allowed else set()) | (
                    {ROWS} if f"{p.type}_rows" in allowed else set()
                )
                fixed = set(fixed) & carried or fixed
            form[i, p.id] = frozenset(fixed)
    links = []
    for k in graph["links"]:
        a, b = k.get("from") or {}, k.get("to") or {}
        pa = ports.get(a.get("node"), {}).get(a.get("port"))
        pb = ports.get(b.get("node"), {}).get(b.get("port"))
        if pa and pb and pa.dir == "out" and pb.dir == "in":
            carries = pa.shape == "row" or a["node"] in row_ids
            links.append((a["node"], pa.id, b["node"], pb.id, ROWS if carries else ONE))
    near: dict[str, set[str]] = {}
    into: dict[str, list] = {}
    outof: dict[str, list] = {}
    for link in links:
        fn, _fp, tn, _tp, _how = link
        near.setdefault(fn, set()).add(tn)
        near.setdefault(tn, set()).add(fn)
        into.setdefault(tn, []).append(link)
        outof.setdefault(fn, []).append(link)
    queue = deque(through)
    queued = set(through)
    while queue:
        i = queue.popleft()
        queued.discard(i)
        outs = [(i, p.id) for p in ports[i].values() if p.dir == "out"]
        ins = [(i, p.id) for p in ports[i].values() if p.dir == "in"]
        wanted: dict[tuple, frozenset] = {}
        if any(how == ROWS for *_, how in into.get(i, ())):
            wanted.update({o: frozenset((ROWS,)) for o in outs})
        for _fn, fp, tn, tp, _how in outof.get(i, ()):
            wanted[i, fp] = wanted.get((i, fp), both) & form[tn, tp]
        moved = False
        held: dict[tuple, list] = {}
        for link in into.get(i, ()):
            held.setdefault((i, link[3]), []).append(link)
        for q, got in held.items():
            limit = ports[i][q[1]].max
            if (
                limit is not None
                and len(got) >= limit
                and all(form[g[0], g[1]] == {ONE} for g in got)
            ):
                new = form[q] & {ONE}
                if new and new != form[q]:
                    form[q], moved = new, True
        for o in outs:
            new = form[o] & wanted.get(o, both)
            if new and new != form[o]:
                form[o], moved = new, True
        for these, those in ((outs, ins), (ins, outs)):
            if all(form[q] == {ONE} for q in these):
                for q in those:
                    new = form[q] & {ONE}
                    if new and new != form[q]:
                        form[q], moved = new, True
        if moved:
            for other in (*near.get(i, ()), i):
                if other in through and other not in queued:
                    queue.append(other)
                    queued.add(other)
    order = list(LINK_TYPES)
    answer: dict[str, dict[str, list[str]]] = {}
    for i, by_port in ports.items():
        answer[i] = {}
        for p in by_port.values():
            if p.type == "scores":
                found = {"scores"}
            else:
                found = {p.type if f == ONE else f"{p.type}_rows" for f in form[i, p.id]}
            keep = LINK_TYPES if allowed is None else allowed
            answer[i][p.id] = sorted((k for k in found if k in keep), key=order.index) or [p.type]
    return answer
