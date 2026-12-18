"""The graph check: every reason a rule graph cannot score, as plain-sentence problems.

``check`` is total: any JSON in, a list of problems out, never an exception. Ported from the
spike's graph-engine.js with the extra codes the plan lists.
"""

import copy
import math
from collections import deque
from contextlib import suppress
from dataclasses import dataclass, field
from fractions import Fraction

from core.rule_graph import model
from core.rule_graph.catalogue import (
    COMBINE_TYPES,
    COMPARE_OPS,
    FIELD_KINDS,
    LINK_TYPES,
    NODE_TYPES,
    ports_of,
    weighted_entries,
)
from core.rule_graph.units import (
    INT_MAX,
    MAX_DECIMALS,
    MAX_ROWS,
    decimal_text,
    parse_decimal,
    whole,
)


@dataclass
class Problem:
    level: str  # "error" | "note"
    code: str
    message: str
    nodes: list = field(default_factory=list)
    links: list = field(default_factory=list)
    field: str = ""  # pop-up field key ("port:score", "table", "value"), or ""
    #: An error that is shown (red, on the node) but does not stop a Save or a preview: the graph
    #: still works, the page only tells what is wrong with it.
    blocking: bool = True

    def as_json(self) -> dict:
        return {
            "level": self.level,
            "code": self.code,
            "message": self.message,
            "nodes": list(self.nodes),
            "links": list(self.links),
            "field": self.field,
        }


def errors(problems: list[Problem]) -> list[Problem]:
    return [p for p in problems if p.level == "error" and p.blocking]


def _type_label(type_id) -> str:
    link_type = LINK_TYPES.get(type_id) if isinstance(type_id, str) else None
    return link_type.label.lower() if link_type else str(type_id)


def _is_number(value) -> bool:
    if isinstance(value, bool):
        return False
    return isinstance(value, int) or (isinstance(value, float) and math.isfinite(value))


_BOUND_LABELS = {"min": "Lowest", "max": "Highest", "limit": "Time limit"}


def _too_big(key, value) -> bool:
    """A stored bound the engine cannot hold: the columns stop at ``INT_MAX``."""
    return key in _BOUND_LABELS and _is_number(value) and abs(value) > INT_MAX


def _range_sentence(key) -> str:
    return f"“{_BOUND_LABELS[key]}” must be between -{INT_MAX} and {INT_MAX}."


def _name(n: dict) -> str:
    spec = NODE_TYPES.get(n.get("type")) if isinstance(n.get("type"), str) else None
    return f"“{n.get('label') or (spec.label if spec else n.get('type'))}”"


def _view(n: dict) -> dict:
    """The node with a dict ``settings`` so the catalogue's port functions cannot trip."""
    return n if isinstance(n.get("settings"), dict) else {**n, "settings": {}}


def _str_end(end) -> bool:
    return (
        isinstance(end, dict)
        and isinstance(end.get("node"), str)
        and isinstance(end.get("port"), str)
    )


def check(graph: object) -> list[Problem]:
    return analyse(graph)[0]


def analyse(graph: object) -> tuple[list[Problem], list[str]]:
    """The problems of ``graph`` and its row nodes: the nodes whose output is one value per row of a list
    (a column), which the editor draws as Rows links. One walk gives both."""
    found, shape = _analyse(graph)
    return found, [i for i, s in shape.items() if s is not None]


