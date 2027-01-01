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

from core.rule_graph import catalogue
from core.rule_graph.units import INT_MAX, MAX_DECIMALS, MAX_DIGITS, parse_decimal, whole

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


def _field_bound(bound):
    """A List field's Lowest or Highest: a whole number, else ``None`` (open; a forged bound is open too)."""
    return _clamp(bound) if whole(bound) is not None else None


def _field_value(f, row):
    raw = row.get(f["key"])
    if f["kind"] == "tick":
        return bool(raw)
    v = to_int(raw)
    if (low := _field_bound(f.get("min"))) is not None:
        v = max(v, low)
    if (high := _field_bound(f.get("max"))) is not None:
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
    scale = 10 ** min(max(to_int(settings.get("decimals", 0)), 0), MAX_DECIMALS)
    shifted = _first(ins, "in") * scale
    whole_part = round(shifted) if settings.get("mode") == "even" else round_half_up(shifted)
    return Fraction(whole_part, scale)


@elementwise("mean")
def _mean_of(settings, ins):
    terms = ins.get("terms") or []
    return sum(terms, _ZERO) / len(terms) if terms else _ZERO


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


# Scoring graphs ---------------------------------------------------------------------------------
# Inputs take the domain's values (see ``evaluate_scores``); ``None`` and junk read as 0.


def _frac(value) -> Fraction:
    if isinstance(value, bool) or not isinstance(value, int | Fraction):
        return _ZERO
    return Fraction(value)


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _question_rows(value) -> list[dict]:
    questions = _dict(value).get("questions")
    return [q for q in (questions if isinstance(questions, list) else []) if isinstance(q, dict)]


@register("assessed")
def _assessed(settings, ins, run_value):
    """``scores``: every question of the rubric; ``q.<key>``: one question (none: no ratings);
    ``factor``: the on-time factor (1 when the run value has none)."""
    value = _dict(run_value)
    rows = _question_rows(run_value)
    out = {
        "scores": rows,
        "max": _frac(value.get("max")),
        "factor": _frac(value["factor"]) if "factor" in value else Fraction(1),
    }
    for q in catalogue.form_questions({"settings": settings}):
        key = q["key"]
        out[f"q.{key}"] = [
            next((r for r in rows if r.get("key") == key), {"key": key, "ratings": [], "top": None})
        ]
    return out


@register("competition")
def _competition(settings, ins, run_value):
    value = _dict(run_value)
    return {"score": _frac(value.get("score")), "max": _frac(value.get("max"))}


@register("hand")
def _hand(settings, ins, run_value):
    """What was typed (0 when nothing was) and whether anything was."""
    return {
        "value": _ZERO if run_value is None else _frac(run_value),
        "typed": run_value is not None,
    }


@register("part_score")
def _part_score(settings, ins, run_value):
    return {"score": _scalar_in(ins, "value")}


@register("allstages")
def _allstages(settings, ins, run_value):
    return {"score": _frac(run_value)}


def _ratings(question) -> list[Fraction]:
    ratings = question.get("ratings")
    return [_frac(r) for r in (ratings if isinstance(ratings, list) else [])]


def _per_question(ins, combine) -> dict:
    """One number per question: ``combine(sorted ratings)``, at most the question's top, 0 for no ratings."""
    out = []
    for q in _first(ins, "scores", []):
        ratings = sorted(_ratings(q))
        value = combine(ratings) if ratings else _ZERO
        if q.get("top") is not None:
            value = min(value, _frac(q["top"]))
        out.append(value)
    return {"value": Column("questions", out)}


def _mean(ratings) -> Fraction:
    return sum(ratings, _ZERO) / len(ratings)


@register("avg")
def _avg(settings, ins, run_value):
    return _per_question(ins, _mean)


