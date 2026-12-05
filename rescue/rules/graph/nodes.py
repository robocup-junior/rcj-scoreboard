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


@register("tickMap")
def _tick_map(settings, ins, run_value):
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
    if settings.get("limit"):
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


@register("factorConst")
def _factor_const(settings, ins, run_value):
    return {"factor": Fraction(settings.get("factorMilli") or 1000, 1000)}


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