def port_kinds(
    graph: dict, rows: list[str], allowed: tuple[str, ...] | None = None
) -> dict[str, dict[str, list[str]]]:
    """For every port of every node: the kinds of link it can still take (an input) or give (an output), as
    ``LINK_TYPES`` keys in legend order, given how the graph is wired. ``rows`` are the row nodes ``analyse`` found; ``allowed`` (``catalogue.link_kinds(scope)``) drops the kinds a
    graph of this kind cannot produce, so the editor never draws a kind its legend lacks.

    A value is one value or one per row. Statically: a column node (a List, Sum's inputs, ...) fixes it, a scalar
    node takes one value, any other node takes either and gives rows when any input is rows. Wiring narrows
    that until nothing changes: a column into a node leaves its outputs rows only, and an output wired into a
    one-value input leaves the node's inputs one-value only (and so on upstream, whichever end was wired last).
    A port of judges' scores has one kind whatever the form."""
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
    through: set[str] = set()  # nodes whose outputs follow their inputs
    for i, n in nodes.items():
        spec, kind = NODE_TYPES[n["type"]], n["type"]
        passing = spec.kind == "calc" and kind not in _REDUCERS + _SCALAR_ONLY + COMBINE_TYPES
        if passing:
            through.add(i)
        for p in ports[i].values():
            if p.shape == "row" or kind in COMBINE_TYPES:
                fixed = {ROWS} if p.dir == "out" else both
            elif p.dir == "in":
                fixed = (
                    {ROWS}
                    if kind in _COLUMN_IN
                    else {ONE}
                    if kind in _SCALAR_ONLY or spec.kind == "final"
                    else both
                )
            elif spec.kind == "input":
                fixed = {ONE}
            else:
                fixed = both if passing else {ONE}
            if (
                allowed is not None and p.type != "scores"
            ):  # a form this graph cannot carry is no form at all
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
    near: dict[str, set[str]] = {}  # the pass-through nodes a node's forms can change
    for fn, _fp, tn, _tp, _how in links:
        near.setdefault(fn, set()).add(tn)
        near.setdefault(tn, set()).add(fn)
    into: dict[str, list] = {}
    outof: dict[str, list] = {}
    for link in links:
        into.setdefault(link[2], []).append(link)
        outof.setdefault(link[0], []).append(link)
    queue = deque(through)
    queued = set(through)
    while queue:
        i = queue.popleft()
        queued.discard(i)
        outs = [(i, p.id) for p in ports[i].values() if p.dir == "out"]
        ins = [(i, p.id) for p in ports[i].values() if p.dir == "in"]
        wanted: dict[tuple, frozenset] = {}
        if any(
            how == ROWS for *_, how in into.get(i, ())
        ):  # a column wired in: every output is a column
            wanted.update({o: frozenset((ROWS,)) for o in outs})
        for _fn, fp, tn, tp, _how in outof.get(
            i, ()
        ):  # the input it feeds says what this output may be
            wanted[i, fp] = wanted.get((i, fp), both) & form[tn, tp]
        moved = False
        held: dict[tuple, list] = {}
        for link in into.get(i, ()):
            held.setdefault((i, link[3]), []).append(link)
        for (
            q,
            got,
        ) in (
            held.items()
        ):  # a full input fed only by outputs that are one value is a one-value input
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
        for these, those in (
            (outs, ins),
            (ins, outs),
        ):  # nothing on one side can be a column: nor the other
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


