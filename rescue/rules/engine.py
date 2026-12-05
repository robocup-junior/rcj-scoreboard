"""Scores a run from a rule-set definition and what the adapters observed. Pure: no ORM.

Assembly order (documented in the editor): elements, bonuses, raw score, multipliers, rounding,
deductions, clamp. Factors are integer thousandths in the definition; exact arithmetic uses
``Fraction`` so nothing depends on float rounding, except ``"arithmetic": "milli"`` on an ordered
multiplier, which reproduces Rescue Line's product-of-thousandths-as-float bit for bit.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from fractions import Fraction


@dataclass
class Instance:
    """One occurrence of an element on the field and what the judge recorded for it."""

    key: str
    achieved: object = 0  # bool for check, int for count / visits, str for choice
    attrs: dict = field(default_factory=dict)
    child_value: int = 0  # what the judge recorded for the element that is a child of this one


@dataclass
class Observations:
    """Everything the engine reads. ``instances`` is keyed by source: ``map_items:<kind>``,
    ``sections:<name>`` or ``run:<element key>``, each in the adapter's canonical order."""

    instances: dict[str, list[Instance]] = field(default_factory=dict)
    counters: dict[str, int | list[int]] = field(default_factory=dict)
    section_index: dict[str, int] = field(default_factory=dict)
    inputs: dict = field(default_factory=dict)
    ordered: dict[str, list[dict]] = field(default_factory=dict)
    map_attrs: dict = field(default_factory=dict)
    time_seconds: int | None = None


@dataclass
class Result:
    score: int
    raw_score: int
    time_seconds: int | None
    breakdown: list[dict]


def source_key(source: dict, element_key: str) -> str | None:
    if "map_items" in source:
        return f"map_items:{source['map_items']}"
    if "sections" in source:
        return f"sections:{source['sections']}"
    if "run" in source:
        return f"run:{element_key}"
    return None


def _holds(conds, obs, *, attrs=None, parent_ok=True, tally=None, total=0) -> bool:
    return all(_cond(c, obs, attrs or {}, parent_ok, tally or {}, total) for c in conds)


def _cond(cond, obs, attrs, parent_ok, tally, total) -> bool:
    ((name, arg),) = cond.items()
    if name == "parent_achieved":
        return parent_ok
    if name == "input":
        return bool(obs.inputs.get(arg))
    if name == "total_positive":
        return total > 0
    if name == "any":
        return any(_cond(c, obs, attrs, parent_ok, tally, total) for c in arg)
    if name == "choice_is":
        return attrs.get(arg["attribute"]) == attrs.get(arg["equals_attribute"])
    # counter_at_least: only when the entry matches ``only_when`` (if given)
    if any(attrs.get(k) != v for k, v in (arg.get("only_when") or {}).items()):
        return True
    have = tally[arg["of"]] if arg["of"] in tally else _counter_total(obs, arg["of"])
    need = arg["value"] if "value" in arg else obs.map_attrs[arg["map_attribute"]]
    return have >= need


def _per_section(counter, section: int) -> int:
    """A counter's value in one section; a counter the adapter did not fill counts as 0."""
    if isinstance(counter, list):
        return counter[section] if 0 <= section < len(counter) else 0
    return counter


def _counter_total(obs, key) -> int:
    value = obs.counters.get(key, 0)
    return sum(value) if isinstance(value, list) else value


def _lookup(table: dict, quantity: int):
    """The value of the largest key at or below ``quantity`` (keys are whole numbers as text)."""
    keys = [int(k) for k in table if int(k) <= quantity]
    return table[str(max(keys))] if keys else 0


def _points(el, inst, value, qty, obs):
    pts = el["points"]
    if isinstance(pts, int):
        return pts * (inst.attrs.get("count", 1) if el.get("times_map_count") else 1)
    if "by_quantity" in pts:
        return _lookup(pts["by_quantity"], qty)
    if "by_attempt" in pts:
        table = pts["by_attempt"]
        return table[min(int(value), len(table)) - 1]
    if "per_tile_by_attempt" in pts:
        table = pts["per_tile_by_attempt"]
        lop = _per_section(obs.counters.get(pts["attempt_counter"], 0), inst.attrs["section"])
        return max(inst.attrs["tiles"], 0) * table[max(min(lop, len(table) - 1), 0)]
    if "by_attribute" in pts:
        return pts["table"].get("|".join(str(inst.attrs.get(a)) for a in pts["by_attribute"]), 0)
    return obs.inputs.get(pts["from_input"], 0)


def _instances(el, obs, parents):
    """``(instance, parent achieved)`` pairs of an element, in canonical order."""
    source = el["source"]
    if "children_of" in source:
        return [
            (Instance(p.key, p.child_value, p.attrs), ok)
            for p, ok in parents[source["children_of"]]
        ]
    found = obs.instances.get(source_key(source, el["key"]))
    if found is None and isinstance(el["points"], dict) and "from_input" in el["points"]:
        found = [Instance("run", True)]
    return [(i, True) for i in found or []]


