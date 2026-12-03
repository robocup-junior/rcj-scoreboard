"""The rule-set definition (JSON, ``"schema": 1``) and its validator.

A definition is plain JSON: no floats anywhere. Factors and percentages are integer thousandths
(``factor_milli: 1400`` is x1.4); the editor shows them as decimals. ``validate`` returns one
sentence per problem; an empty list means the engine can run it. The shape is documented in
docs/superpowers/specs/2026-12-03-rescue-rule-sets-design.md.
"""

from __future__ import annotations

SCHEMA = 1
SOURCES = ("map_items", "sections", "children_of", "run")
JUDGES = ("check", "count", "visits", "choice")
CONDITIONS = ("parent_achieved", "input", "counter_at_least", "choice_is", "any", "total_positive")
TOP_KEYS = {
    "schema", "time_limit_seconds", "counters", "inputs", "elements", "bonuses", "multipliers",
    "deductions", "final",
}  # fmt: skip
ELEMENT_KEYS = {
    "key", "label", "group", "source", "judge", "choices", "points", "times_map_count", "count_unit",
    "max_per_instance", "max_total", "requires", "multiply_by_attribute",
}  # fmt: skip
POINT_KINDS = ("by_quantity", "by_attempt", "per_tile_by_attempt", "by_attribute", "from_input")


def empty_definition() -> dict:
    return {
        "schema": SCHEMA,
        "time_limit_seconds": None,
        "counters": [],
        "inputs": [],
        "elements": [],
        "bonuses": [],
        "multipliers": [],
        "deductions": [],
        "final": {"rounding": "half_up", "min": None, "max": None, "raw_score": "final"},
    }


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _floats(value, path="definition") -> list[str]:
    if isinstance(value, float):
        return [f"{path}: use whole numbers (thousandths for decimals), not {value}."]
    if isinstance(value, dict):
        return [e for k, v in value.items() for e in _floats(v, f"{path}.{k}")]
    if isinstance(value, list):
        return [e for i, v in enumerate(value) for e in _floats(v, f"{path}[{i}]")]
    return []


def _unique_keys(items, what, errors) -> set[str]:
    keys: set[str] = set()
    for item in items:
        key = item.get("key") if isinstance(item, dict) else None
        if not isinstance(key, str) or not key:
            errors.append(f"Every {what} needs a key.")
        elif key in keys:
            errors.append(f"Two {what}s share the key '{key}'.")
        else:
            keys.add(key)
    return keys


def _check_conditions(conds, where, names, errors):
    if not isinstance(conds, list):
        errors.append(f"{where}: conditions must be a list.")
        return
    for cond in conds:
        if not isinstance(cond, dict) or len(cond) != 1 or next(iter(cond)) not in CONDITIONS:
            errors.append(f"{where}: unknown condition {cond!r}.")
            continue
        ((name, arg),) = cond.items()
        if name == "input" and arg not in names["inputs"]:
            errors.append(f"{where}: unknown input '{arg}'.")
        elif name == "any":
            _check_conditions(arg, where, names, errors)
        elif name == "counter_at_least" and not isinstance(arg, dict):
            errors.append(f"{where}: 'counter_at_least' needs its settings.")


def _check_points(el, where, names, errors):
    points = el.get("points")
    if _is_int(points):
        return
    if not isinstance(points, dict) or len(points) < 1:
        errors.append(f"{where}: points must be a number or a table.")
        return
    kind = next((k for k in POINT_KINDS if k in points), None)
    if kind is None:
        errors.append(f"{where}: unknown way to give points.")
    elif kind == "by_quantity":
        table = points["by_quantity"]
        if not isinstance(table, dict) or sorted(table) != [
            str(i) for i in range(1, len(table) + 1)
        ]:
            errors.append(f"{where}: the by-quantity table must list 1, 2, 3... without gaps.")
    elif kind == "by_attempt":
        if not points["by_attempt"] or not all(_is_int(v) for v in points["by_attempt"]):
            errors.append(f"{where}: the by-attempt list needs whole numbers.")
    elif kind == "per_tile_by_attempt":
        if not points["per_tile_by_attempt"]:
            errors.append(f"{where}: the per-tile list is empty.")
        if points.get("attempt_counter") not in names["counters"]:
            errors.append(f"{where}: unknown counter '{points.get('attempt_counter')}'.")
    elif kind == "by_attribute":
        table = points.get("table")
        attrs = points["by_attribute"]
        if not isinstance(table, dict) or not table or not isinstance(attrs, list):
            errors.append(f"{where}: the category table is empty.")
        elif any(len(k.split("|")) != len(attrs) for k in table):
            errors.append(f"{where}: every category row must name {len(attrs)} categories.")
    elif kind == "from_input" and points["from_input"] not in names["inputs"]:
        errors.append(f"{where}: unknown input '{points['from_input']}'.")