def _analyse(graph: object) -> tuple[list[Problem], dict]:
    """The problems of ``graph`` and the shape of each node (see ``_check_shapes``)."""
    try:
        graph = model.read(graph)
    except model.GraphFormatError as exc:
        return [Problem("error", "format", str(exc))], {}
    out: list[Problem] = []
    scoring = graph.get("league") in model.SCORING_SCOPES

    def problem(level, code, message, nodes=(), links=(), field=""):
        out.append(Problem(level, code, message, list(nodes), list(links), field))

    # Nodes: one index of the usable ones.
    by_id: dict[str, dict] = {}
    for n in graph["nodes"]:
        node_id = n.get("id")
        if not isinstance(node_id, str) or not node_id:
            problem("error", "format", "A node has no id.")
            continue
        if node_id in by_id:
            problem("error", "duplicate-id", f"Two nodes share the id {node_id}.", [node_id])
            continue
        by_id[node_id] = n
        if not isinstance(n.get("type"), str) or n["type"] not in NODE_TYPES:
            problem("error", "unknown-type", f"{_name(n)} has an unknown type.", [node_id])
    known = {i: _view(n) for i, n in by_id.items() if n.get("type") in NODE_TYPES}
    finals = [i for i, n in known.items() if NODE_TYPES[n["type"]].kind == "final"]
    league = graph.get("league")
    for i, n in known.items():
        if league not in NODE_TYPES[n["type"]].scopes:
            problem(
                "error",
                "wrong-scope",
                f"{_name(n)} cannot be used in this kind of graph; take it out.",
                [i],
            )
    final_name = "Score" if scoring else "Final score"
    if len(finals) != 1:
        problem(
            "error",
            "final-count",
            f"There are {len(finals)} {final_name}s; there must be exactly one."
            if finals
            else f"There is no {final_name}; add exactly one.",
            finals,
        )

    # Links. Each node's ports are computed once (a List node has one port per field).
    port_map = {i: {p.id: p for p in ports_of(n)} for i, n in known.items()}
    ok_links: list[dict] = []
    for link in graph["links"]:
        link_id = link.get("id")
        ends = (link.get("from"), link.get("to"))
        if not all(_str_end(e) for e in ends) or not all(e["node"] in known for e in ends):
            problem("error", "link-end", "A link ends at a node that is not there.", [], [link_id])
            continue
        a, b = known[ends[0]["node"]], known[ends[1]["node"]]
        ports = (
            port_map[a["id"]].get(ends[0]["port"]),
            port_map[b["id"]].get(ends[1]["port"]),
        )
        if b["type"] == "hand" and ends[1]["port"] == "else":
            problem(
                "error",
                "typed-in-input",
                f"{_name(b)} takes no link: a typed-in score is an input, nothing is wired into it."
                " Wire its score into an If to use another number when none is typed.",
                [a["id"], b["id"]],
                [link_id],
            )
            continue
        if not all(ports):
            problem(
                "error",
                "port-missing",
                f"A link from {_name(a)} to {_name(b)} uses a port that no longer exists"
                " (a setting changed the ports).",
                [a["id"], b["id"]],
                [link_id],
            )
            continue
        pa, pb = ports
        if pa.dir != "out" or pb.dir != "in":
            problem(
                "error",
                "direction",
                f"A link from {_name(a)} to {_name(b)} does not run from an output to an input.",
                [a["id"], b["id"]],
                [link_id],
            )
            continue
        if pa.type != pb.type:
            problem(
                "error",
                "type-mismatch",
                f"{_name(a)} gives {_type_label(pa.type)} but “{pb.label}” of {_name(b)}"
                f" needs {_type_label(pb.type)}.",
                [a["id"], b["id"]],
                [link_id],
                f"port:{pb.id}",
            )
        ok_links.append(link)

    into: dict[tuple[str, str], list[dict]] = {}
    feeders: dict[str, list[str]] = {}
    outgoing: dict[str, list[str]] = {}
    for link in ok_links:
        a, b = link["from"], link["to"]
        into.setdefault((b["node"], b["port"]), []).append(link)
        feeders.setdefault(b["node"], []).append(a["node"])
        outgoing.setdefault(a["node"], []).append(b["node"])

    for node_id, n in known.items():
        for p in port_map[node_id].values():
            if p.dir != "in":
                continue
            wired = into.get((node_id, p.id), [])
            if len(wired) < p.min:
                problem(
                    "error",
                    "needs-input",
                    f"{_name(n)} needs {'a link' if p.min == 1 else f'{p.min} links'} into “{p.label}”.",
                    [node_id],
                    [],
                    f"port:{p.id}",
                )
            if p.max is not None and len(wired) > p.max:
                problem(
                    "error",
                    "too-many",
                    f"{_name(n)}: “{p.label}” takes at most {p.max} link{'' if p.max == 1 else 's'}"
                    f" but has {len(wired)}.",
                    [node_id],
                    [link.get("id") for link in wired],
                    f"port:{p.id}",
                )

    cycle = _find_cycle(known, outgoing)
    if cycle:
        problem(
            "error",
            "cycle",
            "The graph loops back on itself through "
            + " → ".join(_name(known[i]) for i in cycle)
            + ".",
            cycle,
        )

    # Dangling: reverse reachability from Final.
    feeds = set(finals)
    stack = list(finals)
    while stack:
        for src in feeders.get(stack.pop(), ()):
            if src not in feeds:
                feeds.add(src)
                stack.append(src)
    if finals:
        for node_id, n in known.items():
            if node_id in feeds:
                continue
            if NODE_TYPES[n["type"]].kind == "input":
                problem(
                    "note",
                    "unused-input",
                    f"{_name(n)} is not used: nothing wired from it reaches the result."
                    if scoring
                    else f"{_name(n)} is on the judge screen but nothing scores it.",
                    [node_id],
                )
            else:
                problem(
                    "note" if scoring else "error",  # a part added later arrives unwired
                    "dangling",
                    f"{_name(n)} does not lead to the {final_name}; wire it in or remove it.",
                    [node_id],
                )

    _check_setting_types(known, problem)
    _check_settings(known, problem)
    shape = _check_shapes(known, port_map, finals, into, feeders, outgoing, problem)
    _check_divisors(known, into, problem)
    _check_weighted_wiring(known, into, problem)
    _check_part_scores(known, feeders, problem)
    if not scoring:
        _check_binds(graph, known, problem)
    return out, shape