@register("trim")
def _trim(settings, ins, run_value):
    drop, start = max(to_int(settings.get("drop", 1)), 1), max(to_int(settings.get("from", 5)), 1)

    def combine(ratings):
        if len(ratings) >= start and len(ratings) > 2 * drop:
            ratings = ratings[drop : len(ratings) - drop]
        return _mean(ratings)

    return _per_question(ins, combine)


@register("median")
def _median(settings, ins, run_value):
    def combine(ratings):
        mid = len(ratings) // 2
        return ratings[mid] if len(ratings) % 2 else (ratings[mid - 1] + ratings[mid]) / 2

    return _per_question(ins, combine)


def _scalar_in(ins, port) -> Fraction:
    return _scalar(ins.get(port) or [], port) or _ZERO


def best_of(all_ins: list[dict]) -> Fraction:
    """The highest ``value`` any team gives a Normalize node (0 for no teams)."""
    return max((_scalar_in(ins, "value") for ins in all_ins), default=_ZERO)


@register("normalize")
def _normalize(settings, ins, best):
    """``run_value`` is the best team's value, worked out over all teams by ``evaluate_scores``."""
    value, mode = _scalar_in(ins, "value"), settings.get("mode")
    if mode == "none":
        return {"normalized": value}
    if mode == "best":
        divisor = best
    else:
        wired = ins.get("maximum")
        divisor = _scalar_in(ins, "maximum") if wired else decimal_or_zero(settings.get("maximum"))
    return {
        "normalized": value / divisor * decimal_or_zero(settings.get("to")) if divisor else _ZERO
    }


def place_points(settings) -> tuple[list[Fraction], Fraction]:
    """The listed points of the first places and the base, from the settings of a Places node."""
    top = settings.get("top")
    items = [t.strip() for t in top.split(",")] if isinstance(top, str) else []
    return [decimal_or_zero(t) for t in items if t], decimal_or_zero(settings.get("base"))


@register("places")
def _places(settings, ins, run_value):
    place = math.floor(_scalar_in(ins, "place"))
    top, base = place_points(settings)
    if place < 1:
        return {"points": _ZERO}
    return {"points": top[place - 1] if place <= len(top) else max(_ZERO, base - place)}


@register("weighted")
def _weighted(settings, ins, run_value):
    percent = settings.get("mode") != "points"
    total = _ZERO
    for e in catalogue.weighted_entries({"settings": settings}):
        weight = decimal_or_zero(e.get("weight"))
        total += (weight / 100 if percent else weight) * _scalar_in(ins, f"in.{e['key']}")
    return {"total": total}


@register("result")
def _result(settings, ins, run_value):
    return {"score": _scalar_in(ins, "score")}


# Election rules ---------------------------------------------------------------------------------
# The run value of a fact is what the app that knows the people worked out; junk reads as no or 0.


def _fact_yes(port):
    return lambda settings, ins, run_value: {port: run_value is True}


for _type, _port in (
    ("seat_now", "holds"),
    ("region_part", "has"),
    ("team_mentor", "is"),
    ("institution_admin", "acts"),
):
    NODE_FUNCS[_type] = _fact_yes(_port)


@register("seat_terms")
def _seat_terms(settings, ins, run_value):
    return {"terms": Fraction(max(to_int(run_value), 0))}


@register("seat_years")
def _seat_years(settings, ins, run_value):
    """``years``: whole years since the last term ended (0 for none, and while one runs)."""
    value = _dict(run_value)
    return {
        "years": Fraction(max(to_int(value.get("years")), 0)),
        "ever": value.get("ever") is True,
    }


@register("slot_position")
def _slot_position(settings, ins, run_value):
    """Always no: the scoreboard cannot read the slot manager (``catalogue.SLOT_MANAGER_NOTE``)."""
    return {"holds": False}


def _answer(settings, ins, run_value):
    return {"answer": _first(ins, "answer", False) is True}


NODE_FUNCS["may_stand"] = NODE_FUNCS["has_vote"] = _answer
