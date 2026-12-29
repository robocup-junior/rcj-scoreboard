"""The one-line setting summary shown on a node's face ("1.4", "a > b", "[5, 3, 1, 0, …]", "half up").

Built on the server beside the rules; the canvas only displays it, in the check answer and the page data.
Total: a garbled setting gives no line instead of an error.
"""

import re
from fractions import Fraction

from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, ngettext, pgettext_lazy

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
    return _("trimmed, drop %(drop)s from %(from)s judges") % {"drop": drop, "from": start}


def _pick(s, key, table) -> str:
    value = s.get(key)
    return str(table.get(value, "")) if isinstance(value, str) else ""


_MODES = {
    "none": gettext_lazy("no scaling"),
    "max": gettext_lazy("to the maximum"),
    "best": gettext_lazy("to the best team"),
}
_SCALED = {
    "max": gettext_lazy("to the maximum, scale %(to)s"),
    "best": gettext_lazy("to the best team, scale %(to)s"),
}


def _normalize(s) -> str:
    to = _decimal(s.get("to"))
    if to and (scaled := _pick(s, "mode", _SCALED)):
        return scaled % {"to": to}
    return _pick(s, "mode", _MODES)


def _places(s) -> str:
    top, base = s.get("top"), _decimal(s.get("base"))
    shown = (
        ", ".join(t.strip() for t in top.split(",") if t.strip()) if isinstance(top, str) else ""
    )
    if not shown or not base:
        return ""
    return _("%(points)s, then %(base)s \u2212 place") % {"points": shown, "base": base}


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
    return ngettext(
        "%(count)s question \u00b7 max %(top)s", "%(count)s questions \u00b7 max %(top)s", len(rows)
    ) % {"count": len(rows), "top": decimal_text(top)}


def _competition(s) -> str:
    part = s.get("part")
    if not isinstance(part, str) or not part:
        return ""
    return str(_PLACE if part == "gameplay" else _SCORE)


_PLACE, _SCORE = pgettext_lazy("rule graph", "place"), pgettext_lazy("rule graph", "score")
PART_KINDS = {"document": gettext_lazy("Document"), "interview": gettext_lazy("Interview")}


def type_line_of(node: dict) -> str:
    """The line under an ``assessed`` node's name: what it stands for. Empty for every other type."""
    if node.get("type") != "assessed":
        return ""
    settings = node.get("settings") if isinstance(node.get("settings"), dict) else {}
    part = settings.get("part")
    kind = re.split(r"[:#]", part, maxsplit=1)[0] if isinstance(part, str) else ""
    return str(PART_KINDS.get(kind) or _("Pick a document or interview"))


def _hand(s) -> str:
    return f"0{DASH}{m}" if (m := _decimal(s.get("max"))) else ""


def _round(s) -> str:
    decimals = whole(s.get("decimals"), 0)
    even = s.get("mode") == "even"
    if not decimals:
        return _("whole number, half to even") if even else _("half up")
    text = (
        ngettext("%(count)s decimal, half to even", "%(count)s decimals, half to even", decimals)
        if even
        else ngettext("%(count)s decimal, half up", "%(count)s decimals, half up", decimals)
    )
    return text % {"count": decimals}


def _fields(s) -> str:
    fields = s.get("fields")
    if not isinstance(fields, list):
        return ""
    return ngettext("%(count)s field", "%(count)s fields", len(fields)) % {"count": len(fields)}


def _text(line):
    return lambda s: str(line)


_SUMMARIES = {
    "count": _range,
    "capped": lambda s: f"0{DASH}{m}" if (m := whole(s.get("max"))) is not None else "",
    "list": _fields,
    "time": lambda s: f"≤ {t} s" if (t := whole(s.get("limit"))) is not None else "",
    "number": lambda s: _decimal(s.get("value")),
    "add": _text(gettext_lazy("adds")),
    "subtract": _text(f"a {MINUS} b"),
    "multiply": _text(gettext_lazy("\u00d7 all")),
    "divide": _text(f"a {DIVIDE} b"),
    "power": _text(gettext_lazy("base ^ exponent")),
    "min": _text(gettext_lazy("lowest")),
    "max": _text(gettext_lazy("highest")),
    "round": _round,
    "mean": _text(gettext_lazy("average")),
    "assessed": _assessed,
    "competition": _competition,
    "compare": _compare,
    "if": _text(gettext_lazy("if / then / else")),
    "and": _text(gettext_lazy("all yes")),
    "or": _text(gettext_lazy("any yes")),
    "not": _text(pgettext_lazy("rule graph", "not")),
    "sum": _text(gettext_lazy("sum of rows")),
    "product": _text(gettext_lazy("product of rows")),
    "count_yes": _text(gettext_lazy("yes count")),
    "running_count": _text(gettext_lazy("yes before")),
    "running_sum": _text(gettext_lazy("sum before")),
    "lookup": _lookup,
    "avg": _text(gettext_lazy("plain average")),
    "trim": _trim,
    "median": _text(gettext_lazy("median")),
    "normalize": _normalize,
    "places": _places,
    "weighted": _weighted,
    "hand": _hand,
    "allstages": lambda s: _pick(
        s,
        "combine",
        {"average": gettext_lazy("average of stages"), "sum": gettext_lazy("sum of stages")},
    ),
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
