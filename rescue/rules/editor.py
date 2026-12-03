"""The rule-set editor's logic: cards (a plain-language form per item), reading a posted card back
into the definition, and the one-line summary of an element. No JSON is ever shown; every
decimal is stored as integer thousandths and converted exactly with ``Decimal``."""

from __future__ import annotations

import re
from copy import deepcopy
from decimal import Decimal, InvalidOperation

from rescue.rules.schema import validate

SECTIONS = ("counters_inputs", "elements", "bonuses", "multipliers", "deductions", "final")
SECTION_TITLES = {
    "counters_inputs": "Counters and inputs",
    "elements": "Scoring elements",
    "bonuses": "Bonuses",
    "multipliers": "Multipliers",
    "deductions": "Deductions",
    "final": "Final score",
}
ASSEMBLY = (
    "The score is assembled in this order: scoring elements, bonuses, multipliers, rounding, "
    "deductions, then the lowest and highest allowed score."
)
MULTI_FIELDS = ("requires", "when")

#: What the judge screens can record per league: the "comes from" choices of a new element.
SOURCES = {
    "line": [
        ("map_items:gap", "Gap tiles"),
        ("map_items:speedbump", "Speed bumps"),
        ("map_items:intersection", "Intersections"),
        ("map_items:ramp", "Ramps"),
        ("map_items:obstacle", "Obstacles"),
        ("map_items:seesaw", "Seesaws"),
        ("sections:checkpoints", "Sections between checkpoints"),
        ("sections:last", "The section after the last checkpoint"),
    ],
    "maze": [
        ("map_items:checkpoint", "Checkpoints"),
        ("map_items:speedbump", "Speed bumps"),
        ("map_items:ramp", "Ramps"),
        ("map_items:steps", "Steps"),
        ("map_items:blue", "Blue tiles"),
        ("map_items:victim", "Victims"),
    ],
    "simulation": [],
}
RUN_SOURCE = ("run", "Once per run")
JUDGES = [
    ("check", "Ticked: achieved or not"),
    ("count", "A number: how many"),
    ("visits", "A number: which visit"),
    ("choice", "One of several choices"),
]
POINT_KINDS = [
    ("fixed", "A fixed number of points"),
    ("by_quantity", "By how many (table)"),
    ("by_attempt", "By visit or attempt number (list)"),
    ("per_tile_by_attempt", "Per tile, by lack of progress (list)"),
    ("by_attribute", "By category (table)"),
    ("from_input", "A number the judge types"),
]
KINDS = tuple(k for k, _ in POINT_KINDS if k != "fixed")
POINT_HELP = {
    "fixed": "One whole number, for example 10.",
    "by_quantity": "How many = points, separated by commas, for example 1=10, 2=30.",
    "by_attempt": "Points for the 1st, 2nd, 3rd... time, separated by commas. The last one counts "
    "for every later time, for example 30, 20, 10, 0.",
    "per_tile_by_attempt": "Points per tile with 0, 1, 2... lack of progress, separated by commas.",
    "by_attribute": "Category = points, separated by commas, for example letter|linear=5.",
    "from_input": "The key of the number input, for example manual_score.",
}


class CardError(ValueError):
    """A posted card that cannot be read; the message says why in plain words."""


def flat(data) -> dict:
    """A posted form as a plain dict: the pick-several fields as lists, the rest as text."""
    if not hasattr(data, "lists"):
        return dict(data)
    return {k: (v if k in MULTI_FIELDS else v[-1]) for k, v in data.lists()}


def to_milli(text) -> int:
    """``"1.25"`` as 1250. More than three decimals is refused, never rounded."""
    try:
        value = Decimal(str(text).strip()) * 1000
    except InvalidOperation:
        raise CardError(f"'{text}' is not a number.") from None
    if value != value.to_integral_value():
        raise CardError(f"'{text}' has more than 3 decimals.")
    return int(value)


