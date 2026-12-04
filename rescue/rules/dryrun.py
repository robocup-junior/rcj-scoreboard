"""A dry run of a rule set: the engine scores a synthetic run that touches every element, counter,
choice and category the rules declare, so a rule set the engine cannot run is refused when it is
saved instead of failing on the first judge save. ``validate`` runs it last, once the static checks
found nothing; it names the item the engine failed on."""

from __future__ import annotations

from copy import deepcopy
from itertools import product

from rescue.rules.engine import Instance, Observations, evaluate

_COMBOS = 12  # attribute combinations tried per map item type


def _combos(item_type) -> list[dict]:
    """Every combination of the choice values of a type's attributes (a number: 0 and 2)."""
    options = []
    for attr in item_type.get("attributes", []):
        values = [v["key"] for v in attr["values"]] if attr.get("values") else [0, 2]
        options.append([(attr["key"], v) for v in values])
    found = [dict(c) for c in product(*options)] if options else [{}]
    return found[:_COMBOS]


def sample(definition: dict, *, filled: bool = True) -> Observations:
    """A run that scores everything (``filled``), or one that recorded nothing at all."""
    obs = Observations()
    if not filled:
        return obs
    for item_type in definition["map_items"]:
        if item_type["where"] == "map":
            obs.map_attrs[item_type["key"]] = 2
            continue
        found = []
        for n, attrs in enumerate(_combos(item_type)):
            for value in (True, 1, 2, 3, False):
                found.append(Instance(f"{item_type['key']}:{n}:{value}", value, dict(attrs), 2))
        obs.instances[f"map_items:{item_type['key']}"] = found
    obs.instances["sections:checkpoints"] = [
        Instance(f"checkpoint:{n}", True, {"tiles": 3, "section": n}) for n in range(3)
    ]
    obs.instances["sections:last"] = [Instance("last", True, {"tiles": 3, "section": 3})]
    for el in definition["elements"]:
        if "run" in el["source"]:
            values = [c["key"] for c in el.get("choices", [])] or [True, 1, 2]
            obs.instances[f"run:{el['key']}"] = [Instance("run", v) for v in values]
    for counter in definition["counters"]:
        obs.counters[counter["key"]] = [0, 1, 2, 3] if counter["scope"] == "section" else 3
    for item in definition["inputs"]:
        obs.inputs[item["key"]] = True if item["kind"] == "check" else 5
    for mult in definition["multipliers"]:
        if "ordered_choices" in mult["source"]:
            obs.ordered[mult["source"]["ordered_choices"]] = [{}, {"zone": "green"}]
            minus = (mult.get("per_occurrence") or {}).get("minus_per_counter")
            if minus:
                obs.section_index[minus["section"]] = 1
    return obs


def _fails(definition: dict) -> str | None:
    """The engine's complaint about ``definition`` on the synthetic runs, or None."""
    for filled in (True, False):
        try:
            evaluate(deepcopy(definition), sample(definition, filled=filled))
        except Exception as exc:
            return type(exc).__name__
    return None


def _with_chain(definition: dict, element: dict) -> list[dict]:
    """``element`` and the elements it belongs to, in list order."""
    keys, cur = {element["key"]}, element
    while "children_of" in cur["source"]:
        cur = next(
            (e for e in definition["elements"] if e["key"] == cur["source"]["children_of"]), None
        )
        if cur is None:
            break
        keys.add(cur["key"])
    return [e for e in definition["elements"] if e["key"] in keys]


def problems(definition: dict) -> list[tuple[str, str | None, str]]:
    """``(section, item key, sentence)`` for each item the engine fails on; one page-level sentence
    when it fails on the rules as a whole."""
    if _fails(definition) is None:
        return []
    bare = {**definition, "elements": [], "bonuses": [], "multipliers": [], "deductions": []}
    found = []
    for el in definition["elements"]:
        if _fails({**bare, "elements": _with_chain(definition, el)}):
            found.append(("elements", el["key"], el))
    for section in ("bonuses", "multipliers", "deductions"):
        for item in definition[section]:
            if _fails({**bare, "elements": definition["elements"], section: [item]}):
                found.append((section, item["key"], item))
    if not found:
        return [("rules", None, "These rules cannot score a run. Check what each item reads.")]
    return [
        (
            section,
            key,
            f"{item.get('label') or key}: the rules cannot score a run with this item. "
            "Check the counters, categories and choices it reads.",
        )
        for section, key, item in found
    ]