def _find_cycle(known: dict, outgoing: dict) -> list[str]:
    """One cycle as a list of node ids, or []. Iterative: graphs can be thousands deep."""
    state: dict[str, int] = {}  # 1 on the path, 2 done
    for root in known:
        if root in state:
            continue
        path = [root]
        iters = [iter(outgoing.get(root, ()))]
        state[root] = 1
        while path:
            for nxt in iters[-1]:
                if state.get(nxt) == 1:
                    return [*path[path.index(nxt) :], nxt]
                if nxt not in state:
                    state[nxt] = 1
                    path.append(nxt)
                    iters.append(iter(outgoing.get(nxt, ())))
                    break
            else:
                state[path.pop()] = 2
                iters.pop()
    return []


_TEXT, _NUM, _NUM_OR_NONE = "text", "number", "number or none"
_DEC = "a number (written as text)"
# Per node type: the settings a pop-up writes and the kind each must have when it is stored (a
# missing one is fine: the engine has a default). A tuple lists the only values an option takes.
_SETTING_TYPES: dict[str, dict] = {
    "count": {"min": _NUM_OR_NONE, "max": _NUM_OR_NONE},
    "capped": {"max": _NUM},
    "time": {"limit": _NUM_OR_NONE},
    "list": {"fields": "list"},
    "compare": {"op": COMPARE_OPS},
    "lookup": {"values": "list"},
    "trim": {"drop": _NUM, "from": _NUM},
    "normalize": {"mode": ("none", "max", "best"), "maximum": _DEC, "to": _DEC},
    "places": {"top": _TEXT, "base": _DEC},
    "weighted": {"mode": ("percent", "points"), "entries": "list"},
    "assessed": {"part": _TEXT, "questions": "list"},
    "competition": {"part": _TEXT},
    "round": {"decimals": _NUM, "mode": ("up", "even")},
    "hand": {"key": _TEXT, "max": _DEC},
    "allstages": {"combine": ("average", "sum")},
}


def _fits(value, kind) -> bool:
    if isinstance(kind, tuple):
        return isinstance(value, str) and value in kind
    if kind == _NUM:
        return _is_number(value)
    if kind == _TEXT:
        return isinstance(value, str)
    if kind == _DEC:
        return isinstance(value, int | str) and not isinstance(value, bool)
    if kind == _NUM_OR_NONE:
        return value is None or _is_number(value)
    return isinstance(value, list)  # "list"


def _check_setting_types(known, problem):
    """A setting of the wrong kind (a forged save: an option that is a list, text for a number)."""
    for node_id, n in known.items():
        if model.non_finite(n):
            problem(
                "error", "setting-type", f"{_name(n)} holds a number that is not finite.", [node_id]
            )
        for key, kind in _SETTING_TYPES.get(n["type"], {}).items():
            if key in n["settings"] and not _fits(n["settings"][key], kind):
                problem(
                    "error",
                    "setting-type",
                    f"{_name(n)}: the setting “{key}” is not a valid value"
                    f" (it must be {'one of ' + ', '.join(kind) if isinstance(kind, tuple) else kind}).",
                    [node_id],
                    [],
                    key,
                )
            elif _too_big(key, n["settings"].get(key)):
                _setting_problem(problem, n, key, _range_sentence(key))


def _setting_problem(problem, n, key, message, code="setting-type"):
    problem("error", code, f"{_name(n)}: {message}", [n["id"]], [], key)


