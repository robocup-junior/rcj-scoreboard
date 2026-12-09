"""Per-node evaluation, keyed by node type, in exact arithmetic (``Fraction`` numbers, ``bool`` yes/no).

Three kinds of function, registered with a decorator; ``evaluate.py`` reads the registries only:

* ``@register(type)``: ``fn(settings, ins, run_value) -> {output port id: value}``. Inputs, ``final`` and the
  nodes that work on a whole ``Column`` (``sum``, ``product``, ``count_yes``, ``running_*``).
* ``@elementwise(type)``: ``fn(settings, ins) -> value`` on scalars; ``ins`` maps each input port id to the list
  of scalars wired into it (in link order). The evaluator lifts it over columns: a scalar broadcasts against a
  column, so the function never sees a column.
* ``@strict(type)``: an extra ``fn(settings, ins)`` that raises ``RuleError`` for a run the dry run must refuse.

A **column** is one value per row of one List input. ``None`` only exists as an unrecorded time and the
evaluator turns it into 0 before any node but Final sees it.
"""

import math
from collections.abc import Callable
from dataclasses import dataclass
from fractions import Fraction

from rescue.rules.graph import catalogue
from rescue.rules.graph.units import INT_MAX, MAX_DIGITS, parse_decimal

NODE_FUNCS: dict[str, Callable] = {}
ELEMENTWISE: dict[str, Callable] = {}
STRICT: dict[str, Callable] = {}

MAX_EXPONENT = 1000
_LIMIT = 10**MAX_DIGITS
_LIMIT_BITS = _LIMIT.bit_length()  # a number of this many bits is certainly over the limit
_HALF = Fraction(1, 2)
_ZERO = Fraction(0)


class RuleError(Exception):
    """A node cannot score this; the message is a plain sentence without the node's name."""


class TooLarge(RuleError):
    """A number has more than ``MAX_DIGITS`` digits (in its numerator or denominator)."""


@dataclass
class Column:
    """One value per row of the List input ``list_id``."""

    list_id: object
    values: list


def check_size(value) -> None:
    """Raise ``TooLarge`` for a number (or a column of numbers) with more than ``MAX_DIGITS`` digits."""
    if isinstance(value, Column):
        for v in value.values:
            check_size(v)
    elif isinstance(value, int | Fraction) and (
        abs(value.numerator) >= _LIMIT or value.denominator >= _LIMIT
    ):
        raise TooLarge("is too large.")


def register(type_name: str):
    def wrap(fn):
        NODE_FUNCS[type_name] = fn
        return fn

    return wrap


def elementwise(type_name: str):
    def wrap(fn):
        ELEMENTWISE[type_name] = fn
        return fn

    return wrap


def strict(type_name: str):
    def wrap(fn):
        STRICT[type_name] = fn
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


def _first(ins, port, default=_ZERO):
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
    return {"ticked": Fraction(sum(1 for r in _rows(run_value) if r.get("done")))}


def _clamp(bound):
    """A stored bound held to what the columns hold, so a number written around the model cannot overflow."""
    return max(-INT_MAX, min(INT_MAX, bound))


@register("count")
def _count(settings, ins, run_value):
    v = to_int(run_value)
    if (low := settings.get("min", 0)) is not None:  # an empty Lowest is no lowest
        v = max(v, _clamp(low))
    if settings.get("max") is not None:
        v = min(v, _clamp(settings["max"]))
    return {"count": Fraction(v)}


@register("capped")
def _capped(settings, ins, run_value):
    return {"count": Fraction(min(max(to_int(run_value), 0), _clamp(settings.get("max") or 0)))}


def _field_bound(bound, row):
    """A List field's Lowest or Highest: a whole number, the value of another field of the row
    (``{"field": key}``), or ``None`` for open (anything else is open too)."""
    if isinstance(bound, dict):
        return _clamp(to_int(row.get(bound.get("field"))))
    return _clamp(bound) if isinstance(bound, int) and not isinstance(bound, bool) else None


def _field_value(f, row):
    raw = row.get(f["key"])
    if f["kind"] == "tick":
        return bool(raw)
    v = to_int(raw)
    if (low := _field_bound(f.get("min"), row)) is not None:
        v = max(v, low)
    if (high := _field_bound(f.get("max"), row)) is not None:
        v = min(v, high)
    return Fraction(max(v, 0) if f["kind"] == "capped" else v)  # a capped field never goes below 0


def list_columns(node: dict, run_value) -> dict:
    """One ``Column`` per output port of a List node (the ports follow its fields)."""
    rows = _rows(run_value)
    by_key = {f["key"]: f for f in catalogue.list_fields(node)}
    out = {}
    for port in catalogue.ports_of(node):
        field_key, _, option = port.id.partition(".")
        f = by_key.get(port.id) or by_key.get(field_key)
        if f is None:
            continue
        if f["kind"] == "choice":
            values = [r.get(field_key) == option for r in rows]
        else:
            values = [_field_value(f, r) for r in rows]
        out[port.id] = Column(node["id"], values)
    return out


@register("time")
def _time(settings, ins, run_value):
    if run_value is None or isinstance(run_value, bool):
        return {"time": None}
    t = max(to_int(run_value), 0)
    if settings.get("limit") is not None:
        t = min(t, _clamp(settings["limit"]))
    return {"time": Fraction(t)}


