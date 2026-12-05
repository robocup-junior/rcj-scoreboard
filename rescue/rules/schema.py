"""The rule-set definition (JSON, ``"schema": 1``) and its validator.

A definition is plain JSON: no floats anywhere. Factors and percentages are whole numbers in
thousandths (``factor_milli: 1400`` is x1.4); the editor shows them as decimals. ``validate``
returns one plain sentence per problem, naming items by their label; an empty list means the
engine can run it. ``validate_detailed`` also says which item each problem belongs to. The shape is
documented in docs/superpowers/specs/2026-12-03-rescue-rule-sets-design.md.
"""

from __future__ import annotations

from rescue.rules import dryrun
from rescue.rules.map_items import WHERE, source_type

SCHEMA = 1
SOURCES = ("map_items", "sections", "children_of", "run")
JUDGES = ("check", "count", "visits", "choice")
CONDITIONS = ("parent_achieved", "input", "counter_at_least", "choice_is", "any", "total_positive")
TOP_KEYS = {
    "schema", "time_limit_seconds", "map_items", "counters", "inputs", "elements", "bonuses",
    "multipliers", "deductions", "final",
}  # fmt: skip
ELEMENT_KEYS = {
    "key", "label", "group", "source", "judge", "choices", "points", "times_map_count", "count_unit",
    "max_per_instance", "max_total", "requires", "multiply_by_attribute", "counts",
}  # fmt: skip
DEDUCTION_KEYS = {"key", "label", "counter", "points", "counts"}
POINT_KINDS = ("by_quantity", "by_attempt", "per_tile_by_attempt", "by_attribute", "from_input")


