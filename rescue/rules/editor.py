"""The rule-set editor's logic. The whole rule set is one form: every card posts its fields as
``<section>-<index>-<field>``; ``read_draft`` turns a post into a draft definition, ``act`` applies
Add / Remove / move to it, and nothing is stored until Save. ``sections`` builds the page: tabs of
cards of grouped fields, with plain-language summaries. Choosers are pick lists of labels and
tables are editable rows; no key, JSON or syntax is ever shown. Decimals are typed as decimals and
stored as whole thousandths (``Decimal``, no rounding)."""

from __future__ import annotations

import json
import re
from copy import deepcopy
from decimal import Decimal, InvalidOperation

from rescue.rules.map_items import choice_attributes, source_type
from rescue.rules.schema import validate_detailed

SECTIONS = ("elements", "bonuses", "multipliers", "deductions", "map_items", "counters", "inputs")
TABS = (
    ("elements", "Scoring elements", ("elements",),
     "Things that earn points, such as tiles, obstacles or victims. Each says where it comes from, what the judge records and how many points it gives."),
    ("bonuses", "Bonuses", ("bonuses",),
     "Points added after the elements, such as the exit bonus. A bonus adds up counts and points of other items."),
    ("multipliers", "Multipliers", ("multipliers",),
     "Factors the score is multiplied by after the bonuses."),
    ("deductions", "Deductions", ("deductions",),
     "Points taken off at the end for each count of something, such as a misidentified victim."),
    ("map_items", "Map items", ("map_items",),
     "What a map can carry: a speed bump, a ramp, a victim. Each says where it sits and what each one has, such as a victim's type. Scoring elements pick the map items they score; the maps follow these types."),
    ("counters", "Counters and inputs", ("counters", "inputs"),
     "What the judge records besides the elements. Counters are tallies, such as lack of progress; inputs are run-wide ticks or numbers, such as the exit bonus. Bonuses and deductions use them."),
    ("final", "Final score", (),
     "How the Final score is calculated, from these rules, and which items count towards it. An item that does not count is still recorded and shown, but it does not change the Final score."),
)  # fmt: skip
TAB_KEYS = tuple(t[0] for t in TABS)
ADD_LABELS = {
    "elements": "Add scoring element", "bonuses": "Add bonus", "multipliers": "Add multiplier",
    "deductions": "Add deduction", "map_items": "Add map item", "counters": "Add counter",
    "inputs": "Add input",
}  # fmt: skip
NEW_LABELS = {
    "elements": "New scoring element", "bonuses": "New bonus", "multipliers": "New multiplier",
    "deductions": "New deduction", "map_items": "New map item", "counters": "New counter",
    "inputs": "New input",
}  # fmt: skip

RUN_SOURCE = ("run", "Once per run")
JUDGES = [
    ("check", "A tick: achieved or not"),
    ("count", "A number: how many"),
    ("visits", "A number: which visit"),
    ("choice", "One of several choices"),
]
JUDGE_WORDS = {
    "check": "The judge ticks it",
    "count": "The judge enters how many",
    "visits": "The judge enters which visit it was",
    "choice": "The judge picks one of the choices",
}
ROUNDING = [("half_up", "Round to whole points, halves go up"), ("none", "Do not round")]
RAW = [("final", "The final score"), ("before_multipliers", "The score before the multipliers")]


class CardError(ValueError):
    """A problem with one field of one card, in plain words."""

    def __init__(self, message, at=None):
        super().__init__(message)
        self.at = at  # ``(section, index)`` of the card it is about, if any


# --- numbers ------------------------------------------------------------------------------------


def to_milli(text) -> int:
    """``"1.25"`` as 1250. More than three decimals is refused, never rounded."""
    try:
        value = Decimal(str(text).strip().replace(",", ".")) * 1000
    except InvalidOperation:
        raise CardError(f"'{text}' is not a number.") from None
    if value != value.to_integral_value():
        raise CardError(f"'{text}' has more than 3 decimals.")
    return int(value)