def _check_settings(known, problem):
    for node_id, n in known.items():
        s, kind = n["settings"], n["type"]
        if kind == "number":
            value = s.get("value")
            if value is None or (isinstance(value, str) and not value.strip()):
                problem(
                    "error", "number-value", f"{_name(n)} needs a number.", [node_id], [], "value"
                )
            elif not isinstance(value, int | str) or isinstance(value, bool):
                _setting_problem(
                    problem, n, "value", "the setting “value” must be a number written as text."
                )
            else:
                try:
                    parse_decimal(value)
                except ValueError as error:
                    problem("error", "number-value", f"{_name(n)}: {error}", [node_id], [], "value")
        elif kind == "lookup":
            values = s.get("values")
            if isinstance(values, list):
                if len(values) > MAX_ROWS:
                    _setting_problem(
                        problem, n, "values", f"at most {MAX_ROWS} numbers to look up."
                    )
                elif not values:
                    problem(
                        "error",
                        "lookup-empty",
                        f"{_name(n)} needs at least one number to look up.",
                        [node_id],
                        [],
                        "values",
                    )
                for item in values[:MAX_ROWS]:
                    try:
                        parse_decimal(item)
                    except ValueError:
                        _setting_problem(
                            problem,
                            n,
                            "values",
                            f"“{item}” in the list of numbers is not a number.",
                        )
        elif kind == "list":
            for code, message in _field_problems(s.get("fields")):
                _setting_problem(problem, n, "fields", message, code)
        elif kind in _SCORING_SETTINGS:
            _SCORING_SETTINGS[kind](n, s, problem)
        elif kind == "capped" and not (_is_number(s.get("max")) and s["max"] >= 1):
            problem(
                "error",
                "capped-max",
                f"{_name(n)} needs a highest value of at least 1.",
                [node_id],
                [],
                "max",
            )


def _decimal_problem(problem, n, key, label):
    """A setting that must be a number of at most 6 decimals (the engine reads a bad one as 0)."""
    try:
        parse_decimal(n["settings"].get(key))
    except ValueError as error:
        problem("error", "number-value", f"{_name(n)}: {label}: {error}", [n["id"]], [], key)


def _check_trim(n, s, problem):
    for key, label in (("drop", "drop"), ("from", "from")):
        if key in s and _is_number(s[key]) and not 1 <= s[key] <= INT_MAX:
            _setting_problem(problem, n, key, f"“{label}” must be a whole number of at least 1.")


def _check_normalize(n, s, problem):
    for key in ("maximum", "to"):
        if key in s and _fits(s[key], _DEC):
            _decimal_problem(problem, n, key, key)


def _check_places(n, s, problem):
    if _fits(s.get("base"), _DEC) and "base" in s:
        _decimal_problem(problem, n, "base", "base")
    top = s.get("top")
    if isinstance(top, str):
        items = [t.strip() for t in top.split(",") if t.strip()]
        if len(items) > MAX_ROWS:
            _setting_problem(problem, n, "top", f"at most {MAX_ROWS} places.")
        for item in items[:MAX_ROWS]:
            try:
                parse_decimal(item)
            except ValueError:
                _setting_problem(
                    problem, n, "top", f"“{item}” is not a number of points.", "number-value"
                )


def _check_keyed_rows(n, s, problem, setting, number_key, noun):
    """Rows with a port-safe, unique key and a number (``entries``: weight; ``questions``: top)."""
    rows = s.get(setting)
    if not isinstance(rows, list):
        return
    if len(rows) > MAX_ROWS:
        return _setting_problem(problem, n, setting, f"at most {MAX_ROWS} {noun}s.")
    keys = set()
    for i, e in enumerate(rows, 1):
        key = e.get("key") if isinstance(e, dict) else None
        if not isinstance(key, str) or not key:
            _setting_problem(problem, n, setting, f"{noun} {i} has no key.")
        elif _bad_key(key):
            _setting_problem(
                problem, n, setting, _KEY_CHARS.format(f"the key “{key}”"), "key-chars"
            )
        elif key in keys:
            _setting_problem(problem, n, setting, f"two {noun}s share the key “{key}”.")
        else:
            keys.add(key)
        try:
            parse_decimal(e.get(number_key) if isinstance(e, dict) else None)
        except ValueError:
            _setting_problem(
                problem,
                n,
                setting,
                f"the {number_key} of {noun} {i} is not a number.",
                "number-value",
            )