def empty_definition() -> dict:
    return {
        "schema": SCHEMA,
        "time_limit_seconds": None,
        "map_items": [],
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


def _has_float(value) -> bool:
    if isinstance(value, float):
        return True
    if isinstance(value, dict):
        return any(_has_float(v) for v in value.values())
    if isinstance(value, list):
        return any(_has_float(v) for v in value)
    return False


class _Errors:
    """Collects ``(section, item key, field, sentence)``. ``field`` names the part of the item the
    sentence is about (``"source"``, ``"points"``, ``"choice"``, ...) so an editor can mark it."""

    def __init__(self):
        self.items: list[tuple[str | None, str | None, str | None, str]] = []

    def add(self, section, item, message, field=None):
        key = item.get("key") if isinstance(item, dict) else item
        self.items.append((section, key, field, message))


def _name(item) -> str:
    if isinstance(item, dict):
        return str(item.get("label") or item.get("key") or "An item")
    return str(item)


def _unique_keys(items, section, what, errors) -> set[str]:
    keys: set[str] = set()
    for item in items:
        key = item.get("key") if isinstance(item, dict) else None
        if not isinstance(key, str) or not key:
            errors.add(section, None, f"Every {what} needs a name.")
        elif key in keys:
            errors.add(section, key, f"Two {what}s are called '{_name(item)}'.")
        else:
            keys.add(key)
    return keys


def _check_conditions(conds, section, item, names, errors):
    if not isinstance(conds, list):
        errors.add(section, item, f"{_name(item)}: the conditions are not a list.")
        return
    for cond in conds:
        if not isinstance(cond, dict) or len(cond) != 1 or next(iter(cond)) not in CONDITIONS:
            errors.add(section, item, f"{_name(item)} has a condition these rules do not know.")
            continue
        ((name, arg),) = cond.items()
        if name == "input" and arg not in names["inputs"]:
            errors.add(
                section, item, f"{_name(item)} needs an input that no longer exists.", "cond"
            )
        elif name == "any":
            _check_conditions(arg, section, item, names, errors)
        elif name == "counter_at_least" and not isinstance(arg, dict):
            errors.add(
                section, item, f"{_name(item)} has a condition these rules do not know.", "cond"
            )
        elif (
            name == "counter_at_least"
            and "map_attribute" in arg
            and arg["map_attribute"] not in names["map_counts"]
        ):
            errors.add(
                section,
                item,
                f"{_name(item)} reads a count of the map that these rules do not declare.",
                "cond",
            )


def _check_points(el, names, errors):
    points = el.get("points")
    if _is_int(points):
        return
    who = _name(el)
    if not isinstance(points, dict) or not points:
        errors.add("elements", el, f"{who}: give the points as a number or a table.", "points_kind")
        return
    kind = next((k for k in POINT_KINDS if k in points), None)
    if kind is None:
        errors.add("elements", el, f"{who}: this way of giving points is not known.", "points_kind")
    elif kind == "by_quantity":
        table = points["by_quantity"]
        if not isinstance(table, dict) or set(table) != {str(i) for i in range(1, len(table) + 1)}:
            errors.add(
                "elements", el, f"{who}: 'How many' must run 1, 2, 3 and so on without gaps.", "qty"
            )
    elif kind == "by_attempt":
        if not points["by_attempt"] or not all(_is_int(v) for v in points["by_attempt"]):
            errors.add(
                "elements", el, f"{who}: give points for each attempt, as whole numbers.", "att"
            )
    elif kind == "per_tile_by_attempt":
        if not points["per_tile_by_attempt"]:
            errors.add(
                "elements", el, f"{who}: give points per tile for at least one attempt.", "tile"
            )
        if points.get("attempt_counter") not in names["counters"]:
            errors.add(
                "elements",
                el,
                f"{who}: choose the counter the attempts are counted by.",
                "points_counter",
            )
    elif kind == "by_attribute":
        table, attrs = points.get("table"), points["by_attribute"]
        if not isinstance(table, dict) or not table or not isinstance(attrs, list) or not attrs:
            errors.add("elements", el, f"{who}: the category table has no rows.", "cat")
        elif any(len(k.split("|")) != len(attrs) for k in table):
            errors.add(
                "elements",
                el,
                f"{who}: every row of the category table needs all its categories.",
                "cat",
            )
    elif kind == "from_input" and points["from_input"] not in names["inputs"]:
        errors.add("elements", el, f"{who}: choose the number the judge types.", "points_input")


def _check_element(el, names, errors):
    who = _name(el)
    for extra in set(el) - ELEMENT_KEYS:
        errors.add("elements", el, f"{who}: '{extra}' is not a setting of an element.")
    source = el.get("source")
    if not isinstance(source, dict) or len(source) != 1 or next(iter(source)) not in SOURCES:
        errors.add("elements", el, f"{who}: choose where it comes from.", "source")
    elif "children_of" in source and source["children_of"] not in names["elements"]:
        errors.add("elements", el, f"{who}: the item it belongs to no longer exists.", "source")
    elif "children_of" in source and source["children_of"] == el.get("key"):
        errors.add("elements", el, f"{who} cannot belong to itself.", "source")
    elif "map_items" in source and source["map_items"] not in names["map_items"]:
        errors.add("elements", el, f"{who}: the map item it comes from no longer exists.", "source")
    elif "map_items" in source and source["map_items"] in names["map_counts"]:
        errors.add(
            "elements",
            el,
            f"{who}: a count of the whole map is read by conditions, not scored.",
            "source",
        )
    elif "sections" in source and "checkpoint" not in names["map_items"]:
        errors.add("elements", el, f"{who}: the stretches need a Checkpoint map item.", "source")
    if el.get("judge", "check") not in JUDGES:
        errors.add("elements", el, f"{who}: choose what the judge records.", "judge")
    if el.get("judge") == "choice" and not el.get("choices"):
        errors.add("elements", el, f"{who}: add the choices the judge picks from.", "choice")
    _check_points(el, names, errors)
    _check_fit(el, errors)
    _check_attributes(el, names, errors)
    _check_conditions(el.get("requires", []), "elements", el, names, errors)


def _check_fit(el, errors):
    """What the engine reads off an item must be there: a per-tile list needs the stretches of a
    path (their length and number), and a judge's choice is one per run."""
    source = el.get("source")
    if not isinstance(source, dict):
        return
    points = el.get("points")
    if isinstance(points, dict) and "per_tile_by_attempt" in points and "sections" not in source:
        errors.add(
            "elements",
            el,
            f"{_name(el)}: points per tile need the stretches between checkpoints as their source.",
            "points_kind",
        )
    if el.get("judge") == "choice" and "run" not in source:
        errors.add("elements", el, f"{_name(el)}: a choice is made once per run.", "source")


def _check_attributes(el, names, errors):
    """The categories and limits an element reads must be attributes of the map item it scores."""
    item_type = source_type(names["definition"], el.get("source"))
    if item_type is None:
        return
    have = {a["key"] for a in item_type.get("attributes", [])}
    points = el.get("points")
    used = []
    if isinstance(points, dict) and "by_attribute" in points:
        used += [(a, "cat") for a in points["by_attribute"]]
    mult = el.get("multiply_by_attribute")
    if isinstance(mult, dict):
        used.append((mult.get("attribute"), "mul"))
    per = el.get("max_per_instance")
    if isinstance(per, dict):
        used.append((per.get("by_attribute"), "max_attr"))
    for attr, field in used:
        if attr not in have:
            errors.add(
                "elements",
                el,
                f"{_name(el)}: {item_type['label']} has no attribute '{attr}'.",
                field,
            )


def _check_map_items(items, errors) -> set[str]:
    keys = _unique_keys(items, "map_items", "map item", errors)
    for item in items:
        if not isinstance(item, dict):
            continue
        who = _name(item)
        if item.get("where") not in WHERE:
            errors.add("map_items", item, f"{who}: choose where it sits.", "where")
        if not isinstance(item.get("repeats"), bool):
            errors.add("map_items", item, f"{who}: say whether a tile can hold several.", "repeats")
        attrs = item.get("attributes")
        if not isinstance(attrs, list):
            errors.add("map_items", item, f"{who}: the attributes are not a list.", "attribute")
            continue
        seen = set()
        for attr in attrs:
            label = attr.get("label") or attr.get("key") or "An attribute"
            key = attr.get("key")
            if not isinstance(key, str) or not key or key in seen:
                errors.add(
                    "map_items", item, f"{who}: every attribute needs its own name.", "attribute"
                )
            seen.add(key)
            if attr.get("set_by") not in ("map", "judge"):
                errors.add("map_items", item, f"{who}: say who sets '{label}'.", "attribute")
            values = attr.get("values")
            if bool(values) == bool(attr.get("number")):
                errors.add(
                    "map_items",
                    item,
                    f"{who}: '{label}' is either a choice or a number.",
                    "attribute",
                )
            elif values and (
                not all(isinstance(v, dict) and v.get("key") and v.get("label") for v in values)
                or len({v["key"] for v in values}) != len(values)
            ):
                errors.add(
                    "map_items", item, f"{who}: '{label}' has a value without a name.", "attribute"
                )
    return keys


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
                errors.add(
                    "elements", key, f"{key} belongs to an item that belongs back to it.", "source"
                )
                break
            seen.add(cur)
            cur = parent[cur]


def _check_order(elements, errors):
    """The engine scores elements in list order and a child reads its parent's result, so a
    parent must come first."""
    seen = set()
    labels = {e["key"]: _name(e) for e in elements}
    for el in elements:
        parent = el["source"].get("children_of") if isinstance(el.get("source"), dict) else None
        if parent and parent not in seen:
            errors.add(
                "elements",
                el,
                f"{_name(el)} must come after {labels[parent]}: move {_name(el)} below "
                f"{labels[parent]}.",
                "source",
            )
        seen.add(el["key"])


def _check_counts(parts, errors):
    """Each element, bonus, multiplier and deduction may say ``counts: false``: it is recorded but
    the Final score leaves it out. A bonus that adds up the points of an element needs that
    element's points to count."""
    for section in ("elements", "bonuses", "multipliers", "deductions"):
        for item in parts[section]:
            if isinstance(item, dict) and not isinstance(item.get("counts", True), bool):
                errors.add(
                    section,
                    item,
                    f"{_name(item)}: say whether it counts towards the Final score.",
                    "counts",
                )
    uncounted = {
        e["key"]: _name(e)
        for e in parts["elements"]
        if isinstance(e, dict) and e.get("counts", True) is False
    }
    for bonus in parts["bonuses"]:
        if not isinstance(bonus, dict) or bonus.get("counts", True) is False:
            continue
        for term in bonus.get("terms", []):
            key = term.get("element_points") if isinstance(term, dict) else None
            if key in uncounted:
                errors.add(
                    "final",
                    None,
                    f"{_name(bonus)} adds up the points of {uncounted[key]}, so "
                    f"{uncounted[key]} has to count towards the Final score "
                    f"(or {_name(bonus)} must not count either).",
                    f"counts_elements_{key}",
                )


def _check_terms(terms, bonus, names, errors):
    who = _name(bonus)
    for term in terms:
        if "count" in term and term["count"] not in names["elements"]:
            errors.add("bonuses", bonus, f"{who} counts an element that no longer exists.", "term")
        elif "element_points" in term and term["element_points"] not in names["elements"]:
            errors.add(
                "bonuses",
                bonus,
                f"{who} uses the points of an element that no longer exists.",
                "term",
            )
        elif "counter" in term and term["counter"] not in names["counters"]:
            errors.add("bonuses", bonus, f"{who} uses a counter that no longer exists.", "term")
        elif not ({"count", "element_points", "counter"} & set(term)):
            errors.add("bonuses", bonus, f"{who}: every part adds a count or points.", "term")
        elif not _is_int(term.get("times", 1)):
            errors.add("bonuses", bonus, f"{who}: 'times' must be a whole number.", "term")


def validate_detailed(
    definition, run_it=True
) -> list[tuple[str | None, str | None, str | None, str]]:
    """Every problem as ``(section, item key, field, sentence)``; empty if the rules are sound."""
    errors = _Errors()
    if not isinstance(definition, dict):
        return [(None, None, None, "The rules are not readable.")]
    for key in sorted(set(definition) - TOP_KEYS):
        errors.add(None, None, f"'{key}' is not part of the rules.")
    if definition.get("schema") != SCHEMA:
        errors.add(None, None, "These rules are in a format this version cannot read.")
    if _has_float(definition):
        errors.add(None, None, "Every number in the rules must be whole.")
    limit = definition.get("time_limit_seconds")
    if limit is not None and not (_is_int(limit) and limit > 0):
        errors.add(
            "final", None, "The time limit must be a positive number of seconds.", "time_limit"
        )
    names_of = (
        "map_items",
        "counters",
        "inputs",
        "elements",
        "bonuses",
        "multipliers",
        "deductions",
    )
    parts = {k: definition.get(k, []) for k in names_of}
    if any(not isinstance(v, list) for v in parts.values()):
        return [*errors.items, (None, None, None, "The rules are not readable.")]
    names = {
        "definition": definition,
        "map_items": _check_map_items(parts["map_items"], errors),
        "map_counts": {
            t["key"]
            for t in parts["map_items"]
            if isinstance(t, dict) and t.get("where") == "map" and isinstance(t.get("key"), str)
        },
        "counters": _unique_keys(parts["counters"], "counters", "counter", errors),
        "inputs": _unique_keys(parts["inputs"], "inputs", "input", errors),
        "elements": _unique_keys(parts["elements"], "elements", "element", errors),
    }
    for counter in parts["counters"]:
        if counter.get("scope") not in ("section", "run"):
            errors.add(
                "counters",
                counter,
                f"{_name(counter)}: count it for the whole run or per section.",
                "scope",
            )
    for item in parts["inputs"]:
        if item.get("kind") not in ("check", "number"):
            errors.add("inputs", item, f"{_name(item)}: choose a tick or a number.", "kind")
    for el in parts["elements"]:
        if isinstance(el, dict) and isinstance(el.get("key"), str):
            _check_element(el, names, errors)
    if not errors.items:
        _check_cycles(parts["elements"], errors)
    if not errors.items:
        _check_order(parts["elements"], errors)
    _unique_keys(parts["bonuses"], "bonuses", "bonus", errors)
    for bonus in parts["bonuses"]:
        _check_conditions(bonus.get("when", []), "bonuses", bonus, names, errors)
        _check_terms(bonus.get("terms", []), bonus, names, errors)
    _unique_keys(parts["multipliers"], "multipliers", "multiplier", errors)
    for mult in parts["multipliers"]:
        source = mult.get("source")
        if not isinstance(source, dict) or not (
            {"ordered_choices", "constant_milli"} & set(source)
        ):
            errors.add(
                "multipliers",
                mult,
                f"{_name(mult)}: this multiplier has no known source.",
                "factor",
            )
        _check_conditions(mult.get("when", []), "multipliers", mult, names, errors)
        po = mult.get("per_occurrence") or {}
        _check_conditions(po.get("requires", []), "multipliers", mult, names, errors)
    _unique_keys(parts["deductions"], "deductions", "deduction", errors)
    for ded in parts["deductions"]:
        if set(ded) - DEDUCTION_KEYS:
            errors.add("deductions", ded, f"{_name(ded)} has a setting these rules do not know.")
        if ded.get("counter") not in names["counters"]:
            errors.add(
                "deductions", ded, f"{_name(ded)}: choose the counter it is taken for.", "counter"
            )
    _check_counts(parts, errors)
    final = definition.get("final") or {}
    if final.get("rounding") not in ("half_up", "none"):
        errors.add("final", None, "Choose how the score is rounded.", "rounding")
    if final.get("rounding") == "none" and parts["multipliers"]:
        errors.add("final", None, "Multipliers need the score to be rounded.", "rounding")
    if final.get("raw_score") not in ("final", "before_multipliers"):
        errors.add("final", None, "Choose what the raw score is.", "raw_score")
    if not errors.items and run_it:
        for section, key, message in dryrun.problems(definition):
            errors.items.append((None if section == "rules" else section, key, None, message))
    return errors.items


def validate(definition, run_it=True) -> list[str]:
    """Every problem with ``definition``, one plain sentence each; empty if it is sound. Unless
    ``run_it`` is False, a sound-looking set is also scored on a synthetic run (``dryrun``)."""
    return [message for *_where, message in validate_detailed(definition, run_it)]
