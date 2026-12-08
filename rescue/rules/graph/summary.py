"""The one-line setting summary shown on a node's face ("+10 each", "≥ 0", "half up").

Built on the server beside the rules; the canvas only displays it, in the check answer and the page data.
"""

from rescue.rules.graph.catalogue import NODE_TYPES
from rescue.rules.graph.units import from_milli

MINUS, DASH, TIMES = "\u2212", "\u2013", "\u00d7"  # typographic: minus, en dash, times


def _int(value):
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _signed(value) -> str:
    v = _int(value)
    return "" if v is None else f"+{v}" if v >= 0 else f"{MINUS}{-v}"


def _milli(value) -> str:
    v = _int(value)
    return "" if v is None else from_milli(v)


def _range(s) -> str:
    low, high = _int(s.get("min")), _int(s.get("max"))
    if low is not None and high is not None:
        return f"{low}{DASH}{high}"
    if low is not None:
        return f"≥ {low}"
    return f"≤ {high}" if high is not None else ""


def _factor_list(s) -> str:
    factor = _milli(s.get("factorMilli"))
    if not factor:
        return ""
    less, floor = _int(s.get("lessMilli")), _int(s.get("floorMilli"))
    extra = [f"{MINUS}{from_milli(less)}"] if less and less > 0 else []
    if floor and floor > 0:
        extra.append(f"≥{from_milli(floor)}")
    return f"{TIMES}{factor}" + (f" ({', '.join(extra)})" if extra else "")


def _table(s) -> str:
    table = s.get("table")
    rows = len(table) if isinstance(table, (dict, list)) else 0
    return f"{rows} row{'' if rows == 1 else 's'}"


def _named(names: dict, value) -> str | None:
    """``names[value]`` for a text value; a forged non-text setting is no name instead of a crash."""
    return names.get(value) if isinstance(value, str) else None


def _compare(s) -> str:
    op = _named({"gt": ">", "gte": "≥", "lt": "<"}, s.get("op"))
    limit = _int(s.get("limit"))
    return f"{op} {limit}" if op and limit is not None else ""


def _time(s) -> str:
    limit = _int(s.get("limit"))
    return "" if limit is None else f"≤ {limit} s"


def _condition(s) -> str:
    text = "any holds" if s.get("mode") == "any" else "all hold"
    otherwise = _int(s.get("otherwise"))
    return text if otherwise is None else f"{text}, else {otherwise}"


_SUMMARIES = {
    "ticks": lambda s: "weighted" if s.get("countAs") == "number" else "one each",
    "count": _range,
    "capped": lambda s: f"0{DASH}{m}" if (m := _int(s.get("max"))) is not None else "",
    "list": lambda s: f"{len(f)} fields" if isinstance(f := s.get("fields"), list) else "",
    "time": _time,
    "fixed": lambda s: _signed(s.get("points")),
    "pointsPer": lambda s: (
        f"{_signed(s.get('points'))} each" if _int(s.get("points")) is not None else ""
    ),
    "table": _table,
    "rowCount": lambda s: (
        _named({"first": "first visits", "sum": "sum of a field"}, s.get("mode")) or "ticked"
    ),
    "sum": lambda s: "counts" if s.get("carries") == "count" else "points",
    "bonus": lambda s: _signed(s.get("constant")),
    "deduction": lambda s: (
        f"{MINUS}{v} each" if (v := _int(s.get("pointsOff"))) is not None else ""
    ),
    "compare": _compare,
    "condition": _condition,
    "floor": lambda s: f"≥ {v}" if (v := _int(s.get("value"))) is not None else "",
    "ceiling": lambda s: f"≤ {v}" if (v := _int(s.get("value"))) is not None else "",
    "rounding": lambda s: "half up",
    "factorConst": lambda s: (
        f"{TIMES}{_milli(s.get('factorMilli'))}" if _milli(s.get("factorMilli")) else ""
    ),
    "factorCount": lambda s: (
        f"{TIMES}{_milli(s.get('factorMilli'))} each" if _milli(s.get("factorMilli")) else ""
    ),
    "factorList": _factor_list,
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
