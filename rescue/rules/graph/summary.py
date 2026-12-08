"""The one-line setting summary shown on a node's face ("1.4", "a > b", "[5, 3, 1, 0, …]", "half up").

Built on the server beside the rules; the canvas only displays it, in the check answer and the page data.
Total: a garbled setting gives no line instead of an error.
"""

from rescue.rules.graph.catalogue import NODE_TYPES
from rescue.rules.graph.units import decimal_text, parse_decimal

MINUS, DASH, TIMES, DIVIDE = "\u2212", "\u2013", "\u00d7", "\u00f7"  # typographic
SHOWN_VALUES = 4
OPS = {"gt": ">", "gte": "≥", "lt": "<", "lte": "≤", "eq": "="}


def _int(value):
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _decimal(value) -> str:
    """A stored number as short text, or "" when it is not one."""
    if isinstance(value, bool) or not isinstance(value, int | str):
        return ""
    try:
        return decimal_text(parse_decimal(value))
    except ValueError:
        return ""


def _range(s) -> str:
    low, high = _int(s.get("min")), _int(s.get("max"))
    if low is not None and high is not None:
        return f"{low}{DASH}{high}"
    if low is not None:
        return f"≥ {low}"
    return f"≤ {high}" if high is not None else ""


def _compare(s) -> str:
    op = OPS.get(s.get("op")) if isinstance(s.get("op"), str) else None
    return f"a {op} b" if op else ""


def _lookup(s) -> str:
    values = s.get("values")
    if not isinstance(values, list):
        return ""
    shown = ", ".join(_decimal(v) or "?" for v in values[:SHOWN_VALUES])
    return f"[{shown}{', …' if len(values) > SHOWN_VALUES else ''}]"


def _text(line):
    return lambda s: line


_SUMMARIES = {
    "ticks": lambda s: "weighted" if s.get("countAs") == "number" else "one each",
    "count": _range,
    "capped": lambda s: f"0{DASH}{m}" if (m := _int(s.get("max"))) is not None else "",
    "list": lambda s: f"{len(f)} fields" if isinstance(f := s.get("fields"), list) else "",
    "time": lambda s: f"≤ {t} s" if (t := _int(s.get("limit"))) is not None else "",
    "number": lambda s: _decimal(s.get("value")),
    "add": _text("adds"),
    "subtract": _text(f"a {MINUS} b"),
    "multiply": _text(f"{TIMES} all"),
    "divide": _text(f"a {DIVIDE} b"),
    "power": _text("base ^ exponent"),
    "min": _text("lowest"),
    "max": _text("highest"),
    "round": _text("half up"),
    "compare": _compare,
    "if": _text("if / then / else"),
    "and": _text("all yes"),
    "or": _text("any yes"),
    "not": _text("not"),
    "sum": _text("sum of rows"),
    "product": _text("product of rows"),
    "count_yes": _text("yes count"),
    "running_count": _text("yes before"),
    "running_sum": _text("sum before"),
    "lookup": _lookup,
}


def summary_of(node: dict) -> str:
    """The node's most important setting as a short line; empty when it has none."""
    settings = node.get("settings")
    make = _SUMMARIES.get(node.get("type"))
    return make(settings if isinstance(settings, dict) else {}) if make else ""


def summaries_json(graph: dict) -> dict:
    """``{node id: summary}`` for the nodes that have one."""
    return {
        n["id"]: line for n in graph["nodes"] if n["type"] in NODE_TYPES and (line := summary_of(n))
    }
