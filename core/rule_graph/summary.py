"""The one-line setting summary shown on a node's face ("1.4", "a > b", "[5, 3, 1, 0, …]", "half up").

Built on the server beside the rules; the canvas only displays it, in the check answer and the page data.
Total: a garbled setting gives no line instead of an error.
"""

import re
from fractions import Fraction

from core.rule_graph.catalogue import NODE_TYPES
from core.rule_graph.units import decimal_text, parse_decimal, whole

MINUS, DASH, TIMES, DIVIDE = "\u2212", "\u2013", "\u00d7", "\u00f7"  # typographic
SHOWN_VALUES = 4
OPS = {"gt": ">", "gte": "≥", "lt": "<", "lte": "≤", "eq": "="}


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
    op = OPS.get(s.get("op")) if isinstance(s.get("op"), str) else None
    return f"a {op} b" if op else ""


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
    return f"{len(rows)} question{'s' if len(rows) != 1 else ''} \u00b7 max {decimal_text(top)}"


def _competition(s) -> str:
    part = s.get("part")
    if not isinstance(part, str) or not part:
        return ""
    return "place" if part == "gameplay" else "score"


PART_KINDS = {"document": "Document", "interview": "Interview"}


def type_line_of(node: dict) -> str:
    """The line under an ``assessed`` node's name: what it stands for. Empty for every other type."""
    if node.get("type") != "assessed":
        return ""
    settings = node.get("settings") if isinstance(node.get("settings"), dict) else {}
    part = settings.get("part")
    kind = re.split(r"[:#]", part, maxsplit=1)[0] if isinstance(part, str) else ""
    return PART_KINDS.get(kind, "Pick a document or interview")


def _hand(s) -> str:
    return f"0{DASH}{m}" if (m := _decimal(s.get("max"))) else ""


def _round(s) -> str:
    decimals = whole(s.get("decimals"), 0)
    even = s.get("mode") == "even"
    if not decimals and not even:
        return "half up"
    places = "whole number" if not decimals else f"{decimals} decimal{'s' if decimals != 1 else ''}"
    return f"{places}, half to even" if even else f"{places}, half up"


def _text(line):
    return lambda s: line


_SEAT_ROLES = {
    "any": "any seat",
    "chair": "chair",
    "league_rep": "league representative",
    "member": "member",
}
_SEAT_BRANCHES = {"election": "the election's branch", "junior": "Junior", "major": "Major"}
_VOTES = {"one": "one vote each", "team": "one vote for each team"}
_POSITIONS = {"trustee": "trustee", "executive": "executive", "committee": "committee member"}


def _league(s) -> str:
    league = s.get("league")
    if not isinstance(league, str) or league in ("", "any"):
        return ""
    return "the election's league" if league == "election" else league


def _seat(s) -> str:
    """Which seat a box means: "chair · the election's branch"."""
    parts = [_pick(s, "role", _SEAT_ROLES), _league(s) or _pick(s, "branch", _SEAT_BRANCHES)]
    return " \u00b7 ".join(p for p in parts if p)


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
    "seat_now": _seat,
    "seat_terms": _seat,
    "seat_years": _seat,
    "team_mentor": lambda s: _league(s) or "any league",
    "slot_position": lambda s: " \u00b7 ".join(
        p for p in (_pick(s, "position", _POSITIONS), "always no for now") if p
    ),
    "has_vote": lambda s: _pick(s, "votes", _VOTES),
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


def type_lines_json(graph: dict) -> dict:
    """``{node id: type line}`` for the nodes whose face says more than their type's name."""
    return {
        n["id"]: line
        for n in graph["nodes"]
        if n["type"] in NODE_TYPES and (line := type_line_of(n))
    }