def _check_weighted(n, s, problem):
    _check_keyed_rows(n, s, problem, "entries", "weight", "entry")


def _check_assessed(n, s, problem):
    _check_keyed_rows(n, s, problem, "questions", "top", "question")


def _check_round(n, s, problem):
    decimals = s.get("decimals")
    if _is_number(decimals) and whole(decimals) not in range(MAX_DECIMALS + 1):
        _setting_problem(problem, n, "decimals", f"“decimals” must be from 0 to {MAX_DECIMALS}.")


#: What a typed-in score may hold at most: the column that stores them takes 9999.99.
HAND_MAXIMUM = 1000


def _check_hand(n, s, problem):
    if _fits(s.get("max"), _DEC) and "max" in s:
        _decimal_problem(problem, n, "max", "max")
        try:
            value = parse_decimal(s["max"])
        except ValueError:
            return
        if not 0 < value <= HAND_MAXIMUM:
            _setting_problem(
                problem, n, "max", f"“max” must be above 0 and at most {HAND_MAXIMUM}."
            )


_SCORING_SETTINGS = {
    "trim": _check_trim,
    "normalize": _check_normalize,
    "places": _check_places,
    "weighted": _check_weighted,
    "assessed": _check_assessed,
    "round": _check_round,
    "hand": _check_hand,
}

_KEY_CHARS = "{} cannot contain “/” or “.”."


def _bad_key(key) -> bool:
    """A key that cannot be part of a port id (``<field>.<option>``) or of the Connect to... choice."""
    return "/" in key or "." in key


def _field_problems(fields) -> list[tuple[str, str]]:
    """``(code, sentence)`` for each fault in a List node's fields."""
    if not isinstance(fields, list):
        return []  # reported by the setting type
    if len(fields) > MAX_ROWS:
        return [("too-many-fields", f"a List can have at most {MAX_ROWS} fields.")]
    found, keys = [], set()
    for i, f in enumerate(fields, 1):
        if not isinstance(f, dict):
            found.append(("setting-type", f"field {i} is not a field."))
            continue
        key = f.get("key")
        if not isinstance(key, str) or not key:
            found.append(("setting-type", f"field {i} has no key."))
        elif _bad_key(key):
            found.append(("key-chars", _KEY_CHARS.format(f"the key “{key}”")))
        elif key in keys:
            found.append(("setting-type", f"two fields share the key “{key}”."))
        else:
            keys.add(key)
        for bound in ("min", "max"):
            if bound in f and f[bound] is not None and whole(f[bound]) is None:
                found.append(
                    (
                        "setting-type",
                        f"field “{key}”: “{_BOUND_LABELS[bound]}” must be a whole number.",
                    )
                )
            elif _too_big(bound, f.get(bound)):
                found.append(("setting-type", f"field “{key}”: {_range_sentence(bound)}"))
        if f.get("kind") not in FIELD_KINDS:
            kinds = ", ".join(FIELD_KINDS)
            found.append(("setting-type", f"field “{key}” has no valid kind (one of {kinds})."))
        elif f["kind"] == "choice":
            options = f.get("options")
            option_keys = (
                [o.get("key") for o in options if isinstance(o, dict)]
                if isinstance(options, list)
                else None
            )
            if not option_keys or not all(isinstance(k, str) and k for k in option_keys):
                found.append(
                    ("setting-type", f"choice field “{key}” needs options that each have a key.")
                )
            elif any(_bad_key(k) for k in option_keys):
                found.append(("key-chars", _KEY_CHARS.format(f"an option key of “{key}”")))
            elif len(set(option_keys)) != len(option_keys):
                found.append(
                    ("setting-type", f"choice field “{key}” has two options with the same key.")
                )
    return found