def _check_element(el, names, errors):
    where = f"Element '{el.get('key')}'"
    for extra in set(el) - ELEMENT_KEYS:
        errors.append(f"{where}: unknown setting '{extra}'.")
    source = el.get("source")
    if not isinstance(source, dict) or len(source) != 1 or next(iter(source)) not in SOURCES:
        errors.append(f"{where}: unknown 'comes from'.")
    elif "children_of" in source and source["children_of"] not in names["elements"]:
        errors.append(f"{where}: unknown parent element '{source['children_of']}'.")
    elif "children_of" in source and source["children_of"] == el.get("key"):
        errors.append(f"{where}: an element cannot depend on itself.")
    if el.get("judge", "check") not in JUDGES:
        errors.append(f"{where}: unknown 'the judge records'.")
    if el.get("judge") == "choice" and not el.get("choices"):
        errors.append(f"{where}: a choice needs its options.")
    _check_points(el, where, names, errors)
    _check_conditions(el.get("requires", []), where, names, errors)


def _check_cycles(elements, errors):
    parent = {
        e["key"]: e["source"].get("children_of")
        for e in elements
        if isinstance(e.get("source"), dict)
    }
    for key in parent:
        seen, cur = set(), key
        while parent.get(cur):
            if cur in seen:
                errors.append(f"Element '{key}' depends on itself through its parents.")
                break
            seen.add(cur)
            cur = parent[cur]


def _check_terms(terms, where, names, errors):
    for term in terms:
        if "count" in term and term["count"] not in names["elements"]:
            errors.append(f"{where}: unknown element '{term['count']}'.")
        elif "element_points" in term and term["element_points"] not in names["elements"]:
            errors.append(f"{where}: unknown element '{term['element_points']}'.")
        elif "counter" in term and term["counter"] not in names["counters"]:
            errors.append(f"{where}: unknown counter '{term['counter']}'.")
        elif not ({"count", "element_points", "counter"} & set(term)):
            errors.append(f"{where}: a term counts an element or a counter.")
        elif not _is_int(term.get("times", 1)):
            errors.append(f"{where}: 'times' must be a whole number.")


def validate(definition) -> list[str]:
    """Every problem with ``definition``, one sentence each; empty if it is sound."""
    if not isinstance(definition, dict):
        return ["The rules must be an object."]
    errors = [f"Unknown part '{k}'." for k in sorted(set(definition) - TOP_KEYS)]
    if definition.get("schema") != SCHEMA:
        errors.append(f"Unsupported schema version {definition.get('schema')!r}.")
    errors += _floats(definition)
    limit = definition.get("time_limit_seconds")
    if limit is not None and not (_is_int(limit) and limit > 0):
        errors.append("The time limit must be a positive number of seconds.")
    parts = {
        k: definition.get(k, [])
        for k in ("counters", "inputs", "elements", "bonuses", "multipliers", "deductions")
    }
    if any(not isinstance(v, list) for v in parts.values()):
        return [
            *errors,
            "Counters, inputs, elements, bonuses, multipliers and deductions are lists.",
        ]
    names = {
        "counters": _unique_keys(parts["counters"], "counter", errors),
        "inputs": _unique_keys(parts["inputs"], "input", errors),
        "elements": _unique_keys(parts["elements"], "element", errors),
    }
    for counter in parts["counters"]:
        if counter.get("scope") not in ("section", "run"):
            errors.append(f"Counter '{counter.get('key')}': scope is 'section' or 'run'.")
    for inp in parts["inputs"]:
        if inp.get("kind") not in ("check", "number"):
            errors.append(f"Input '{inp.get('key')}': kind is 'check' or 'number'.")
    for el in parts["elements"]:
        if isinstance(el, dict) and isinstance(el.get("key"), str):
            _check_element(el, names, errors)
    if not errors:
        _check_cycles(parts["elements"], errors)
    _unique_keys(parts["bonuses"], "bonus", errors)
    for bonus in parts["bonuses"]:
        where = f"Bonus '{bonus.get('key')}'"
        _check_conditions(bonus.get("when", []), where, names, errors)
        _check_terms(bonus.get("terms", []), where, names, errors)
    _unique_keys(parts["multipliers"], "multiplier", errors)
    for mult in parts["multipliers"]:
        where = f"Multiplier '{mult.get('key')}'"
        source = mult.get("source")
        if not isinstance(source, dict) or not (
            {"ordered_choices", "constant_milli"} & set(source)
        ):
            errors.append(f"{where}: unknown source.")
        _check_conditions(mult.get("when", []), where, names, errors)
        _check_conditions(
            (mult.get("per_occurrence") or {}).get("requires", []), where, names, errors
        )
    for ded in parts["deductions"]:
        if ded.get("counter") not in names["counters"]:
            errors.append(f"Deduction '{ded.get('key')}': unknown counter '{ded.get('counter')}'.")
    final = definition.get("final") or {}
    if final.get("rounding") not in ("half_up", "none"):
        errors.append("Rounding is 'half_up' or 'none'.")
    if final.get("rounding") == "none" and parts["multipliers"]:
        errors.append("Multipliers need rounding.")
    if final.get("raw_score") not in ("final", "before_multipliers"):
        errors.append("raw_score is 'final' or 'before_multipliers'.")
    return errors