def from_milli(milli: int) -> str:
    text = format(Decimal(milli) / 1000, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def slug(label, taken):
    base = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_") or "item"
    key, n = base, 1
    while key in taken:
        n += 1
        key = f"{base}_{n}"
    return key


def lower(label) -> str:
    return label[:1].lower() + label[1:] if label and not label[:2].isupper() else label


# --- reading a post --------------------------------------------------------------------------------


def flat(data) -> dict:
    """A posted form as a plain dict (the last value of each name)."""
    return dict(data.items()) if hasattr(data, "items") else dict(data)


def sub(data: dict, prefix: str) -> dict:
    return {k[len(prefix) :]: v for k, v in data.items() if k.startswith(prefix)}


class Reader:
    """Reads one card's fields; a field that cannot be read keeps ``errors[name]`` and its default."""

    def __init__(self, data: dict):
        self.d, self.errors = data, {}

    def text(self, name, default=""):
        value = self.d.get(name)
        return default if value is None else str(value).strip()

    def flag(self, name) -> bool:
        return bool(self.d.get(name))

    def int(self, name, what, default=None):
        raw = self.text(name)
        if not raw:
            return default
        try:
            return int(raw)
        except ValueError:
            self.errors[name] = f"{what} must be a whole number."
            return default

    def milli(self, name, what, default=0):
        raw = self.text(name)
        if not raw:
            return default
        try:
            return to_milli(raw)
        except CardError as exc:
            self.errors[name] = f"{what}: {exc}"
            return default

    def rows(self, base, cols):
        """The filled rows of an editable table, in order: ``[[value per column], ...]``."""
        found = {
            int(m.group(1))
            for k in self.d
            if (m := re.fullmatch(rf"{re.escape(base)}_(\d+)_\w+", k))
        }
        out = []
        for i in sorted(found):
            vals = [str(self.d.get(f"{base}_{i}_{c}") or "").strip() for c in cols]
            if any(vals):
                out.append(vals)
        return out

    def int_cell(self, base, value, what):
        try:
            return int(value)
        except ValueError:
            self.errors[base] = f"{what} must be whole numbers."
            return 0


# --- element -----------------------------------------------------------------------------------


def source_value(source: dict) -> str:
    ((kind, arg),) = source.items()
    return "run" if kind == "run" else f"{kind}:{arg}"


def source_dict(value: str) -> dict:
    kind, _, arg = value.partition(":")
    return {"run": True} if kind == "run" else {kind: arg}


def points_kind(points) -> str:
    if isinstance(points, int):
        return "fixed"
    return next(
        k
        for k in ("by_quantity", "by_attempt", "per_tile_by_attempt", "by_attribute", "from_input")
        if k in points
    )


def _simple_cond(c) -> bool:
    if c in ({"parent_achieved": True}, {"total_positive": True}) or set(c) == {"input"}:
        return True
    return set(c) == {"counter_at_least"} and set(c["counter_at_least"]) == {"of", "value"}


def cond_rows(conds):
    """``[(kind, number)]``, one per condition. A condition the form has no field for (an "any of")
    is a row of its own, ``keep:<its place>``, so it can be removed like the others."""
    rows = []
    for n, c in enumerate(conds):
        if not _simple_cond(c):
            rows.append((f"keep:{n}", ""))
        elif c == {"parent_achieved": True}:
            rows.append(("parent_achieved", ""))
        elif c == {"total_positive": True}:
            rows.append(("total_positive", ""))
        elif set(c) == {"input"}:
            rows.append((f"input:{c['input']}", ""))
        else:
            rows.append(
                (f"counter:{c['counter_at_least']['of']}", str(c["counter_at_least"]["value"]))
            )
    return rows


def read_conds(r: Reader, old, base):
    out = []
    for kind, n in r.rows(base, ("kind", "n")):
        if kind in ("parent_achieved", "total_positive"):
            out.append({kind: True})
        elif kind.startswith("input:"):
            out.append({"input": kind[6:]})
        elif kind.startswith("keep:"):
            place = int(kind[5:])
            if place < len(old):
                out.append(old[place])
        elif kind.startswith("counter:"):
            try:
                out.append({"counter_at_least": {"of": kind[8:], "value": int(n or 1)}})
            except ValueError:
                r.errors[base] = "The number in a condition must be whole."
    return out


def read_element(d: dict, old: dict, definition: dict, league_type: str):
    r = Reader(d)
    el = deepcopy(old)
    el["label"] = r.text("label") or old["label"]
    el["group"] = r.text("group")
    el["source"] = source_dict(r.text("source") or source_value(old["source"]))
    el["judge"] = r.text("judge") or old.get("judge", "check")
    kind = r.text("points_kind") or points_kind(old["points"])
    el["points"] = _read_points(r, kind, old["points"], definition, el["source"])
    _set(el, "times_map_count", r.flag("times_map_count"), False)
    if el["source"] == {"map_items": "ramp"}:
        if r.flag("count_unit"):
            el["count_unit"] = "consecutive_run"
        elif "count_unit" in old:
            el["count_unit"] = "instance"
    if r.text("max_attr"):
        el["max_per_instance"] = {"by_attribute": r.text("max_attr")}
    else:
        _set(el, "max_per_instance", r.int("max_per", "The limit per item"), None)
    _set(el, "max_total", r.int("max_total", "The limit for the whole run"), None)
    _set(el, "requires", read_conds(r, old.get("requires", []), "cond"), [])
    mult = None
    rows = r.rows("mul", ("cat", "factor"))
    if rows:
        attr = rows[0][0].partition("|")[0]
        table = {}
        for cat, factor in rows:
            a, _, value = cat.partition("|")
            if a != attr:
                r.errors["mul"] = "Use one kind of category for the factors."
            try:
                table[value] = to_milli(factor)
            except CardError as exc:
                r.errors["mul"] = str(exc)
        mult = {"attribute": attr, "table": table}
    _set(el, "multiply_by_attribute", mult, None)
    if el["judge"] == "choice":
        kept = {c["label"]: c["key"] for c in old.get("choices", [])}
        choices = []
        for label, pts in r.rows("choice", ("label", "points")):
            taken = {c["key"] for c in choices}
            key = kept.get(label)
            choices.append(
                {
                    "key": key if key and key not in taken else slug(label, taken),
                    "label": label,
                    "points": r.int_cell("choice", pts or "0", "Choice points"),
                }
            )
        el["choices"] = choices
    return el, r.errors


def _read_points(r: Reader, kind: str, old, definition: dict, source: dict):
    if kind == "fixed":
        return r.int("points_fixed", "The points", 0)
    if kind == "by_quantity":
        table = {}
        for k, v in r.rows("qty", ("k", "v")):
            table[k] = r.int_cell("qty", v or "0", "Points")
        if all(k.isdigit() for k in table):  # 2 before 10
            table = dict(sorted(table.items(), key=lambda item: int(item[0])))
        return {"by_quantity": table}
    if kind == "by_attempt":
        return {
            "by_attempt": [r.int_cell("att", v[0] or "0", "Points") for v in r.rows("att", ("v",))]
        }
    if kind == "per_tile_by_attempt":
        counter = r.text("points_counter") or (
            old.get("attempt_counter") if isinstance(old, dict) else ""
        )
        return {
            "per_tile_by_attempt": [
                r.int_cell("tile", v[0] or "0", "Points") for v in r.rows("tile", ("v",))
            ],
            "attempt_counter": counter,
        }
    if kind == "by_attribute":
        names = (
            list(old["by_attribute"])
            if isinstance(old, dict) and "by_attribute" in old
            else [a["key"] for a in choice_attributes(source_type(definition, source))]
        )
        table = {}
        for *cats, pts in r.rows("cat", ("a", "b", "c", "v")):
            values = cats[: len(names)]
            if all(values):
                table["|".join(values)] = r.int_cell("cat", pts or "0", "Points")
            else:
                r.errors["cat"] = "Choose a category in every column of the table."
        return {"by_attribute": names, "table": table}
    return {"from_input": r.text("points_input")}


def _set(item, key, value, default):
    """Store ``value``, or leave the key out when it is the default (a save that changes nothing
    leaves the rules as they were)."""
    if value == default:
        item.pop(key, None)
    else:
        item[key] = value


# --- bonuses, multipliers, deductions, counters, inputs -----------------------------------------------


def term_value(term: dict) -> str:
    if "count" in term:
        return f"{'first' if term.get('where') else 'count'}:{term['count']}"
    if "element_points" in term:
        return f"points:{term['element_points']}"
    return f"counter:{term['counter']}"


def term_dict(value: str, times: int) -> dict:
    kind, _, key = value.partition(":")
    if kind == "counter":
        return {"counter": key, "times": times}
    if kind == "points":
        return {"element_points": key, "times": times}
    return {"count": key, "times": times, **({"where": "first_visit"} if kind == "first" else {})}


def read_bonus(d, old, definition, league_type):
    r = Reader(d)
    bonus = deepcopy(old)
    bonus["label"] = r.text("label") or old["label"]
    bonus["constant"] = r.int("constant", "The fixed part", 0)
    bonus["min"] = r.int("min", "The lowest value")
    bonus["max"] = r.int("max", "The highest value")
    bonus["when"] = read_conds(r, old.get("when", []), "cond")
    terms = []
    for what, times in r.rows("term", ("what", "times")):
        if what:
            terms.append(term_dict(what, r.int_cell("term", times or "1", "Times")))
    bonus["terms"] = terms
    return bonus, r.errors


def read_multiplier(d, old, definition, league_type):
    r = Reader(d)
    mult = deepcopy(old)
    mult["label"] = r.text("label") or old["label"]
    if "constant_milli" in old["source"]:
        mult["source"] = {"constant_milli": r.milli("factor", "The factor", 1000)}
        mult["when"] = read_conds(r, old.get("when", []), "cond")
        return mult, r.errors
    po = mult["per_occurrence"]
    po["factor_milli"] = r.milli("factor", "The factor", po["factor_milli"])
    po["floor_milli"] = r.milli("floor", "The lowest factor", po.get("floor_milli", 0))
    if "minus_per_counter" in po:
        po["minus_per_counter"]["milli"] = r.milli(
            "minus", "The reduction", po["minus_per_counter"]["milli"]
        )
    return mult, r.errors


def read_deduction(d, old, definition, league_type):
    r = Reader(d)
    ded = deepcopy(old)
    ded["label"] = r.text("label") or old.get("label", old["key"])
    ded["counter"] = r.text("counter") or old["counter"]
    ded["points"] = r.int("points", "The points each", 0)
    return ded, r.errors


def read_map_item(d, old, definition, league_type):
    r = Reader(d)
    item = deepcopy(old)
    item["label"] = r.text("label") or old["label"]
    item["where"] = r.text("where") or old["where"]
    item["repeats"] = r.flag("repeats")
    prior = {a["key"]: a for a in old["attributes"]}
    attrs: dict[str, dict] = {}  # by the key carried in the row
    for name, value, set_by, akey, vkey in r.rows(
        "attr", ("name", "value", "set_by", "akey", "vkey")
    ):
        if not name:
            r.errors["attr"] = "Every row needs the name of its attribute."
            continue
        key = akey or next((k for k, a in prior.items() if a["label"] == name), "")
        attr = next((a for a in attrs.values() if a["key"] == key and key), None)
        if attr is None:
            key = key or slug(name, {a["key"] for a in attrs.values()} | set(prior))
            attr = attrs[key] = {
                "key": key,
                "label": name,
                "set_by": set_by or prior.get(key, {}).get("set_by", "map"),
            }
        if value:
            values = attr.setdefault("values", [])
            taken = {v["key"] for v in values}
            kept = vkey if vkey and vkey not in taken else slug(value, taken)
            values.append({"key": kept, "label": value})
    item["attributes"] = [a if "values" in a else {**a, "number": True} for a in attrs.values()]
    return item, r.errors


def read_counter(d, old, definition, league_type):
    r = Reader(d)
    counter = deepcopy(old)
    counter["label"] = r.text("label") or old["label"]
    counter["scope"] = r.text("scope") or old["scope"]
    counter["min"] = r.int("min", "The lowest value", 0)
    return counter, r.errors


def read_input(d, old, definition, league_type):
    r = Reader(d)
    item = deepcopy(old)
    item["label"] = r.text("label") or old["label"]
    item["kind"] = r.text("kind") or old["kind"]
    _set(item, "min", r.int("min", "The lowest value"), None)
    _set(item, "max", r.int("max", "The highest value"), None)
    return item, r.errors


def read_final(d: dict, definition: dict):
    r = Reader(d)
    final = definition["final"]
    final["rounding"] = r.text("rounding") or final["rounding"]
    final["raw_score"] = r.text("raw_score") or final["raw_score"]
    final["min"] = r.int("min", "The lowest score")
    final["max"] = r.int("max", "The highest score")
    definition["time_limit_seconds"] = r.int("time_limit", "The time limit")
    for section in ("elements", "bonuses", "multipliers", "deductions"):
        for item in definition[section]:
            if r.text(f"seen_{section}_{item['key']}"):  # the page showed this item's tick
                _set(item, "counts", r.flag(f"counts_{section}_{item['key']}"), True)
    return r.errors


READERS = {
    "elements": read_element, "bonuses": read_bonus, "multipliers": read_multiplier,
    "deductions": read_deduction, "map_items": read_map_item, "counters": read_counter,
    "inputs": read_input,
}  # fmt: skip


def new_item(section: str, definition: dict) -> dict:
    label = NEW_LABELS[section]
    key = slug(label, {i["key"] for i in definition[section]})
    if section == "map_items":
        return {"key": key, "label": label, "where": "tile", "repeats": False, "attributes": []}
    if section == "counters":
        return {"key": key, "label": label, "scope": "run", "min": 0}
    if section == "inputs":
        return {"key": key, "label": label, "kind": "check"}
    if section == "elements":
        return {
            "key": key,
            "label": label,
            "group": "",
            "source": {"run": True},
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
    counters = definition["counters"]
    if not counters:
        raise CardError("Add a counter first: a deduction is taken for each count of something.")
    return {"key": key, "label": label, "counter": counters[0]["key"], "points": -1}


def uses(definition: dict, kind: str, key: str) -> list[str]:
    """Labels of the items that read counter or input ``key`` (matched as plain text)."""
    names = ("input", "from_input") if kind == "inputs" else ("counter", "attempt_counter", "of")
    wanted = [f'"{name}": {json.dumps(key)}' for name in names]
    found = []
    for part in ("elements", "bonuses", "multipliers", "deductions"):
        for item in definition[part]:
            text = json.dumps(item)
            if any(w in text for w in wanted):
                found.append(item.get("label", item["key"]))
    return found


def _shaped(loaded) -> bool:
    """Whether ``loaded`` has the shape the editor reads: every section a list of items with a
    key, and ``final`` an object. Whether the rules are sound is for Save to say."""
    return (
        isinstance(loaded, dict)
        and isinstance(loaded.get("final"), dict)
        and all(
            isinstance(loaded.get(s), list)
            and all(isinstance(i, dict) and isinstance(i.get("key"), str) for i in loaded[s])
            for s in SECTIONS
        )
    )


def base_of(definition: dict, data: dict) -> dict:
    """The draft the posted form was made from: the page carries it (``draft``), sound or not, so
    Add, Remove and the arrows survive a problem and the fields land on the items they came from.
    A draft that is missing or cannot be read is the stored rules."""
    try:
        loaded = json.loads(data.get("draft") or "")
    except ValueError:
        return definition
    return loaded if _shaped(loaded) else definition


def read_draft(definition: dict, data: dict, league_type: str):
    """``(draft definition, errors)`` from a posted form. ``errors`` maps ``(section, index)`` to
    ``{field: message}`` for fields that could not be read; they keep their saved value."""
    base = base_of(definition, data)
    draft, errors = deepcopy(base), {}
    for section in SECTIONS:
        for i, old in enumerate(base[section]):
            item, errs = READERS[section](sub(data, f"{section}-{i}-"), old, draft, league_type)
            draft[section][i] = item
            if errs:
                errors[(section, i)] = errs
    final_errors = read_final(sub(data, "final-0-"), draft)
    if final_errors:
        errors[("final", 0)] = final_errors
    return draft, errors


def act(draft: dict, action: str, stored: dict | None = None) -> tuple[str, int | None] | None:
    """Apply ``add:<section>``, ``remove:<section>:<i>``, ``up|down:<section>:<i>`` or
    ``restore:<section>:<key>`` (an item of ``stored`` that the draft removed) to ``draft``.
    Returns ``(section, index)`` of the card to show, or None. Raises :class:`CardError`."""
    name, _, rest = action.partition(":")
    section, _, index = rest.partition(":")
    if name not in ("add", "remove", "up", "down", "restore") or section not in SECTIONS:
        return None
    items = draft[section]
    if name == "restore":
        old = next((n for n, i in enumerate(stored[section]) if i["key"] == index), None)
        if old is None or any(i["key"] == index for i in items):
            return None
        items.insert(min(old, len(items)), deepcopy(stored[section][old]))
        return section, min(old, len(items) - 1)
    if name == "add":
        items.append(new_item(section, draft))
        return section, len(items) - 1
    i = int(index)
    if not 0 <= i < len(items):
        raise CardError("That item no longer exists.")
    if name == "remove":
        removed = items[i]
        if section == "map_items":
            users = [
                e["label"]
                for e in draft["elements"]
                if e["source"] == {"map_items": removed["key"]}
            ]
            if users:
                raise CardError(
                    f"{removed['label']} is used by {', '.join(users)}. Change those first.",
                    (section, i),
                )
        if section in ("counters", "inputs"):
            users = uses(draft, section, removed["key"])
            if users:
                raise CardError(
                    f"{removed['label']} is used by {', '.join(users)}. Change those first.",
                    (section, i),
                )
        if section == "elements":
            kids = [e["label"] for e in items if e["source"] == {"children_of": removed["key"]}]
            refs = [
                b["label"]
                for b in draft["bonuses"]
                if any(
                    removed["key"] in (t.get("count"), t.get("element_points"))
                    for t in b.get("terms", [])
                )
            ]
            if kids or refs:
                raise CardError(
                    f"{', '.join(kids + refs)} depends on {removed['label']}. Change that first.",
                    (section, i),
                )
        items.pop(i)
        return None
    other = i - 1 if name == "up" else i + 1
    if 0 <= other < len(items):
        items[i], items[other] = items[other], items[i]
        return section, other
    return section, i


def moved_to(action: str, focus, size: int) -> dict[int, int | None]:
    """Where each item of the section the action worked on went: ``{old index: new index}``
    (``None``: removed). ``focus``: what :func:`act` returned; ``size``: the section's length
    before the action."""
    name, _, rest = action.partition(":")
    index = rest.partition(":")[2]
    if name == "remove":
        i = int(index)
        return {j: None if j == i else j - (j > i) for j in range(size)}
    if name in ("up", "down"):
        i = int(index)
        other = focus[1] if focus else i
        return {j: other if j == i else i if j == other else j for j in range(size)}
    if name == "restore" and focus:
        return {j: j + (j >= focus[1]) for j in range(size)}
    return {j: j for j in range(size)}


def follow(data: dict, errors: dict, section: str, where: dict[int, int | None]):
    """``data`` and ``errors`` with the fields and problems of ``section``'s cards moved to the
    cards' new places, so a value typed into a card (and its error) stays with that card."""
    prefix = re.compile(rf"{re.escape(section)}-(\d+)-(.*)", re.DOTALL)
    moved = {}
    for key, value in data.items():
        m = prefix.fullmatch(key)
        if not m:
            moved[key] = value
        elif where.get(int(m.group(1))) is not None:
            moved[f"{section}-{where[int(m.group(1))]}-{m.group(2)}"] = value
    found = {}
    for (sec, i), problem in errors.items():
        if sec != section:
            found[(sec, i)] = problem
        elif where.get(i) is not None:
            found[(sec, where[i])] = problem
    return moved, found


def problems(draft: dict) -> tuple[dict, list[str]]:
    """The draft's validation problems: ``({(section, index): {field or "_card": sentence}}, page
    sentences)``. A card keeps the first sentence of each field."""
    placed: dict = {}
    page = []
    for section, key, field, message in validate_detailed(draft):
        index = None
        if section in SECTIONS and key is not None:
            index = next((i for i, it in enumerate(draft[section]) if it["key"] == key), None)
        if section in SECTIONS and index is not None:
            placed.setdefault((section, index), {}).setdefault(field or "_card", message)
        elif section == "final":
            placed.setdefault(("final", 0), {}).setdefault(field or "_card", message)
        else:
            page.append(message)
    return placed, page


NOUNS = {
    "elements": ("scoring element", "scoring elements"), "bonuses": ("bonus", "bonuses"),
    "multipliers": ("multiplier", "multipliers"), "deductions": ("deduction", "deductions"),
    "map_items": ("map item", "map items"), "counters": ("counter", "counters"),
    "inputs": ("input", "inputs"),
}  # fmt: skip


def changes(stored: dict, draft: dict) -> tuple[list[str], list[dict]]:
    """What the draft does to the stored rules, in words (``["1 scoring element removed", ...]``),
    and the removed items as ``{"section", "key", "label"}`` so the page can offer to put them back."""
    said, removed = [], []
    for section in SECTIONS:
        one, many = NOUNS[section]
        old = {i["key"]: i for i in stored[section]}
        new = {i["key"]: i for i in draft[section]}
        gone = [k for k in old if k not in new]
        added = [k for k in new if k not in old]
        same = [k for k in new if k in old]
        edited = [k for k in same if new[k] != old[k]]
        moved = [k for k in old if k in new] != same
        for n, what in ((len(added), "added"), (len(gone), "removed"), (len(edited), "changed")):
            if n:
                said.append(f"{n} {one if n == 1 else many} {what}")
        if moved:
            said.append(f"the order of the {many} changed")
        removed += [{"section": section, "key": k, "label": old[k].get("label", k)} for k in gone]
    if stored["final"] != draft["final"] or stored.get("time_limit_seconds") != draft.get(
        "time_limit_seconds"
    ):
        said.append("the final score changed")
    return said, removed