def from_milli(milli: int) -> str:
    text = format(Decimal(milli) / 1000, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _int(text, what, default=None):
    text = str(text if text is not None else "").strip()
    if not text:
        return default
    try:
        return int(text)
    except ValueError:
        raise CardError(f"{what} must be a whole number.") from None


def _pairs(text, what):
    """``"1=10, 2=30"`` as ``{"1": 10, "2": 30}``."""
    table = {}
    for part in re.split(r"[,\n;]+", text or ""):
        if part.strip():
            key, sep, value = part.partition("=")
            if not sep:
                raise CardError(f"{what}: write each entry as name=points.")
            table[key.strip()] = _int(value, what)
    return table


def _list(text, what):
    return [_int(p, what) for p in re.split(r"[,\s]+", text or "") if p.strip()]


def _slug(label, taken):
    base = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_") or "item"
    key, n = base, 1
    while key in taken:
        n += 1
        key = f"{base}_{n}"
    return key


# --- element -------------------------------------------------------------------------------------


def source_value(source: dict) -> str:
    ((kind, arg),) = source.items()
    return "run" if kind == "run" else f"{kind}:{arg}"


def source_dict(value: str) -> dict:
    kind, _, arg = value.partition(":")
    return {"run": True} if kind == "run" else {kind: arg}


def points_kind(points) -> str:
    # The stored JSON may come back with its keys in any order: look the kind up by name.
    return "fixed" if isinstance(points, int) else next(k for k in KINDS if k in points)


def points_text(points) -> str:
    if isinstance(points, int):
        return str(points)
    kind = points_kind(points)
    if kind == "by_quantity":
        return ", ".join(f"{k}={v}" for k, v in points["by_quantity"].items())
    if kind == "by_attribute":
        return ", ".join(f"{k}={v}" for k, v in points["table"].items())
    if kind == "from_input":
        return points["from_input"]
    return ", ".join(str(v) for v in points[kind])


def read_points(kind, text, old):
    if kind == "fixed":
        return _int(text, "Points", 0)
    if kind == "by_quantity":
        return {"by_quantity": _pairs(text, "The table")}
    if kind == "by_attempt":
        return {"by_attempt": _list(text, "The list")}
    if kind == "per_tile_by_attempt":
        counter = old.get("attempt_counter", "lop") if isinstance(old, dict) else "lop"
        return {"per_tile_by_attempt": _list(text, "The list"), "attempt_counter": counter}
    if kind == "by_attribute":
        if not (isinstance(old, dict) and "by_attribute" in old):
            raise CardError("A category table can only be edited on an element that has one.")
        return {"by_attribute": old["by_attribute"], "table": _pairs(text, "The table")}
    return {"from_input": (text or "").strip()}


def summary(el: dict) -> str:
    """One line for the card head, e.g. "10 points per Gap"."""
    points, name = el["points"], el["label"]
    if isinstance(points, int):
        mult = " x the number on the tile" if el.get("times_map_count") else ""
        text = f"{points} points per {name}{mult}"
    else:
        kind = points_kind(points)
        text = {
            "by_quantity": f"{name}: points by how many ({points_text(points)})",
            "by_attempt": f"{name}: points by visit ({points_text(points)})",
            "per_tile_by_attempt": f"{name}: per tile {points_text(points)}, by lack of progress",
            "by_attribute": f"{name}: points by category ({points_text(points)})",
            "from_input": f"{name}: the number the judge types",
        }[kind]
    limits = []
    if el.get("max_total") is not None:
        limits.append(f"at most {el['max_total']} in the whole run")
    if isinstance(el.get("max_per_instance"), int):
        limits.append(f"at most {el['max_per_instance']} each")
    if el.get("requires"):
        limits.append("only with its conditions")
    return text + ("; " + ", ".join(limits) if limits else "")


def _set(item, key, value, default):
    """Store ``value``, or leave the key out when it is the default (a save that changes nothing
    leaves the rules, and so their version, as they were)."""
    if value == default:
        item.pop(key, None)
    else:
        item[key] = value


def read_element(data, old: dict, definition: dict) -> dict:
    el = deepcopy(old)
    el["label"] = (data.get("label") or "").strip() or old["label"]
    el["group"] = (data.get("group") or "").strip()
    el["source"] = source_dict(data.get("source") or source_value(old["source"]))
    el["judge"] = data.get("judge") or old.get("judge", "check")
    el["points"] = read_points(
        data.get("points_kind") or points_kind(old["points"]),
        data.get("points_values"),
        old["points"],
    )
    _set(el, "times_map_count", bool(data.get("times_map_count")), False)
    if el["source"] == {"map_items": "ramp"}:
        el["count_unit"] = "consecutive_run" if data.get("count_unit") else "instance"
    if not isinstance(old.get("max_per_instance"), dict):
        _set(el, "max_per_instance", _int(data.get("max_per_instance"), "The limit per item"), None)
    _set(el, "max_total", _int(data.get("max_total"), "The limit for the whole run"), None)
    inputs = {i["key"] for i in definition["inputs"]}
    keep = [
        c
        for c in old.get("requires", [])
        if not (c == {"parent_achieved": True} or ("input" in c and c["input"] in inputs))
    ]
    requires = keep + [
        {"parent_achieved": True} if v == "parent_achieved" else {"input": v.partition(":")[2]}
        for v in data.get("requires", [])
    ]
    _set(el, "requires", requires, [])
    if el["judge"] == "choice":
        choices = []
        for line in (data.get("choices") or "").splitlines():
            if line.strip():
                label, _, pts = line.rpartition("=")
                key = _slug(label, {c["key"] for c in choices})
                choices.append(
                    {"key": key, "label": label.strip(), "points": _int(pts, "A choice")}
                )
        el["choices"] = choices
    return el


# --- the other items -----------------------------------------------------------------------------


def _term_value(term: dict) -> str:
    if "count" in term:
        return f"count:{term['count']}" + (f":{term['where']}" if term.get("where") else "")
    if "element_points" in term:
        return f"points:{term['element_points']}"
    return f"counter:{term['counter']}"


def _term_dict(value: str, times: int) -> dict:
    kind, _, rest = value.partition(":")
    if kind == "counter":
        return {"counter": rest, "times": times}
    if kind == "points":
        return {"element_points": rest, "times": times}
    key, _, where = rest.partition(":")
    return {"count": key, "times": times, **({"where": where} if where else {})}


def read_bonus(data, old: dict, definition: dict) -> dict:
    bonus = deepcopy(old)
    bonus["label"] = (data.get("label") or "").strip() or old["label"]
    bonus["constant"] = _int(data.get("constant"), "The fixed part", 0)
    bonus["min"] = _int(data.get("min"), "The lowest value")
    bonus["max"] = _int(data.get("max"), "The highest value")
    inputs = {i["key"] for i in definition["inputs"]}
    kept = [c for c in old.get("when", []) if not ("input" in c and c["input"] in inputs)]
    bonus["when"] = kept + [{"input": v} for v in data.get("when", [])]
    terms = []
    for n in range(len(old.get("terms", [])) + 2):
        what = data.get(f"term_{n}_what")
        if what:
            terms.append(_term_dict(what, _int(data.get(f"term_{n}_times"), "Times", 1)))
    bonus["terms"] = terms
    return bonus


def read_multiplier(data, old: dict, definition: dict) -> dict:
    mult = deepcopy(old)
    mult["label"] = (data.get("label") or "").strip() or old["label"]
    if "constant_milli" in old["source"]:
        mult["source"] = {"constant_milli": to_milli(data.get("factor"))}
        return mult
    po = mult["per_occurrence"]
    po["factor_milli"] = to_milli(data.get("factor"))
    po["floor_milli"] = to_milli(data.get("floor") or "0")
    if "minus_per_counter" in po:
        po["minus_per_counter"]["milli"] = to_milli(data.get("minus") or "0")
    return mult


def read_deduction(data, old: dict, definition: dict) -> dict:
    ded = deepcopy(old)
    ded["label"] = (data.get("label") or "").strip() or old.get("label", old["key"])
    ded["counter"] = data.get("counter") or old["counter"]
    ded["points"] = _int(data.get("points"), "Points per count", 0)
    ded["floor"] = "zero_total" if data.get("floor") else None
    return ded


def read_final(data, definition: dict) -> None:
    final = definition["final"]
    final["rounding"] = data.get("rounding") or final["rounding"]
    final["raw_score"] = data.get("raw_score") or final["raw_score"]
    final["min"] = _int(data.get("min"), "The lowest score")
    final["max"] = _int(data.get("max"), "The highest score")
    definition["time_limit_seconds"] = _int(data.get("time_limit"), "The time limit")


def read_labels(data, definition: dict) -> None:
    for part in ("counters", "inputs"):
        for i, item in enumerate(definition[part]):
            label = (data.get(f"{part}_{i}") or "").strip()
            if label:
                item["label"] = label


READERS = {
    "elements": read_element,
    "bonuses": read_bonus,
    "multipliers": read_multiplier,
    "deductions": read_deduction,
}


def new_item(section: str, data, definition: dict) -> dict:
    label = (data.get("label") or "").strip()
    if not label:
        raise CardError("Give the new item a name.")
    key = _slug(label, {i["key"] for i in definition[section]})
    if section == "elements":
        source = source_dict(data.get("source") or "run")
        return {
            "key": key,
            "label": label,
            "group": "",
            "source": source,
            "judge": "check",
            "points": 0,
        }
    if section == "bonuses":
        return {
            "key": key,
            "label": label,
            "when": [],
            "constant": 0,
            "terms": [],
            "min": None,
            "max": None,
        }
    if section == "multipliers":
        return {"key": key, "label": label, "when": [], "source": {"constant_milli": 1000}}
    counters = [c["key"] for c in definition["counters"]]
    if not counters:
        raise CardError("There is no counter to deduct for.")
    return {"key": key, "label": label, "counter": counters[0], "points": -1, "floor": None}


def apply(definition: dict, data) -> dict:
    """The definition after the posted (flat) card's action; raises :class:`CardError`."""
    new = deepcopy(definition)
    section, action = data.get("section"), data.get("action")
    if section not in SECTIONS:
        raise CardError("Unknown part.")
    if section == "final":
        read_final(data, new)
    elif section == "counters_inputs":
        read_labels(data, new)
    elif action == "add":
        new[section].append(new_item(section, data, new))
    else:
        items = new[section]
        index = _int(data.get("index"), "Position")
        if index is None or not 0 <= index < len(items):
            raise CardError("That item no longer exists.")
        if action == "remove":
            removed = items.pop(index)["key"]
            if section == "elements" and any(
                e["source"] == {"children_of": removed} for e in items
            ):
                raise CardError("Another element depends on this one; remove that first.")
        elif action in ("up", "down"):
            other = index - 1 if action == "up" else index + 1
            if 0 <= other < len(items):
                items[index], items[other] = items[other], items[index]
        else:
            items[index] = READERS[section](data, items[index], new)
    problems = validate(new)
    if problems:
        raise CardError(problems[0])
    return new


# --- cards for the page ----------------------------------------------------------------------------


def _field(name, label, kind, value="", choices=(), help=""):
    return {
        "name": name,
        "label": label,
        "kind": kind,
        "value": value,
        "choices": list(choices),
        "help": help,
    }


def _blank(value):
    return "" if value is None else value


def element_card(el, definition, league_type, p):
    sources = [*SOURCES[league_type], RUN_SOURCE]
    sources += [
        (f"children_of:{e['key']}", f"Per {e['label']} (belongs to it)")
        for e in definition["elements"]
        if e["key"] != el["key"] and e["source"].get("map_items")
    ]
    kind = points_kind(el["points"])
    requires = el.get("requires", [])
    conds = ["parent_achieved"] if {"parent_achieved": True} in requires else []
    conds += [f"input:{c['input']}" for c in requires if "input" in c]
    cond_choices = [("parent_achieved", "Only if the item it belongs to counted")] + [
        (f"input:{i['key']}", f"Only with: {i['label']}") for i in definition["inputs"]
    ]
    fields = [
        _field("label", "Name", "text", p("label", el["label"])),
        _field("group", "Group", "text", p("group", el.get("group", ""))),
        _field("source", "Comes from", "pick", p("source", source_value(el["source"])), sources),
        _field("judge", "The judge records", "pick", p("judge", el.get("judge", "check")), JUDGES),
        _field("points_kind", "Points", "pick", p("points_kind", kind), POINT_KINDS),
        _field(
            "points_values",
            "Values",
            "text",
            p("points_values", points_text(el["points"])),
            help=POINT_HELP[kind],
        ),
        _field(
            "times_map_count",
            "Multiply by the number shown on the map tile",
            "check",
            p("times_map_count", el.get("times_map_count", False)),
        ),
    ]
    if el["source"] == {"map_items": "ramp"}:
        fields.append(
            _field(
                "count_unit",
                "Count one ramp per run of ramp tiles",
                "check",
                p("count_unit", el.get("count_unit") == "consecutive_run"),
            )
        )
    if not isinstance(el.get("max_per_instance"), dict):
        fields.append(
            _field(
                "max_per_instance",
                "At most per item",
                "number",
                p("max_per_instance", _blank(el.get("max_per_instance"))),
            )
        )
    fields += [
        _field(
            "max_total",
            "At most in the whole run",
            "number",
            p("max_total", _blank(el.get("max_total"))),
        ),
        _field("requires", "Counts only if", "multi", p("requires", conds), cond_choices),
    ]
    if el.get("judge") == "choice" or el.get("choices"):
        text = "\n".join(f"{c['label']}={c['points']}" for c in el.get("choices", []))
        fields.append(
            _field("choices", "Choices, one per line as name=points", "area", p("choices", text))
        )
    return fields


def bonus_card(bonus, definition, p):
    what = [(f"counter:{c['key']}", f"The count of: {c['label']}") for c in definition["counters"]]
    for el in definition["elements"]:
        what.append((f"count:{el['key']}", f"How many: {el['label']}"))
        if el.get("judge") == "visits":
            what.append(
                (f"count:{el['key']}:first_visit", f"How many, visited once: {el['label']}")
            )
        what.append((f"points:{el['key']}", f"The points of: {el['label']}"))
    when = [c["input"] for c in bonus.get("when", []) if "input" in c]
    inputs = [(i["key"], f"Only with: {i['label']}") for i in definition["inputs"]]
    fields = [
        _field("label", "Name", "text", p("label", bonus["label"])),
        _field("constant", "Fixed part", "number", p("constant", bonus.get("constant", 0))),
        _field("when", "Counts only if", "multi", p("when", when), inputs),
        _field("min", "Lowest value", "number", p("min", _blank(bonus.get("min")))),
        _field("max", "Highest value", "number", p("max", _blank(bonus.get("max")))),
    ]
    terms = bonus.get("terms", [])
    for n in range(len(terms) + 2):
        term = terms[n] if n < len(terms) else None
        value = _term_value(term) if term else ""
        fields.append(
            _field(
                f"term_{n}_what",
                f"Part {n + 1} adds",
                "pick",
                p(f"term_{n}_what", value),
                [("", "Nothing"), *what],
            )
        )
        fields.append(
            _field(
                f"term_{n}_times",
                "times",
                "number",
                p(f"term_{n}_times", term.get("times", 1) if term else 1),
            )
        )
    return fields


def multiplier_card(mult, definition, p):
    fields = [_field("label", "Name", "text", p("label", mult["label"]))]
    if "constant_milli" in mult["source"]:
        value = from_milli(mult["source"]["constant_milli"])
        return [*fields, _field("factor", "Factor (for example 1.1)", "text", p("factor", value))]
    po = mult["per_occurrence"]
    fields += [
        _field(
            "factor",
            "Factor for each counted entry (for example 1.4)",
            "text",
            p("factor", from_milli(po["factor_milli"])),
        ),
        _field(
            "floor",
            "Lowest factor per entry",
            "text",
            p("floor", from_milli(po.get("floor_milli", 0))),
        ),
    ]
    if "minus_per_counter" in po:
        less = from_milli(po["minus_per_counter"]["milli"])
        fields.append(
            _field(
                "minus", "Less for each lack of progress in its section", "text", p("minus", less)
            )
        )
    return fields


def deduction_card(ded, definition, p):
    counters = [(c["key"], c["label"]) for c in definition["counters"]]
    return [
        _field("label", "Name", "text", p("label", ded.get("label", ded["key"]))),
        _field("counter", "For each", "pick", p("counter", ded["counter"]), counters),
        _field("points", "Points each", "number", p("points", ded["points"])),
        _field(
            "floor",
            "Never take the score below 0",
            "check",
            p("floor", ded.get("floor") == "zero_total"),
        ),
    ]


def final_card(definition, p):
    final = definition["final"]
    rounding = [("half_up", "Round halves up"), ("none", "Whole numbers only")]
    raw = [("final", "The final score"), ("before_multipliers", "The score before multipliers")]
    return [
        _field("rounding", "Rounding", "pick", p("rounding", final["rounding"]), rounding),
        _field("raw_score", "The raw score is", "pick", p("raw_score", final["raw_score"]), raw),
        _field("min", "Lowest score", "number", p("min", _blank(final["min"]))),
        _field("max", "Highest score", "number", p("max", _blank(final["max"]))),
        _field(
            "time_limit",
            "Time limit in seconds",
            "number",
            p("time_limit", _blank(definition.get("time_limit_seconds"))),
        ),
    ]


def bonus_summary(bonus):
    return f"A fixed {bonus.get('constant', 0)} plus {len(bonus.get('terms', []))} part(s)"


def multiplier_summary(mult):
    if "constant_milli" in mult["source"]:
        return f"Multiplies the score by {from_milli(mult['source']['constant_milli'])}"
    return f"Each counted entry multiplies by {from_milli(mult['per_occurrence']['factor_milli'])}"


def sections(definition: dict, league_type: str, posted=None, posted_at=None) -> list[dict]:
    """The editor page: parts in assembly order, each with its cards. ``posted`` (flat) re-fills
    the one card that was just refused; ``posted_at`` is its (section, index)."""

    def reader(section, index):
        if posted is None or posted_at != (section, index):
            return lambda name, default: default
        return lambda name, default: posted.get(name, default)

    names = [
        _field(f"{part}_{i}", f"{item['label']} ({item['key']})", "text", item["label"])
        for part in ("counters", "inputs")
        for i, item in enumerate(definition[part])
    ]
    out = [
        {
            "key": "counters_inputs",
            "title": SECTION_TITLES["counters_inputs"],
            "can_add": False,
            "cards": [{"index": 0, "title": "Names", "summary": "", "fields": names, "open": True}],
        }
    ]
    builders = {
        "elements": lambda e, po: (
            e["label"],
            summary(e),
            element_card(e, definition, league_type, po),
        ),
        "bonuses": lambda b, po: (b["label"], bonus_summary(b), bonus_card(b, definition, po)),
        "multipliers": lambda m, po: (
            m["label"],
            multiplier_summary(m),
            multiplier_card(m, definition, po),
        ),
        "deductions": lambda d, po: (
            d.get("label", d["key"]),
            f"{d['points']} per count",
            deduction_card(d, definition, po),
        ),
    }
    for key, build in builders.items():
        cards = []
        for i, item in enumerate(definition[key]):
            title, line, fields = build(item, reader(key, i))
            cards.append(
                {"index": i, "title": title, "summary": line, "fields": fields, "movable": True}
            )
        add = [*SOURCES[league_type], RUN_SOURCE] if key == "elements" else None
        out.append(
            {
                "key": key,
                "title": SECTION_TITLES[key],
                "cards": cards,
                "can_add": True,
                "add_sources": add,
            }
        )
    out.append(
        {
            "key": "final",
            "title": SECTION_TITLES["final"],
            "can_add": False,
            "cards": [
                {
                    "index": 0,
                    "title": "Rounding and limits",
                    "summary": "",
                    "fields": final_card(definition, reader("final", 0)),
                }
            ],
        }
    )
    return out
