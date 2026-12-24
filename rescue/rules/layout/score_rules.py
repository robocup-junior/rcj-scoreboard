"""The shape of ``layout["score_rules"]`` (spec D108): the score actions of the judge screen's flows,
compiled by :mod:`rescue.judge.flow_rules` and evaluated by :mod:`rescue.judge.controls`.

``RULE = {"id", "if": EXPR, "op": "add" | "set" | "at_least", "input", "field"?, "n" | "value",
"scope": "stretch" | "tile" | "run"}``;
``EXPR = {"is": SRC, "value"} | {"isnot": SRC, "value"} | {"cmp": SRC, "op", "n"} | {"all": [EXPR]}
| {"any": [EXPR]} | {"not": EXPR}``; ``SRC = {"answer": control id} | {"map": name} | {"run": name}``.
``{"all": []}`` is always true (a loop starts the action), ``{"any": []}`` never (an unconnected
condition). A source with no value yet (an unanswered question, a fact the row does not have) makes
``is``, ``isnot`` and ``cmp`` false; ``not`` turns that false into true.
"""

from __future__ import annotations

MAX_RULES = 200
MAX_DEPTH = 8
MAX_NODES = 40  # per rule

OPS = ("add", "set", "at_least")
SCOPES = ("stretch", "tile", "run")
COMPARE = ("<", "≤", "=", "≥", ">")
YES_NO = ("yes", "no")
#: What each source says: its words (an enum) or None for a whole number.
SOURCES: dict[str, dict[str, tuple[str, ...] | None]] = {
    "map": {
        "kind": ("normal", "blue", "black"),
        "zone": YES_NO,
        "has_zone": YES_NO,
        "victims": None,
        "linear": ("linear", "floating"),
    },
    "run": {"clock": YES_NO, "left": None, "round": None, "last": YES_NO},
}
LOGIC = ("is", "isnot", "cmp", "all", "any", "not")


def whole(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def amount_key(op: str) -> str:
    """The key that holds a rule's number: ``n`` for an *add*, ``value`` otherwise."""
    return "n" if op == "add" else "value"


def source_words(src, controls: dict) -> tuple[tuple[str, ...] | None, str]:
    """``(words, problem)`` of a source: its words (None: a number) and ``""``, or ``(None, why)``."""
    if not isinstance(src, dict) or len(src) != 1:
        return None, "reads something that is not a source"
    ((group, name),) = src.items()
    if group == "answer":
        control = controls.get(name) if isinstance(name, str) else None
        if control is None:
            return None, "reads the answer of a question the rules do not have"
        if control.get("kind", "yesno") != "yesno":
            return None, f"reads “{control.get('label', name)}”, which is not a Yes/No question"
        return YES_NO, ""
    if name in SOURCES.get(group, {}):
        return SOURCES[group][name], ""
    return None, "reads a fact that does not exist"


def expr_problems(expr, controls: dict) -> list[str]:
    """Plain sentence ends (``"... "`` after a rule's name) for everything wrong with ``expr``;
    ``[]`` when it can be evaluated."""
    found: list[str] = []
    nodes = [0]

    def walk(node, depth):
        nodes[0] += 1
        if depth > MAX_DEPTH:
            found.append(f"has conditions nested more than {MAX_DEPTH} deep")
            return False
        if nodes[0] == MAX_NODES + 1:
            found.append(f"has more than {MAX_NODES} conditions")
        if not isinstance(node, dict):
            found.append("has a condition that is not a condition")
            return False
        kinds = [k for k in LOGIC if k in node]
        if len(kinds) != 1:
            found.append("has a condition that says neither what it reads nor how")
            return False
        kind = kinds[0]
        if kind in ("all", "any"):
            if not isinstance(node[kind], list):
                found.append("has a list of conditions that is not a list")
                return False
            for child in node[kind]:
                walk(child, depth + 1)
        elif kind == "not":
            walk(node["not"], depth + 1)
        else:
            _leaf(node, kind, controls, found)
        return True

    walk(expr, 1)
    return found


def _leaf(node, kind, controls, found):
    words, why = source_words(node[kind], controls)
    if why:
        found.append(why)
        return
    if kind == "cmp":
        if words is not None:
            found.append("compares the size of something that is a yes or a word")
        if node.get("op") not in COMPARE:
            found.append("compares with a sign it does not know")
        if not whole(node.get("n")):
            found.append("compares with something that is not a whole number")
    elif words is None:
        found.append("asks if a number “is” something; it needs a comparison")
    elif node.get("value") not in words:
        found.append(f"compares with “{node.get('value')}”, which that source never has")
