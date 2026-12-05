"""How the Final score is calculated, in plain words, generated from a rule set.

The engine applies the parts in a fixed order (docs/superpowers/specs/2026-12-03-rescue-rule-sets-design.md,
"Assembly order"): the points of the scoring elements, the bonuses, the multipliers, rounding, the
deductions, then the lowest and highest possible score. ``describe`` lists, in that order, the items
that feed each part and whether each counts towards the Final score (``counts: false`` leaves an item
out: it is still recorded and shown, it just does not change the Final score). The editor shows it on
the Final score tab and rebuilds it whenever the page is drawn."""

from __future__ import annotations

PLUS, MINUS, TIMES = "+", "\u2212", "\u00d7"
#: ``(section, what the part is called, how the formula joins it)``, in the engine's order.
PARTS = (
    ("elements", "Points from the scoring elements", "elements"),
    ("bonuses", "Bonuses", "bonuses"),
    ("multipliers", "Multipliers", "multipliers"),
    ("deductions", "Deductions", "deductions"),
)


def _items(definition: dict, section: str, typed) -> list[dict]:
    """The items of ``section``; ``typed`` (the posted Final score fields of a page with a problem)
    says which are ticked, else each item's own ``counts``."""
    found = []
    for item in definition[section]:
        counts = item.get("counts", True)
        if typed is not None and f"seen_{section}_{item['key']}" in typed:
            counts = bool(typed.get(f"counts_{section}_{item['key']}"))
        found.append(
            {
                "section": section,
                "key": item["key"],
                "label": item.get("label") or item["key"],
                "counts": counts,
                "name": f"counts_{section}_{item['key']}",
                "seen": f"seen_{section}_{item['key']}",
            }
        )
    return found


def _bound(final: dict, key: str, word: str) -> str:
    value = final.get(key)
    if value is None:
        return ""
    return "never below 0" if key == "min" and value == 0 else f"{word} {value}"


def describe(definition: dict, typed=None) -> dict:
    """``{"sentence": str, "steps": [...], "notes": [...]}``. Each step is ``{"title", "sign",
    "section", "items"}`` for a part that has items, or ``{"title", "items": []}`` for rounding and
    the limits; ``sentence`` is the formula with only the items that count."""
    final = definition["final"]
    steps, counted = [], {}
    for section, title, _ in PARTS:
        items = _items(definition, section, typed)
        counted[section] = [i for i in items if i["counts"]]
        if items:
            steps.append({"title": title, "section": section, "items": items})
    rounding = final["rounding"] == "half_up"
    sentence = ""
    if counted["elements"] or counted["bonuses"]:
        added = [
            word
            for word, key in (
                ("points from the scoring elements", "elements"),
                ("bonuses", "bonuses"),
            )
            if counted[key]
        ]
        sentence = f" {PLUS} ".join(added)
        if counted["multipliers"]:
            sentence = (
                f"({sentence}) {TIMES} multipliers"
                if len(added) > 1
                else f"{sentence} {TIMES} multipliers"
            )
    elif counted["multipliers"]:
        sentence = "0"
    sentence = sentence or "0"
    if rounding:
        sentence += ", rounded to whole points (halves go up)"
    if counted["deductions"]:
        sentence = (
            f"({sentence}) {MINUS} deductions" if rounding else f"{sentence} {MINUS} deductions"
        )
    limits = [t for t in (_bound(final, "min", "lowest"), _bound(final, "max", "at most")) if t]
    text = f"Final score = {sentence}" + (f", {', '.join(limits)}" if limits else "")
    steps.insert(
        _round_at(steps),
        {
            "title": "Rounding" if rounding else "No rounding",
            "text": "Rounded to whole points, halves go up."
            if rounding
            else "The score is not rounded.",
            "items": [],
            "section": "",
        },
    )
    steps.append(
        {
            "title": "Lowest and highest possible score",
            "text": "; ".join(t[:1].upper() + t[1:] for t in limits) + "."
            if limits
            else "No limit.",
            "items": [],
            "section": "",
        }
    )
    notes = ["Ties are broken by time: the faster run ranks higher."]
    if definition.get("time_limit_seconds"):
        notes.append(f"Time counts up to {definition['time_limit_seconds']} seconds.")
    return {"sentence": text + ".", "steps": steps, "notes": notes}


def _round_at(steps) -> int:
    """Rounding comes after the multipliers and before the deductions."""
    sections = [s["section"] for s in steps]
    return sections.index("deductions") if "deductions" in sections else len(steps)
