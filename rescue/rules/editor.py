"""The rule-set editor's logic: cards (a plain-language form per item), reading a posted card back
into the definition, and the one-line summary of an element. No JSON is ever shown; every
decimal is stored as integer thousandths and converted exactly with ``Decimal``."""

from __future__ import annotations

import json
import re
from copy import deepcopy
from decimal import Decimal, InvalidOperation

from rescue.rules.schema import validate

SECTIONS = ("counters", "inputs", "elements", "bonuses", "multipliers", "deductions", "final")
SECTION_TITLES = {
    "counters": "Counters",
    "inputs": "Inputs",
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


def read_points(kind, text, old, attrs_text=None, known=()):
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
        names = [a.strip() for a in (attrs_text or "").split(",") if a.strip()]
        if not names and isinstance(old, dict) and "by_attribute" in old:
            names = old["by_attribute"]
        bad = [a for a in names if a not in known]
        if not names or bad:
            raise CardError(
                f"Name the categories the table is by, from: {', '.join(known) or 'none here'}."
            )
        return {"by_attribute": names, "table": _pairs(text, "The table")}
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


KNOWN_ATTRS = {
    "line": ("count", "tiles", "section"),
    "maze": ("victim_class", "tile_class", "kits_allowed"),
    "simulation": (),
}
MATCH_WORDS = {
    "gap": "gap tiles", "speedbump": "speed bumps", "intersection": "intersections",
    "ramp": "ramps", "obstacle": "obstacles", "seesaw": "seesaws", "checkpoint": "checkpoints",
    "steps": "steps", "blue": "blue tiles", "victim": "victims",
}  # fmt: skip
JUDGE_WORDS = {
    "check": "The judge ticks it",
    "count": "The judge enters how many",
    "visits": "The judge enters which visit it was",
    "choice": "The judge picks one of the choices",
}


def matches_text(el, definition) -> str:
    source = el["source"]
    if "map_items" in source:
        return f"{MATCH_WORDS.get(source['map_items'], source['map_items'])} on the map"
    if "sections" in source:
        return (
            "the stretches between checkpoints"
            if source["sections"] == "checkpoints"
            else "the stretch after the last checkpoint"
        )
    if "children_of" in source:
        parent = next(
            (e for e in definition["elements"] if e["key"] == source["children_of"]), None
        )
        return f"each {parent['label'].lower() if parent else source['children_of']} (it belongs to it)"
    return "once per run"


def judge_text(el) -> str:
    if isinstance(el["points"], dict) and "from_input" in el["points"]:
        return "The judge types the number"
    return JUDGE_WORDS.get(el.get("judge", "check"), "")


def uses(definition: dict, kind: str, key: str) -> list[str]:
    """Labels of the elements, bonuses, multipliers and deductions that read counter or input ``key``."""
    names = (
        (rf'"(?:input|from_input)": "{key}"',)
        if kind == "inputs"
        else (rf'"(?:counter|attempt_counter|of)": "{key}"',)
    )
    found = []
    for part in ("elements", "bonuses", "multipliers", "deductions"):
        for item in definition[part]:
            if any(re.search(n, json.dumps(item)) for n in names):
                found.append(item.get("label", item["key"]))
    return found


def _simple_cond(c) -> bool:
    if c in ({"parent_achieved": True}, {"total_positive": True}):
        return True
    if set(c) == {"input"}:
        return True
    return set(c) == {"counter_at_least"} and set(c["counter_at_least"]) == {"of", "value"}


def cond_values(conds):
    """``(picked, counter rows)``: the ticked conditions and ``[(counter, at least)]``."""
    picked, rows = [], []
    for c in conds:
        if c == {"parent_achieved": True}:
            picked.append("parent_achieved")
        elif c == {"total_positive": True}:
            picked.append("total_positive")
        elif set(c) == {"input"}:
            picked.append(f"input:{c['input']}")
        elif _simple_cond(c):
            rows.append((c["counter_at_least"]["of"], c["counter_at_least"]["value"]))
    return picked, rows


def read_conds(data, old, name):
    """The conditions after a post: the ones the form cannot show are kept, the rest are read."""
    out = [c for c in old if not _simple_cond(c)]
    for value in data.get(name, []):
        if value in ("parent_achieved", "total_positive"):
            out.append({value: True})
        elif value.startswith("input:"):
            out.append({"input": value[6:]})
    for n in range(len(old) + 3):
        counter = data.get(f"{name}_counter_{n}")
        if counter:
            at_least = _int(data.get(f"{name}_min_{n}"), "A condition's number", 1)
            out.append({"counter_at_least": {"of": counter, "value": at_least}})
    return out


def cond_fields(name, label, p, definition, conds, *, parent=False):
    picked, rows = cond_values(conds)
    options = [("total_positive", "Only if the score so far is above 0")]
    if parent:
        options.insert(0, ("parent_achieved", "Only if the item it belongs to counted"))
    options += [(f"input:{i['key']}", f"Only with: {i['label']}") for i in definition["inputs"]]
    fields = [_field(name, label, "multi", p(name, picked), options)]
    counters = [("", "No counter"), *((c["key"], c["label"]) for c in definition["counters"])]
    for n in range(len(rows) + 2):
        counter, at_least = rows[n] if n < len(rows) else ("", 1)
        fields.append(
            _field(
                f"{name}_counter_{n}",
                "Only if the count of",
                "pick",
                p(f"{name}_counter_{n}", counter),
                counters,
            )
        )
        fields.append(
            _field(f"{name}_min_{n}", "is at least", "number", p(f"{name}_min_{n}", at_least))
        )
    return fields


def _max_per_text(value):
    if isinstance(value, dict):
        return value["by_attribute"]
    return "" if value is None else str(value)


def _read_max_per(text, attrs):
    text = (text or "").strip()
    if not text:
        return None
    if text in attrs:
        return {"by_attribute": text}
    return _int(text, "The limit per item")


def _mult_text(mult):
    if not mult:
        return "", ""
    return mult["attribute"], ", ".join(f"{k}={from_milli(v)}" for k, v in mult["table"].items())


def _read_mult(attr, table, attrs):
    attr = (attr or "").strip()
    if not attr:
        return None
    if attr not in attrs:
        raise CardError(
            f"'{attr}' is not something this league's items carry: {', '.join(attrs) or 'nothing'}."
        )
    out = {}
    for part in re.split(r"[,\n;]+", table or ""):
        if part.strip():
            k, sep, v = part.partition("=")
            if not sep:
                raise CardError("Write each multiplier as category=factor.")
            out[k.strip()] = to_milli(v)
    return {"attribute": attr, "table": out}


def read_element(data, old: dict, definition: dict, league_type: str = "line") -> dict:
    attrs = KNOWN_ATTRS[league_type]
    el = deepcopy(old)
    el["label"] = (data.get("label") or "").strip() or old["label"]
    el["group"] = (data.get("group") or "").strip()
    el["source"] = source_dict(data.get("source") or source_value(old["source"]))
    el["judge"] = data.get("judge") or old.get("judge", "check")
    kind = data.get("points_kind") or points_kind(old["points"])
    el["points"] = read_points(
        kind, data.get("points_values"), old["points"], data.get("points_attrs"), attrs
    )
    _set(el, "times_map_count", bool(data.get("times_map_count")), False)
    if el["source"] == {"map_items": "ramp"}:
        el["count_unit"] = "consecutive_run" if data.get("count_unit") else "instance"
    _set(el, "max_per_instance", _read_max_per(data.get("max_per_instance"), attrs), None)
    _set(el, "max_total", _int(data.get("max_total"), "The limit for the whole run"), None)
    _set(el, "requires", read_conds(data, old.get("requires", []), "requires"), [])
    _set(
        el,
        "multiply_by_attribute",
        _read_mult(data.get("mult_attr"), data.get("mult_table"), attrs),
        None,
    )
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


def read_bonus(data, old: dict, definition: dict, league_type: str = "line") -> dict:
    bonus = deepcopy(old)
    bonus["label"] = (data.get("label") or "").strip() or old["label"]
    bonus["constant"] = _int(data.get("constant"), "The fixed part", 0)
    bonus["min"] = _int(data.get("min"), "The lowest value")
    bonus["max"] = _int(data.get("max"), "The highest value")
    bonus["when"] = read_conds(data, old.get("when", []), "when")
    terms = []
    for n in range(len(old.get("terms", [])) + 3):
        what = data.get(f"term_{n}_what")
        if what:
            terms.append(_term_dict(what, _int(data.get(f"term_{n}_times"), "Times", 1)))
    bonus["terms"] = terms
    return bonus


def read_multiplier(data, old: dict, definition: dict, league_type: str = "line") -> dict:
    mult = deepcopy(old)
    mult["label"] = (data.get("label") or "").strip() or old["label"]
    if "constant_milli" in old["source"]:
        mult["source"] = {"constant_milli": to_milli(data.get("factor"))}
        mult["when"] = read_conds(data, old.get("when", []), "when")
        return mult
    po = mult["per_occurrence"]
    po["factor_milli"] = to_milli(data.get("factor"))
    po["floor_milli"] = to_milli(data.get("floor") or "0")
    if "minus_per_counter" in po:
        po["minus_per_counter"]["milli"] = to_milli(data.get("minus") or "0")
    return mult


def read_counter(data, old: dict, definition: dict, league_type: str = "line") -> dict:
    counter = deepcopy(old)
    counter["label"] = (data.get("label") or "").strip() or old["label"]
    counter["scope"] = data.get("scope") or old["scope"]
    counter["min"] = _int(data.get("min"), "The lowest value", 0)
    return counter


def read_input(data, old: dict, definition: dict, league_type: str = "line") -> dict:
    item = deepcopy(old)
    item["label"] = (data.get("label") or "").strip() or old["label"]
    item["kind"] = data.get("kind") or old["kind"]
    _set(item, "min", _int(data.get("min"), "The lowest value"), None)
    _set(item, "max", _int(data.get("max"), "The highest value"), None)
    return item


READERS = {
    "counters": read_counter,
    "inputs": read_input,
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
    if section == "counters":
        return {"key": key, "label": label, "scope": "run", "min": 0}
    if section == "inputs":
        return {"key": key, "label": label, "kind": "check"}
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
        raise CardError("Add a counter first: a deduction is taken per count.")
    return {"key": key, "label": label, "counter": counters[0], "points": -1, "floor": None}


def apply(definition: dict, data, league_type: str = "line") -> dict:
    """The definition after the posted (flat) card's action; raises :class:`CardError`."""
    new = deepcopy(definition)
    section, action = data.get("section"), data.get("action")
    if section not in SECTIONS:
        raise CardError("Unknown part.")
    if section == "final":
        read_final(data, new)
    elif action == "add":
        new[section].append(new_item(section, data, new))
    else:
        items = new[section]
        index = _int(data.get("index"), "Position")
        if index is None or not 0 <= index < len(items):
            raise CardError("That item no longer exists.")
        if action == "remove":
            removed = items[index]
            if section in ("counters", "inputs"):
                users = uses(new, section, removed["key"])
                if users:
                    raise CardError(
                        f"{removed['label']} is used by {', '.join(users)}; change those first."
                    )
            items.pop(index)
            if section == "elements" and any(
                e["source"] == {"children_of": removed["key"]} for e in items
            ):
                raise CardError("Another element depends on this one; remove that first.")
            if section == "elements":
                refs = [
                    b.get("label", b["key"])
                    for b in new["bonuses"]
                    if any(
                        removed["key"] in (t.get("count"), t.get("element_points"))
                        for t in b.get("terms", [])
                    )
                ]
                if refs:
                    raise CardError(f"{', '.join(refs)} counts this element; change that first.")
        elif action in ("up", "down"):
            other = index - 1 if action == "up" else index + 1
            if 0 <= other < len(items):
                items[index], items[other] = items[other], items[index]
        else:
            items[index] = READERS[section](data, items[index], new, league_type)
    problems = validate(new)
    if problems:
        raise CardError(problems[0])
    return new


def element_card(el, definition, league_type, p):
    attrs = KNOWN_ATTRS[league_type]
    sources = [*SOURCES[league_type], RUN_SOURCE]
    sources += [
        (f"children_of:{e['key']}", f"Per {e['label']} (belongs to it)")
        for e in definition["elements"]
        if e["key"] != el["key"] and e["source"].get("map_items")
    ]
    kind = points_kind(el["points"])
    attr_help = (
        f"What items carry here: {', '.join(attrs)}." if attrs else "No categories in this league."
    )
    mult_attr, mult_table = _mult_text(el.get("multiply_by_attribute"))
    pts_attrs = ", ".join(el["points"]["by_attribute"]) if kind == "by_attribute" else ""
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
            "points_attrs",
            "Categories the table is by (comma separated)",
            "text",
            p("points_attrs", pts_attrs),
            help=attr_help,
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
    fields += [
        _field(
            "max_per_instance",
            "At most per item (a number, or a category such as kits_allowed)",
            "text",
            p("max_per_instance", _max_per_text(el.get("max_per_instance"))),
        ),
        _field(
            "max_total",
            "At most in the whole run",
            "number",
            p("max_total", _blank(el.get("max_total"))),
        ),
        _field(
            "mult_attr",
            "Multiply the points by a category",
            "text",
            p("mult_attr", mult_attr),
            help=attr_help,
        ),
        _field("mult_table", "Factors, as category=factor", "text", p("mult_table", mult_table)),
        *cond_fields(
            "requires", "Counts only if", p, definition, el.get("requires", []), parent=True
        ),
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
    fields = [
        _field("label", "Name", "text", p("label", bonus["label"])),
        _field("constant", "Fixed part", "number", p("constant", bonus.get("constant", 0))),
        *cond_fields("when", "Counts only if", p, definition, bonus.get("when", [])),
        _field("min", "Lowest value", "number", p("min", _blank(bonus.get("min")))),
        _field("max", "Highest value", "number", p("max", _blank(bonus.get("max")))),
    ]
    terms = bonus.get("terms", [])
    for n in range(len(terms) + 3):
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


def counter_card(counter, definition, p):
    return [
        _field("label", "Name", "text", p("label", counter["label"])),
        _field(
            "scope",
            "Counted",
            "pick",
            p("scope", counter["scope"]),
            [("run", "For the whole run"), ("section", "Per section")],
        ),
        _field("min", "Lowest value", "number", p("min", _blank(counter.get("min", 0)))),
    ]


def input_card(item, definition, p):
    return [
        _field("label", "Name", "text", p("label", item["label"])),
        _field(
            "kind",
            "The judge gives",
            "pick",
            p("kind", item["kind"]),
            [("check", "A tick"), ("number", "A number")],
        ),
        _field("min", "Lowest value", "number", p("min", _blank(item.get("min")))),
        _field("max", "Highest value", "number", p("max", _blank(item.get("max")))),
    ]


def multiplier_card(mult, definition, p):
    fields = [_field("label", "Name", "text", p("label", mult["label"]))]
    if "constant_milli" in mult["source"]:
        value = from_milli(mult["source"]["constant_milli"])
        return [
            *fields,
            _field("factor", "Factor (for example 1.1)", "text", p("factor", value)),
            *cond_fields("when", "Counts only if", p, definition, mult.get("when", [])),
        ]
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


def sections(
    definition: dict, league_type: str, posted=None, posted_at=None, info=None
) -> list[dict]:
    """The editor page: parts in assembly order, each with its cards. ``posted`` (flat) re-fills
    the one card that was just refused or tried; ``posted_at`` is its (section, index). ``info``
    adds ``{"counts": {element key: "6 on Main competition maps"}}``."""
    counts = (info or {}).get("counts", {})

    def reader(section, index):
        if posted is None or posted_at != (section, index):
            return lambda name, default: default
        return lambda name, default: posted.get(name, default)

    def used_line(section, item):
        users = uses(definition, section, item["key"])
        return "Used by: " + (", ".join(users) if users else "nothing yet")

    builders = {
        "counters": lambda c, po: (
            c["label"],
            used_line("counters", c) + f" · {c['scope']}",
            counter_card(c, definition, po),
            "",
        ),
        "inputs": lambda c, po: (
            c["label"],
            used_line("inputs", c),
            input_card(c, definition, po),
            "",
        ),
        "elements": lambda e, po: (
            e["label"],
            summary(e),
            element_card(e, definition, league_type, po),
            f"Matches: {matches_text(e, definition)}"
            + (f" · {counts[e['key']]}" if e["key"] in counts else "")
            + f" · {judge_text(e)}",
        ),
        "bonuses": lambda b, po: (b["label"], bonus_summary(b), bonus_card(b, definition, po), ""),
        "multipliers": lambda m, po: (
            m["label"],
            multiplier_summary(m),
            multiplier_card(m, definition, po),
            "",
        ),
        "deductions": lambda d, po: (
            d.get("label", d["key"]),
            f"{d['points']} per count",
            deduction_card(d, definition, po),
            "",
        ),
    }
    out = []
    for key in SECTIONS[:-1]:
        cards = []
        for i, item in enumerate(definition[key]):
            title, line, fields, matches = builders[key](item, reader(key, i))
            cards.append(
                {
                    "index": i,
                    "title": title,
                    "summary": line,
                    "matches": matches,
                    "fields": fields,
                    "movable": True,
                    "open": posted is not None and posted_at == (key, i),
                }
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
                    "open": True,
                    "fields": final_card(definition, reader("final", 0)),
                }
            ],
        }
    )
    return out
