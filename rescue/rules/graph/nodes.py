"""Per-node evaluation functions, keyed by node type. Ported from the spike's ``evalFn``s, exact ``Fraction``.

Every function is ``fn(settings, ins, run_value) -> {output port id: value}``: ``ins`` maps each input port
id to the list of values wired into it (in link order), ``run_value`` is what the run holds for this node id
(inputs only; ``None`` when unbound). Register a function with ``@register("type")``; ``evaluate.py`` only
reads ``NODE_FUNCS``, so more node modules can register as long as ``nodes.py`` imports them (bottom of file).
"""

import math
from collections.abc import Callable
from fractions import Fraction

NODE_FUNCS: dict[str, Callable] = {}

_HALF = Fraction(1, 2)


def register(type_name: str):
    def wrap(fn):
        NODE_FUNCS[type_name] = fn
        return fn

    return wrap


def round_half_up(x) -> int:
    """Half up toward +infinity: -5/2 -> -2, 5/2 -> 3."""
    return math.floor(x + _HALF)


def to_int(value) -> int:
    """A whole number from whatever the judge sent; junk is 0 and never raises."""
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, Fraction):
        return math.floor(value)
    if isinstance(value, float):
        return math.floor(value) if math.isfinite(value) else 0
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return 0
    return 0


def _first(ins, port, default=0):
    values = ins.get(port) or []
    return values[0] if values else default


def _rows(value) -> list:
    return [r for r in value if isinstance(r, dict)] if isinstance(value, list) else []


# Inputs -----------------------------------------------------------------------------------------


@register("tick")
def _tick(settings, ins, run_value):
    return {"value": bool(run_value)}


@register("ticks")
def _ticks(settings, ins, run_value):
    as_number = settings.get("countAs") == "number"
    total = sum((to_int(r.get("n")) if as_number else 1) for r in _rows(run_value) if r.get("done"))
    return {"ticked": total}


@register("count")
def _count(settings, ins, run_value):
    v = max(to_int(run_value), settings.get("min") or 0)
    if settings.get("max") is not None:
        v = min(v, settings["max"])
    return {"count": v}


@register("capped")
def _capped(settings, ins, run_value):
    return {"count": min(max(to_int(run_value), 0), settings.get("max") or 0)}


@register("list")
def _list(settings, ins, run_value):
    return {"rows": _rows(run_value)}


@register("time")
def _time(settings, ins, run_value):
    if run_value is None or isinstance(run_value, bool):
        return {"time": None}
    t = max(to_int(run_value), 0)
    if settings.get("limit") is not None:
        t = min(t, settings["limit"])
    return {"time": t}


# Calculation ------------------------------------------------------------------------------------


@register("fixed")
def _fixed(settings, ins, run_value):
    return {"points": settings.get("points") or 0}


@register("pointsPer")
def _points_per(settings, ins, run_value):
    return {"points": (settings.get("points") or 0) * _first(ins, "count")}


@register("sum")
def _sum(settings, ins, run_value):
    return {"out": sum(ins.get("terms") or [], 0)}


@register("bonus")
def _bonus(settings, ins, run_value):
    return {"points": sum(ins.get("terms") or [], settings.get("constant") or 0)}


@register("deduction")
def _deduction(settings, ins, run_value):
    return {"points": -(settings.get("pointsOff") or 0) * _first(ins, "count")}


@register("compare")
def _compare(settings, ins, run_value):
    v, limit, op = _first(ins, "value"), settings.get("limit"), settings.get("op")
    return {"result": v >= limit if op == "gte" else v < limit if op == "lt" else v > limit}


@register("condition")
def _condition(settings, ins, run_value):
    checks = [bool(v) for v in ins.get("if") or []]
    holds = any(checks) if settings.get("mode") == "any" else all(checks)
    neutral = 1 if settings.get("carries") == "factor" else 0
    if holds:
        return {"out": _first(ins, "value", neutral)}
    otherwise = settings.get("otherwise")
    return {"out": neutral if otherwise is None else otherwise}


@register("floor")
def _floor(settings, ins, run_value):
    v, limit = _first(ins, "in"), settings.get("value")
    return {"out": limit if v < limit else v}


@register("ceiling")
def _ceiling(settings, ins, run_value):
    v, limit = _first(ins, "in"), settings.get("value")
    return {"out": limit if v > limit else v}


@register("rounding")
def _rounding(settings, ins, run_value):
    return {"out": round_half_up(_first(ins, "in"))}