# Constants and arithmetic -----------------------------------------------------------------------


def decimal_or_zero(value) -> Fraction:
    try:
        return parse_decimal(value)
    except ValueError:
        return _ZERO


@register("number")
def _number(settings, ins, run_value):
    return {"value": decimal_or_zero(settings.get("value"))}


@elementwise("add")
def _add(settings, ins):
    return sum(ins.get("terms") or [], _ZERO)


@elementwise("subtract")
def _subtract(settings, ins):
    return _first(ins, "a") - _first(ins, "b")


@elementwise("multiply")
def _multiply(settings, ins):
    total = Fraction(1)
    for factor in ins.get("factors") or []:
        total *= factor
        check_size(total)  # a long product would otherwise grow by every factor's digits
    return total


@elementwise("divide")
def _divide(settings, ins):
    divisor = _first(ins, "b")
    return _first(ins, "a") / divisor if divisor else _ZERO


@strict("divide")
def _divide_strict(settings, ins):
    if not _first(ins, "b"):
        raise RuleError("divides by 0.")


@elementwise("power")
def _power(settings, ins):
    exponent = min(max(math.floor(_first(ins, "exponent")), 0), MAX_EXPONENT)
    base = _first(ins, "base")
    # The result is at least 2^((bits - 1) * exponent): refuse before computing a huge number.
    if (
        max(base.numerator.bit_length(), base.denominator.bit_length()) - 1
    ) * exponent >= _LIMIT_BITS:
        raise TooLarge("is too large.")
    return base**exponent


@elementwise("min")
def _min(settings, ins):
    return min(ins.get("values") or [_ZERO])


@elementwise("max")
def _max(settings, ins):
    return max(ins.get("values") or [_ZERO])


@elementwise("round")
def _round(settings, ins):
    return Fraction(round_half_up(_first(ins, "in")))


# Compare and choose -----------------------------------------------------------------------------

_OPS = {
    "gt": lambda a, b: a > b,
    "gte": lambda a, b: a >= b,
    "lt": lambda a, b: a < b,
    "lte": lambda a, b: a <= b,
    "eq": lambda a, b: a == b,
}


@elementwise("compare")
def _compare(settings, ins):
    return _OPS.get(settings.get("op"), _OPS["gt"])(_first(ins, "a"), _first(ins, "b"))


@elementwise("if")
def _if(settings, ins):
    return _first(ins, "then") if _first(ins, "condition", False) else _first(ins, "else")


@elementwise("and")
def _and(settings, ins):
    return all(ins.get("inputs") or [])  # and of nothing is yes


@elementwise("or")
def _or(settings, ins):
    return any(ins.get("inputs") or [])  # or of nothing is no


@elementwise("not")
def _not(settings, ins):
    return not _first(ins, "in", False)


@elementwise("lookup")
def _lookup(settings, ins):
    values = settings.get("values")
    values = values if isinstance(values, list) else []
    if not values:
        return _ZERO
    index = min(max(math.floor(_first(ins, "index")), 0), len(values) - 1)
    return decimal_or_zero(values[index])


# Over columns -----------------------------------------------------------------------------------


def _column(ins) -> Column:
    value = _first(ins, "in", None)
    if not isinstance(value, Column):
        raise RuleError("needs a column of rows, but got a single value.")
    return value


@register("sum")
def _sum(settings, ins, run_value):
    return {"out": sum(_column(ins).values, _ZERO)}


@register("product")
def _product(settings, ins, run_value):
    total = Fraction(1)
    for v in _column(ins).values:
        total *= v
        check_size(total)
    return {"out": total}


@register("count_yes")
def _count_yes(settings, ins, run_value):
    return {"out": Fraction(sum(1 for v in _column(ins).values if v))}


@register("running_count")
def _running_count(settings, ins, run_value):
    column, seen, out = _column(ins), 0, []
    for v in column.values:
        out.append(Fraction(seen))
        seen += bool(v)
    return {"out": Column(column.list_id, out)}


@register("running_sum")
def _running_sum(settings, ins, run_value):
    column, total, out = _column(ins), _ZERO, []
    for v in column.values:
        out.append(total)
        total += v
    return {"out": Column(column.list_id, out)}


# Final ------------------------------------------------------------------------------------------


def _scalar(values, port):
    if values and isinstance(values[0], Column):
        raise RuleError(f"gets a column of rows at “{port}”; add a Sum or Count first.")
    return values[0] if values else None


def _in_range(value: int, port: str, lowest: int) -> int:
    """``value`` when the run columns can hold it, else a ``RuleError`` (never a failed save)."""
    if not lowest <= value <= INT_MAX:
        raise RuleError(f"gives a {port} of {value}; it must be between {lowest} and {INT_MAX}.")
    return value


@register("final")
def _final(settings, ins, run_value):
    score = _in_range(round_half_up(_scalar(ins.get("score"), "score") or 0), "score", -INT_MAX)
    raw = _scalar(ins.get("raw"), "raw")
    time = _scalar(ins.get("time"), "time")
    return {
        "score": score,
        "raw": _in_range(round_half_up(raw), "raw", -INT_MAX) if raw is not None else score,
        "time": _in_range(round_half_up(time), "time", 0) if time is not None else None,
    }