# How each number-making node passes on "may be a fraction": from which of its ports.
_FRAC_FROM = {
    "add": None, "subtract": None, "multiply": None, "min": None, "max": None, "sum": None,
    "product": None, "running_sum": None, "if": ("then", "else"), "power": ("base",),
}  # fmt: skip
_REDUCERS = ("sum", "product", "count_yes")  # take a column, give one value
_COLUMN_IN = (*_REDUCERS, "running_count", "running_sum")  # take a column


def _decimals(value) -> bool:
    try:
        return parse_decimal(value).denominator != 1
    except ValueError:
        return False


def _check_shapes(known, port_map, finals, into, feeders, outgoing, problem):
    """Walk the wiring from the inputs: is each value one number or one per row (of which list), and may it
    be a fraction? Reports mixed lists, reducers fed one value, a column or a fraction at Final, and a
    fractional exponent. Nodes inside a loop are never reached (the cycle is reported on its own).
    Returns the shape of each node reached."""
    waiting = {i: len(feeders.get(i, ())) for i in known}
    order = [i for i, d in waiting.items() if d == 0]
    shape: dict[str, object] = {}  # None: one value; else the id of the list the column belongs to
    frac: dict[str, bool] = {}
    for node_id in order:  # grows while we go
        n = known[node_id]
        kind = n["type"]
        if kind in _SCALAR_ONLY:
            _check_scalar_inputs(n, port_map[node_id], into, shape, problem)
        sources = {
            p.id: [link["from"]["node"] for link in into.get((node_id, p.id), [])]
            for p in port_map[node_id].values()
            if p.dir == "in"
        }
        in_shapes = [shape[s] for port in sources.values() for s in port if s in shape]
        columns = list(dict.fromkeys(x for x in in_shapes if x is not None))
        out_shape = columns[0] if columns else None
        if kind in _COLUMN_IN:
            if sources.get("in") and not columns:
                problem(
                    "error",
                    "needs-column",
                    f"{_name(n)} needs a column of rows (from a List), but gets a single value.",
                    [node_id],
                    [],
                    "port:in",
                )
            if kind in ("sum", "product", "count_yes"):
                out_shape = None
        if len(columns) > 1:
            problem(
                "error",
                "column-mismatch",
                f"{_name(n)} mixes rows of {len(columns)} different lists; "
                "it can only combine values of one list.",
                [node_id, *columns],
            )
        if kind == "list":
            out_shape = node_id
        elif kind in COMBINE_TYPES:
            out_shape = "questions"
        port_ids = _FRAC_FROM.get(kind, ())
        ports = list(sources) if port_ids is None else port_ids
        if kind == "number":
            out_frac = _decimals(n["settings"].get("value"))
        elif kind in ("divide", "mean"):
            out_frac = True
        elif kind == "round":
            out_frac = whole(n["settings"].get("decimals")) not in (None, 0)
        elif kind == "lookup":
            values = n["settings"].get("values")
            out_frac = isinstance(values, list) and any(_decimals(v) for v in values)
        else:
            out_frac = any(frac.get(s) for p in ports for s in sources.get(p, ()))
        if kind == "power" and any(frac.get(s) for s in sources.get("exponent", ())):
            problem(
                "error",
                "exponent-fraction",
                f"{_name(n)}: the exponent can be a fraction; use a whole number (or add a Round node).",
                [node_id],
                [],
                "port:exponent",
            )
        if NODE_TYPES[kind].kind == "final":
            _check_final(n, sources, known, shape, frac, into, problem)
        shape[node_id], frac[node_id] = out_shape, out_frac
        for target in outgoing.get(node_id, ()):
            waiting[target] -= 1
            if waiting[target] == 0:
                order.append(target)
    return shape


_SCALAR_ONLY = ("normalize", "places", "weighted", "mean", "part_score", "hand")


def _check_scalar_inputs(n, ports, into, shape, problem):
    """These nodes take one number per team: a column of per-question values needs a Sum first."""
    for port in ports.values():
        for link in into.get((n["id"], port.id), []) if port.dir == "in" else []:
            if shape.get(link["from"]["node"]) is not None:
                problem(
                    "error",
                    "needs-scalar",
                    f"{_name(n)} gets one value per question at “{port.label}”; "
                    "add a Sum so it gets a single number.",
                    [n["id"], link["from"]["node"]],
                    [link.get("id")],
                    f"port:{port.id}",
                )