def _milli(settings) -> int:
    """The stored factor in thousandths: 1000 (x1) only when none is stored, so a stored 0 is x0."""
    milli = settings.get("factorMilli")
    return 1000 if milli is None else milli


@register("factorConst")
def _factor_const(settings, ins, run_value):
    return {"factor": Fraction(_milli(settings), 1000)}


@register("multiply")
def _multiply(settings, ins, run_value):
    total = _first(ins, "points")
    for factor in ins.get("factors") or []:
        total = total * factor
    return {"out": total}


@register("final")
def _final(settings, ins, run_value):
    score = round_half_up(_first(ins, "score"))
    raw = ins.get("raw")
    time = ins.get("time")
    return {
        "score": score,
        "raw": round_half_up(raw[0]) if raw else score,
        "time": time[0] if time else None,
    }


# Lists and factors ------------------------------------------------------------------------------

MAX_EXPONENT = 1000


def _int_keys(table) -> list[tuple[int, object]]:
    pairs = []
    for key, pts in (table or {}).items():
        try:
            pairs.append((int(key), pts))
        except TypeError, ValueError:
            continue
    return sorted(pairs)


def _pts(value):
    return value if isinstance(value, int | Fraction) else 0


def _indexed(table, index: int):
    return _pts(table[index]) if isinstance(table, list) and 0 <= index < len(table) else 0


@register("table")
def _table(settings, ins, run_value):
    lookup, where = settings.get("lookup"), settings.get("rowsWhere")
    table, points, units, used = settings.get("table"), 0, 0, 0
    keys = _int_keys(table) if lookup == "quantity" else []
    for row in _rows(_first(ins, "rows", [])):
        if where and not row.get(where):
            continue
        if lookup == "category":
            key = "|".join(str(row.get(f, "")) for f in settings.get("by") or [])
            points += _pts((table or {}).get(key, 0))
            units += 1
        elif lookup == "attempt":
            attempt = to_int(row.get(settings.get("field")))
            if attempt > 0 and isinstance(table, list) and table:
                points += _indexed(table, min(attempt, len(table)) - 1)
                units += 1
        elif lookup == "quantity":
            qty = to_int(row.get(settings.get("field")))
            if settings.get("capField"):
                qty = min(qty, max(to_int(row.get(settings["capField"])), 0))
            if settings.get("totalCap") is not None:
                qty = min(qty, max(settings["totalCap"] - used, 0))
            if qty > 0:
                used += qty
                units += qty
                points += next((_pts(p) for k, p in reversed(keys) if k <= qty), 0)
        elif lookup == "perTile":
            tiles = max(to_int(row.get(settings.get("tilesField"))), 0)
            n = len(table) if isinstance(table, list) else 0
            points += tiles * _indexed(
                table, max(min(to_int(row.get(settings.get("attemptsField"))), n - 1), 0)
            )
            units += 1
    return {"points": points, "units": units}


@register("rowCount")
def _row_count(settings, ins, run_value):
    rows, field, mode = _rows(_first(ins, "rows", [])), settings.get("field"), settings.get("mode")
    if mode == "sum":
        return {"count": sum(max(to_int(r.get(field)), 0) for r in rows)}
    if mode == "first":
        return {"count": sum(1 for r in rows if to_int(r.get(field)) == 1)}
    return {"count": sum(1 for r in rows if r.get(field))}


def _power(milli: int, count) -> Fraction:
    return Fraction(milli, 1000) ** min(max(to_int(count), 0), MAX_EXPONENT)


@register("factorCount")
def _factor_count(settings, ins, run_value):
    return {"factor": _power(_milli(settings), _first(ins, "count"))}


@register("factorList")
def _factor_list(settings, ins, run_value):
    milli = max(
        (settings.get("factorMilli") or 0)
        - (settings.get("lessMilli") or 0) * to_int(_first(ins, "less")),
        settings.get("floorMilli") or 0,
    )
    needed, right_zone = to_int(_first(ins, "needed")), settings.get("rightZone") or {}
    counted = live = 0
    for e in _rows(_first(ins, "entries", [])):
        kind, zone = e.get(settings.get("kindField")), e.get(settings.get("zoneField"))
        right = right_zone.get(kind) if isinstance(kind, str) else None
        if right is None or zone != right:
            continue
        if settings.get("deadAfterLive") and kind == settings.get("deadKind") and live < needed:
            continue
        counted += 1
        live += kind == settings.get("liveKind")
    return {"factor": _power(milli, counted)}