def _run_element(el, obs, parents):
    """(points, units counted, units on first visit, achieved flags) of one element."""
    total, units, first, used = 0, 0, 0, 0
    flags = []
    judge = el.get("judge", "check")
    cap_total = el.get("max_total")
    for inst, parent_ok in _instances(el, obs, parents):
        value = inst.achieved
        ok = bool(value) and _holds(
            el.get("requires", []), obs, attrs=inst.attrs, parent_ok=parent_ok
        )
        qty = int(value) if ok and judge == "count" else 1
        if ok and judge == "count":
            cap = el.get("max_per_instance")
            if isinstance(cap, dict):
                cap = inst.attrs.get(cap["by_attribute"])
            qty = min(qty, cap) if cap is not None else qty
        if ok and cap_total is not None:
            qty = min(qty, max(cap_total - used, 0))
        ok = ok and qty > 0
        flags.append((inst, ok))
        if not ok:
            continue
        used += qty
        units += qty
        first += judge == "visits" and value == 1
        if judge == "choice":
            value_pts = next((c["points"] for c in el["choices"] if c["key"] == value), 0)
        else:
            value_pts = _points(el, inst, value, qty, obs)
        mult = el.get("multiply_by_attribute")
        if mult:
            value_pts = Fraction(value_pts) * Fraction(
                mult["table"].get(str(inst.attrs.get(mult["attribute"])), 1000), 1000
            )
        total += value_pts
    return total, units, first, flags


def _term(term, obs, counts, points):
    times = term.get("times", 1)
    if "count" in term:
        key = (term["count"], term.get("where"))
        return counts.get(key, 0) * times
    if "element_points" in term:
        return points.get(term["element_points"], 0) * times
    return _counter_total(obs, term["counter"]) * times


def _ordered_factor(mult, obs):
    """The product over the judge's ordered list of the entries that count."""
    po = mult["per_occurrence"]
    entries = obs.ordered.get(mult["source"]["ordered_choices"], [])
    minus = po.get("minus_per_counter")
    lop = 0
    if minus:
        lop = _per_section(
            obs.counters.get(minus["counter"], 0), obs.section_index.get(minus["section"], 0)
        )
    milli = max(
        po["factor_milli"] - (minus["milli"] * lop if minus else 0), po.get("floor_milli", 0)
    )
    legacy = mult.get("arithmetic") == "milli"
    factor = 1.0 if legacy else Fraction(1)
    error, tally = 1, {}
    for entry in entries:
        if not _holds(po.get("requires", []), obs, attrs=entry, tally=tally):
            continue
        factor *= milli if legacy else Fraction(milli, 1000)
        error *= 1000
        for name, where in (po.get("tally") or {}).items():
            tally[name] = tally.get(name, 0) + all(entry.get(k) == v for k, v in where.items())
    return factor / error if legacy else factor


def evaluate(defn: dict, obs: Observations) -> Result:
    breakdown, parents, counts, points = [], {}, {}, {}
    total = 0
    for inp in defn["inputs"]:
        if inp["kind"] == "number" and inp["key"] in obs.inputs:
            low, high = inp.get("min"), inp.get("max")
            value = obs.inputs[inp["key"]]
            value = value if low is None else max(value, low)
            obs.inputs[inp["key"]] = value if high is None else min(value, high)
    for el in defn["elements"]:
        pts, units, first, flags = _run_element(el, obs, parents)
        parents[el["key"]] = flags
        counts[(el["key"], None)] = units
        counts[(el["key"], "first_visit")] = first
        points[el["key"]] = pts
        if el.get("counts", True):
            total += pts
        if units:
            breakdown.append(_line(el, "points", _shown(pts)))
    for bonus in defn["bonuses"]:
        if not _holds(bonus.get("when", []), obs, total=total):
            continue
        value = bonus.get("constant", 0) + sum(
            _term(t, obs, counts, points) for t in bonus.get("terms", [])
        )
        if bonus.get("min") is not None:
            value = max(value, bonus["min"])
        if bonus.get("max") is not None:
            value = min(value, bonus["max"])
        if bonus.get("counts", True):
            total += value
        if value:
            breakdown.append(_line(bonus, "points", _shown(value)))
    final = defn["final"]
    raw = total if final["raw_score"] == "before_multipliers" else None
    for mult in defn["multipliers"]:
        if "ordered_choices" in mult["source"]:
            factor = _ordered_factor(mult, obs)
        elif _holds(mult.get("when", []), obs, total=total):
            factor = Fraction(mult["source"]["constant_milli"], 1000)
        else:
            continue
        if mult.get("counts", True):
            total = total * factor
        if factor != 1:
            breakdown.append(_line(mult, "factor", float(factor)))
    if final["rounding"] == "half_up":
        total = math.floor(total + (Fraction(1, 2) if isinstance(total, Fraction) else 0.5))
    for ded in defn["deductions"]:
        amount = _counter_total(obs, ded["counter"]) * ded["points"]
        if ded.get("counts", True):
            total += amount
        if amount:
            breakdown.append(_line(ded, "points", _shown(amount)))
    for bound, pick, label in (
        ("min", max, "Lowest possible score"),
        ("max", min, "Highest possible score"),
    ):
        if final.get(bound) is not None:
            limited = pick(total, final[bound])
            if limited != total:
                breakdown.append(
                    {"element": f"final_{bound}", "label": label, "points": _shown(limited - total)}
                )
            total = limited
    time_seconds = None
    if obs.time_seconds is not None:
        limit = defn.get("time_limit_seconds")
        time_seconds = max(obs.time_seconds, 0)
        time_seconds = min(time_seconds, limit) if limit else time_seconds
    score = _whole(total)
    return Result(score, score if raw is None else _whole(raw), time_seconds, breakdown)


def _line(item: dict, what: str, value) -> dict:
    """A breakdown line; ``counts: false`` marks an item the Final score does not include."""
    line = {"element": item["key"], "label": item.get("label", item["key"]), what: value}
    if not item.get("counts", True):
        line["counts"] = False
    return line


def _whole(total) -> int:
    """The score as a whole number: a fraction (from a scaled element, with rounding off) rounds
    half up rather than losing its decimals."""
    return total if isinstance(total, int) else math.floor(total + Fraction(1, 2))


def _shown(points):
    return int(points) if points == int(points) else float(points)