def _check_final(n, sources, known, shape, frac, into, problem):
    final_name = "Score" if n["type"] == "result" else "Final score"
    for port, ids in sources.items():
        links = [link.get("id") for link in into.get((n["id"], port), [])]
        for src in ids:
            if shape.get(src) is not None:
                problem(
                    "error",
                    "column-at-final",
                    f"{_name(known[src])} gives one value per row of a list; "
                    f"add a Sum or Count so the {final_name} gets a single number.",
                    [n["id"], src],
                    links,
                    f"port:{port}",
                )
            elif n["type"] == "final" and port in ("score", "raw") and frac.get(src):
                problem(
                    "error",
                    "fraction-at-final",
                    f"{_name(known[src])} can give a fraction of a point at the "
                    f"{'score' if port == 'score' else 'raw score'}; add a Round node before the Final score.",
                    [n["id"], src],
                    links,
                    f"port:{port}",
                )


def _check_divisors(known, into, problem):
    for node_id, n in known.items():
        if n["type"] != "divide":
            continue
        for link in into.get((node_id, "b"), []):
            src = known[link["from"]["node"]]
            if src["type"] == "number":
                try:
                    zero = parse_decimal(src["settings"].get("value")) == 0
                except ValueError:
                    zero = False
                if zero:
                    problem(
                        "error",
                        "divide-by-zero",
                        f"{_name(n)} divides by {_name(src)}, which is 0.",
                        [node_id, src["id"]],
                        [link.get("id")],
                        "port:b",
                    )


def _check_part_scores(known, feeders, problem):
    """A Score on its pages must follow exactly one document or interview (any nodes between)."""
    for node_id, n in known.items():
        if n["type"] != "part_score":
            continue
        seen, stack, items = {node_id}, [node_id], []
        while stack:
            for source in feeders.get(stack.pop(), ()):
                if source in seen:
                    continue
                seen.add(source)
                if known[source]["type"] == "assessed":
                    items.append(source)
                stack.append(source)
        if len(items) != 1:
            problem(
                "error",
                "part-score-item",
                f"{_name(n)}: Score on its pages must follow exactly one document or interview.",
                [node_id, *items],
            )


def _check_weighted_wiring(known, into, problem):
    """Notes on a Weighted node: an entry nothing feeds, and percent weights that do not add up to 100."""
    for node_id, n in known.items():
        if n["type"] != "weighted":
            continue
        wired = 0
        for e in weighted_entries(n):
            if not into.get((node_id, f"in.{e['key']}")):
                shown = e["label"] if isinstance(e.get("label"), str) and e["label"] else e["key"]
                problem(
                    "note",
                    "entry-unwired",
                    f"{_name(n)}: “{shown}” has no link, so it counts 0.",
                    [node_id],
                    [],
                    f"port:in.{e['key']}",
                )
            else:
                with suppress(ValueError):  # a bad weight is reported as a setting problem
                    wired += parse_decimal(e.get("weight"))
        if n["settings"].get("mode") != "points" and wired and abs(wired - 100) > Fraction(1, 100):
            problem(
                "note",
                "weights-total",
                f"{_name(n)}: the weights of the wired entries add up to {decimal_text(wired)},"
                " not 100.",
                [node_id],
                [],
                "entries",
            )


def _check_binds(graph, known, problem):
    inputs = {i: n for i, n in known.items() if NODE_TYPES[n["type"]].kind == "input"}
    # normalize_binds edits in place: run it on a copy and report what it cleared.
    probe = copy.deepcopy({"league": graph.get("league"), "nodes": list(known.values())})
    before = {n["id"]: n.get("binds") for n in probe["nodes"]}
    notes = model.normalize_binds(probe)
    cleared = [n["id"] for n in probe["nodes"] if before[n["id"]] and not n.get("binds")]
    for node_id, note in zip(cleared, notes, strict=False):
        problem("note", "bind-cleared", note, [node_id])
    for node_id, n in inputs.items():
        if not n.get("binds") and node_id not in cleared:
            problem(
                "note",
                "no-binds",
                f"{_name(n)} is not linked to a field of the judge screen, so it always scores its default.",
                [node_id],
            )
