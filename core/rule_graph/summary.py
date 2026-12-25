"""The one-line setting summary shown on a node's face ("1.4", "a > b", "[5, 3, 1, 0, …]", "half up").

Built on the server beside the rules; the canvas only displays it, in the check answer and the page data.
Total: a garbled setting gives no line instead of an error.
"""

import re
from fractions import Fraction

from core.rule_graph.catalogue import NODE_TYPES
from core.rule_graph.fields import OPS
from core.rule_graph.units import decimal_text, parse_decimal, whole
from core.text import counted

MINUS, DASH, TIMES, DIVIDE = "\u2212", "\u2013", "\u00d7", "\u00f7"  # typographic
SHOWN_VALUES = 4


def _decimal(value) -> str:
    """A stored number as short text, or "" when it is not one."""
    if isinstance(value, bool) or not isinstance(value, int | str):
        return ""
    try:
        return decimal_text(parse_decimal(value))
    except ValueError:
        return ""


def _range(s) -> str:
    low, high = whole(s.get("min")), whole(s.get("max"))
    if low is not None and high is not None:
        return f"{low}{DASH}{high}"
    if low is not None:
        return f"≥ {low}"
    return f"≤ {high}" if high is not None else ""


def _compare(s) -> str:
    sign, _words = OPS.get(s.get("op"), ("", "")) if isinstance(s.get("op"), str) else ("", "")
    return f"a {sign} b" if sign else ""


def _lookup(s) -> str:
    values = s.get("values")
    if not isinstance(values, list):
        return ""
    shown = ", ".join(_decimal(v) or "?" for v in values[:SHOWN_VALUES])
    return f"[{shown}{', …' if len(values) > SHOWN_VALUES else ''}]"


def _trim(s) -> str:
    drop, start = whole(s.get("drop")), whole(s.get("from"))
    if drop is None or start is None:
        return ""
    return f"trimmed, drop {drop} from {start} judges"


def _pick(s, key, table) -> str:
    value = s.get(key)
    return table.get(value, "") if isinstance(value, str) else ""


def _normalize(s) -> str:
    modes = {"none": "no scaling", "max": "to the maximum", "best": "to the best team"}
    mode, to = _pick(s, "mode", modes), _decimal(s.get("to"))
    return f"{mode}, scale {to}" if mode and to and s["mode"] != "none" else mode


def _places(s) -> str:
    top, base = s.get("top"), _decimal(s.get("base"))
    shown = (
        ", ".join(t.strip() for t in top.split(",") if t.strip()) if isinstance(top, str) else ""
    )
    return f"{shown}, then {base} {MINUS} place" if shown and base else ""


def _weighted(s) -> str:
    entries = s.get("entries")
    weights = [
        _decimal(e.get("weight")) or "?"
        for e in (entries if isinstance(entries, list) else [])
        if isinstance(e, dict)
    ]
    if not weights:
        return ""
    if s.get("mode") != "points":
        try:
            total = sum((parse_decimal(w) for w in weights), Fraction(0))
        except ValueError:
            return ""
        return f"= {decimal_text(total)} %"
    shown = " / ".join(weights[:SHOWN_VALUES]) + (" / …" if len(weights) > SHOWN_VALUES else "")
    return f"{TIMES} {shown}"


def _assessed(s) -> str:
    questions = s.get("questions")
    rows = [q for q in (questions if isinstance(questions, list) else []) if isinstance(q, dict)]
    if not rows:
        return ""
    top = sum((parse_decimal(t) for q in rows if (t := _decimal(q.get("top")))), Fraction(0))
    return f"{counted(len(rows), 'question')} \u00b7 max {decimal_text(top)}"


def _competition(s) -> str:
    part = s.get("part")
    if not isinstance(part, str) or not part:
        return ""
    return "place" if part == "gameplay" else "score"


PART_KINDS = {"document": "Document", "interview": "Interview"}


def type_line_of(node: dict) -> str:
    """The line under an ``assessed`` node's name: what it stands for. Empty for every other type."""
    if node["type"] != "assessed":
        return ""
    part = node["settings"].get("part")
    kind = re.split(r"[:#]", part, maxsplit=1)[0] if isinstance(part, str) else ""
    return PART_KINDS.get(kind, "Pick a document or interview")


def _hand(s) -> str:
    return f"0{DASH}{m}" if (m := _decimal(s.get("max"))) else ""


def _round(s) -> str:
    decimals = whole(s.get("decimals"), 0)
    even = s.get("mode") == "even"
    if not decimals and not even:
        return "half up"
    places = "whole number" if not decimals else counted(decimals, "decimal")
    return f"{places}, half to even" if even else f"{places}, half up"


def _text(line):
    return lambda s: line


_SUMMARIES = {
    "count": _range,
    "capped": lambda s: f"0{DASH}{m}" if (m := whole(s.get("max"))) is not None else "",
    "list": lambda s: f"{len(f)} fields" if isinstance(f := s.get("fields"), list) else "",
    "time": lambda s: f"≤ {t} s" if (t := whole(s.get("limit"))) is not None else "",
    "number": lambda s: _decimal(s.get("value")),
    "add": _text("adds"),
    "subtract": _text(f"a {MINUS} b"),
    "multiply": _text(f"{TIMES} all"),
    "divide": _text(f"a {DIVIDE} b"),
    "power": _text("base ^ exponent"),
    "min": _text("lowest"),
    "max": _text("highest"),
    "round": _round,
    "mean": _text("average"),
    "assessed": _assessed,
    "competition": _competition,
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
    "avg": _text("plain average"),
    "trim": _trim,
    "median": _text("median"),
    "normalize": _normalize,
    "places": _places,
    "weighted": _weighted,
    "hand": _hand,
    "allstages": lambda s: _pick(
        s, "combine", {"average": "average of stages", "sum": "sum of stages"}
    ),
}


def summary_of(node: dict) -> str:
    """The node's most important setting as a short line; empty when it has none."""
    make = _SUMMARIES.get(node["type"])
    return make(node["settings"]) if make else ""


def summaries_json(graph: dict) -> dict:
    """``{node id: summary}`` for the nodes that have one."""
    return {
        n["id"]: line for n in graph["nodes"] if n["type"] in NODE_TYPES and (line := summary_of(n))
    }


def type_lines_json(graph: dict) -> dict:
    """``{node id: type line}`` for the nodes whose face says more than their type's name."""
    return {
        n["id"]: line
        for n in graph["nodes"]
        if n["type"] in NODE_TYPES and (line := type_line_of(n))
    }
