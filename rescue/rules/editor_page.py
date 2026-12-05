"""The rule-set editor's page: the tabs, cards and fields ``build`` hands to the template, and the
plain-language summary of each item. Every closed choice is a pick list of labels and every table
an editable list of rows; no key, JSON or syntax is shown (docs/DESIGN.md, "Template library
tab")."""

from __future__ import annotations

from contextvars import ContextVar

from core.web.widgets import PickGroup
from rescue.rules.editor import (
    ADD_LABELS,
    JUDGE_WORDS,
    JUDGES,
    RAW,
    ROUNDING,
    RUN_SOURCE,
    TABS,
    Reader,
    cond_rows,
    from_milli,
    lower,
    points_kind,
    source_value,
    sub,
    term_value,
    uses,
)
from rescue.rules.formula import describe
from rescue.rules.map_items import (
    WHERE,
    attribute_label,
    choice_attributes,
    number_attributes,
    source_type,
    type_by_key,
)

# --- words -------------------------------------------------------------------------------------------


def matches_text(el, definition) -> str:
    source = el["source"]
    if "map_items" in source:
        item_type = type_by_key(definition, source["map_items"])
        return f"{lower(item_type['label']) if item_type else 'a map item'} on the map"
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
        return f"each scored {lower(parent['label']) if parent else 'item'}"
    return "once per run"


def element_summary(el, definition) -> str:
    points = el["points"]
    names = {c["key"]: c["label"] for c in definition["counters"]}
    if isinstance(points, int):
        text = f"{points} points each" + (
            ", times the number on the tile" if el.get("times_map_count") else ""
        )
    elif "by_quantity" in points:
        text = ", ".join(f"{v} for {k}" for k, v in points["by_quantity"].items()) + " points"
    elif "by_attempt" in points:
        text = "Points by attempt: " + ", ".join(str(v) for v in points["by_attempt"])
    elif "per_tile_by_attempt" in points:
        text = (
            ", ".join(str(v) for v in points["per_tile_by_attempt"])
            + f" points per tile, by {lower(names.get(points['attempt_counter'], 'attempt'))}"
        )
    elif "by_attribute" in points:
        low, high = min(points["table"].values()), max(points["table"].values())
        by = " and ".join(lower(attribute_label(definition, a)) for a in points["by_attribute"])
        text = f"{low} to {high} points, by {by}"
    else:
        text = "The number the judge types"
    if el.get("judge") == "choice":
        text = "One of: " + ", ".join(f"{c['label']} {c['points']}" for c in el["choices"])
    limits = []
    if el.get("max_total") is not None:
        limits.append(f"at most {el['max_total']} in a run")
    if isinstance(el.get("max_per_instance"), int):
        limits.append(f"at most {el['max_per_instance']} each")
    return text + (" · " + ", ".join(limits) if limits else "")


def bonus_summary(bonus, definition) -> str:
    names = {e["key"]: e["label"] for e in definition["elements"]}
    names.update({c["key"]: c["label"] for c in definition["counters"]})
    pieces = [(bonus["constant"], str(abs(bonus["constant"])))] if bonus.get("constant") else []
    for t in bonus.get("terms", []):
        name = names.get(t.get("count") or t.get("element_points") or t.get("counter"), "an item")
        times = t.get("times", 1)
        body = f"points of {name}" if "element_points" in t else name
        pieces.append((times, body if abs(times) == 1 else f"{abs(times)} per {body}"))
    text = ""
    for n, (sign, body) in enumerate(pieces):
        text += (
            ("-" if sign < 0 else "") + body if n == 0 else (" - " if sign < 0 else " + ") + body
        )
    return text or "Nothing added yet"


def multiplier_summary(mult) -> str:
    if "constant_milli" in mult["source"]:
        return f"Multiplies the score by {from_milli(mult['source']['constant_milli'])}"
    return f"Multiplies by {from_milli(mult['per_occurrence']['factor_milli'])} for each entry that counts"


def counter_scope_text(counter) -> str:
    return "counted per section" if counter["scope"] == "section" else "counted for the whole run"


# --- the page ----------------------------------------------------------------------------------------

_TYPED: ContextVar[dict | None] = ContextVar("rule_editor_typed", default=None)
SPARE_ROWS = 3  # blank table rows after the saved ones; "Add a row" shows the next one


class Ctx:
    """What the card builders share: the draft, the league and the choices they offer."""

    def __init__(self, draft, league_type, counts):
        self.d, self.league, self.counts = draft, league_type, counts or {}
        self.counter_choices = [(c["key"], c["label"]) for c in draft["counters"]]
        self.number_inputs = [
            (i["key"], i["label"]) for i in draft["inputs"] if i["kind"] == "number"
        ]


def _field(prefix, name, label, kind, value="", *, choices=(), help="", show=None):
    return {
        "name": f"{prefix}{name}", "id": f"{prefix}{name}", "label": label, "kind": kind,
        "value": value, "choices": list(choices), "help": help, "error": "",
        "show": {"name": f"{prefix}{show[0]}", "values": ",".join(show[1])} if show else None,
    }  # fmt: skip


def _rows(prefix, base, label, cols, saved, *, show=None, help="", add="Add a row", noun="row"):
    """An editable table. One line per saved row and ``SPARE_ROWS`` blank ones (the script shows
    them one by one); ``cols`` are ``{"name", "label", "kind", "choices", "row_show"}``; a column
    with ``row_show=(other column, value prefix)`` only shows while that column's pick starts so."""
    typed = _TYPED.get()
    if typed is not None:  # a card with a problem shows what was typed in its tables
        found = Reader(typed).rows(base, [c["name"] for c in cols])
        saved = found if found else saved
    rows = []
    for i, values in enumerate([*saved, *[[""] * len(cols)] * SPARE_ROWS]):
        cells = []
        for col, value in zip(cols, values, strict=False):
            cell_show = None
            if col.get("row_show"):
                cell_show = {
                    "name": f"{prefix}{base}_{i}_{col['row_show'][0]}",
                    "prefix": col["row_show"][1],
                }
            cells.append(
                {
                    **col,
                    "name": f"{prefix}{base}_{i}_{col['name']}",
                    "id": f"{prefix}{base}_{i}_{col['name']}",
                    "value": value,
                    "show": cell_show,
                }
            )
        rows.append({"cells": cells, "spare": i >= len(saved)})
    field = _field(prefix, base, label, "rows", help=help, show=show)
    return {**field, "rows": rows, "cols": cols, "add": add, "noun": noun}


def _cond_cols(d, *, parent):
    kinds = []
    if parent:
        kinds.append(("parent_achieved", "The item it belongs to counted"))
    kinds.append(("total_positive", "The score so far is above 0"))
    kinds += [
        (f"input:{i['key']}", f"{i['label']} is on") for i in d["inputs"] if i["kind"] == "check"
    ]
    kinds += [(f"counter:{c['key']}", f"{c['label']} is at least") for c in d["counters"]]
    return [
        {"name": "kind", "label": "Only if", "kind": "pick", "choices": kinds},
        {"name": "n", "label": "At least", "kind": "number", "row_show": ("kind", "counter:")},
    ]


def cond_words(cond, d) -> str:
    """A condition the form has no field for, in words."""
    inputs = {i["key"]: i["label"] for i in d["inputs"]}
    counters = {c["key"]: c["label"] for c in d["counters"]}
    if "any" in cond:
        return "Any of: " + ", or ".join(cond_words(c, d) for c in cond["any"])
    if "input" in cond:
        return f"{inputs.get(cond['input'], 'An input')} is on"
    if cond == {"total_positive": True}:
        return "The score so far is above 0"
    if cond == {"parent_achieved": True}:
        return "The item it belongs to counted"
    if "counter_at_least" in cond:
        arg = cond["counter_at_least"]
        name = counters.get(arg.get("of"), "A count")
        return (
            f"{name} is at least {arg['value']}"
            if "value" in arg
            else f"{name} reaches the number on the map"
        )
    return "A condition set by the library rules"


def _conds_field(prefix, d, conds, label="", *, parent=False):
    cols = _cond_cols(d, parent=parent)
    field = _rows(
        prefix,
        "cond",
        label,
        cols,
        [list(r) for r in cond_rows(conds)],
        add="Add a condition",
        noun="condition",
    )
    for row, (kind, _n) in zip(field["rows"], cond_rows(conds), strict=False):
        if kind.startswith("keep:"):  # this row's list offers the condition it stands for
            cell = row["cells"][0]
            cell["choices"] = [*cell["choices"], (kind, cond_words(conds[int(kind[5:])], d))]
    return field


def element_card(ctx, el, i, v):
    prefix, d, league = f"elements-{i}-", ctx.d, ctx.league
    kind, pts = points_kind(el["points"]), el["points"]
    sources = [(f"map_items:{t['key']}", f"{t['label']} on the map") for t in d["map_items"]]
    if any(t["key"] == "checkpoint" for t in d["map_items"]):
        sources += [
            ("sections:checkpoints", "The stretches between checkpoints"),
            ("sections:last", "The stretch after the last checkpoint"),
        ]
    sources.append(RUN_SOURCE)
    sources += [
        (f"children_of:{e['key']}", f"Belongs to: {e['label']}")
        for e in d["elements"]
        if e["key"] != el["key"] and e["source"].get("map_items")
    ]
    current = source_value(el["source"])
    if current not in [s[0] for s in sources]:
        sources.append((current, matches_text(el, d).capitalize()))
    kinds = [
        ("fixed", "A fixed number of points"),
        ("by_quantity", "A table by how many"),
        ("by_attempt", "A list by attempt"),
    ]
    if league == "line" or kind == "per_tile_by_attempt":
        kinds.append(("per_tile_by_attempt", "A list per tile, by attempt"))
    item_type = source_type(d, el["source"])
    cats = choice_attributes(item_type)
    if cats or kind == "by_attribute":
        kinds.append(("by_attribute", "A table by category"))
    if ctx.number_inputs or kind == "from_input":
        kinds.append(("from_input", "A number the judge types"))
    names = list(pts["by_attribute"]) if kind == "by_attribute" else [a["key"] for a in cats]
    by_key = {a["key"]: a for a in item_type.get("attributes", [])} if item_type else {}
    cat_cols = [
        {
            "name": slot,
            "label": attribute_label(d, a),
            "kind": "pick",
            "choices": [(x["key"], x["label"]) for x in by_key.get(a, {}).get("values", [])],
        }
        for slot, a in zip("abc", names, strict=False)
    ] + [{"name": "v", "label": "Points", "kind": "number"}]
    cat_rows = (
        [[*key.split("|"), str(x)] for key, x in pts["table"].items()]
        if kind == "by_attribute"
        else []
    )
    mul = el.get("multiply_by_attribute")
    mul_choices = [
        (PickGroup(a["label"]), [(f"{a['key']}|{x['key']}", x["label"]) for x in a["values"]])
        for a in cats
    ]
    mul_rows = (
        [[f"{mul['attribute']}|{k}", from_milli(x)] for k, x in mul["table"].items()] if mul else []
    )
    judge = v("judge", el.get("judge", "check"))
    choice_rows = [[c["label"], str(c["points"])] for c in el.get("choices", [])]
    max_per = el.get("max_per_instance")
    pk = v("points_kind", kind)
    what = [
        _field(prefix, "label", "Name", "text", v("label", el["label"])),
        _field(
            prefix, "group", "Group on the judge screen", "text", v("group", el.get("group", ""))
        ),
        _field(prefix, "source", "Comes from", "pick", v("source", current), choices=sources),
        _field(prefix, "judge", "The judge records", "pick", judge, choices=JUDGES),
        _rows(
            prefix,
            "choice",
            "Choices",
            [
                {"name": "label", "label": "Choice", "kind": "text"},
                {"name": "points", "label": "Points", "kind": "number"},
            ],
            choice_rows,
            show=("judge", ["choice"]),
            add="Add a choice",
        ),
        _field(
            prefix,
            "times_map_count",
            "Multiply the points by the number shown on the map tile",
            "check",
            v("times_map_count", el.get("times_map_count", False)),
        ),
    ]
    if el["source"] == {"map_items": "ramp"}:
        what.append(
            _field(
                prefix,
                "count_unit",
                "Count one ramp for each run of ramp tiles",
                "check",
                v("count_unit", el.get("count_unit") == "consecutive_run"),
            )
        )
    point_fields = [
        _field(prefix, "points_kind", "Points", "pick", pk, choices=kinds),
        _field(
            prefix,
            "points_fixed",
            "Points each",
            "number",
            v("points_fixed", pts if kind == "fixed" else 0),
            show=("points_kind", ["fixed"]),
        ),
        _rows(
            prefix,
            "qty",
            "Points by how many",
            [
                {"name": "k", "label": "How many", "kind": "number"},
                {"name": "v", "label": "Points", "kind": "number"},
            ],
            [[k, str(x)] for k, x in pts["by_quantity"].items()] if kind == "by_quantity" else [],
            show=("points_kind", ["by_quantity"]),
            help="Start at 1 and go up without gaps. More than the last row counts as the last row.",
        ),
        _rows(
            prefix,
            "att",
            "Points by attempt",
            [{"name": "v", "label": "Points", "kind": "number"}],
            [[str(x)] for x in pts["by_attempt"]] if kind == "by_attempt" else [],
            show=("points_kind", ["by_attempt"]),
            help="First attempt first. The last row also counts for every later attempt.",
        ),
        _field(
            prefix,
            "points_counter",
            "Attempts are counted by",
            "pick",
            v(
                "points_counter",
                pts.get("attempt_counter", "") if kind == "per_tile_by_attempt" else "",
            ),
            choices=ctx.counter_choices,
            show=("points_kind", ["per_tile_by_attempt"]),
        ),
        _rows(
            prefix,
            "tile",
            "Points per tile",
            [{"name": "v", "label": "Points", "kind": "number"}],
            [[str(x)] for x in pts["per_tile_by_attempt"]] if kind == "per_tile_by_attempt" else [],
            show=("points_kind", ["per_tile_by_attempt"]),
            help="The first row is for no attempt counted yet. The last row also counts for every later attempt.",
        ),
        _rows(
            prefix,
            "cat",
            "Points by category",
            cat_cols,
            cat_rows,
            show=("points_kind", ["by_attribute"]),
            add="Add a category",
        ),
        _field(
            prefix,
            "points_input",
            "The number comes from",
            "pick",
            v("points_input", pts.get("from_input", "") if kind == "from_input" else ""),
            choices=ctx.number_inputs,
            show=("points_kind", ["from_input"]),
        ),
    ]
    if mul_choices:
        point_fields.append(
            _rows(
                prefix,
                "mul",
                "Scale the points by category",
                [
                    {"name": "cat", "label": "Category", "kind": "pick", "choices": mul_choices},
                    {"name": "factor", "label": "Times", "kind": "text"},
                ],
                mul_rows,
                add="Add a factor",
                help="For example 1.5 times on floating tiles.",
            )
        )
    limits = [
        _field(
            prefix,
            "max_per",
            "At most per item",
            "number",
            v("max_per", max_per if isinstance(max_per, int) else ""),
        )
    ]
    limit_by = number_attributes(item_type)
    if limit_by:
        limits.append(
            _field(
                prefix,
                "max_attr",
                "Or at most as many as",
                "pick",
                v("max_attr", max_per["by_attribute"] if isinstance(max_per, dict) else ""),
                choices=[
                    ("", "No limit from an attribute"),
                    *((a["key"], a["label"]) for a in limit_by),
                ],
                help="Takes the number each item carries, such as the rescue kits a victim allows.",
            )
        )
    limits.append(
        _field(
            prefix,
            "max_total",
            "At most in the whole run",
            "number",
            v("max_total", "" if el.get("max_total") is None else el["max_total"]),
        )
    )
    groups = [
        ("What it counts", what),
        ("Points", point_fields),
        ("Limits", limits),
        ("Only counts if", [_conds_field(prefix, d, el.get("requires", []), parent=True)]),
    ]
    if "children_of" in el["source"]:
        return groups, element_summary(el, d), child_note(el, d, item_type)
    how = (
        "The judge types the number"
        if kind == "from_input"
        else JUDGE_WORDS.get(el.get("judge", "check"), "")
    )
    seen = f" · {ctx.counts[el['key']]}" if el["key"] in ctx.counts else ""
    return groups, element_summary(el, d), f"Matches {matches_text(el, d)}{seen} · {how}"


def child_note(el, d, item_type) -> str:
    """A judge-only thing (a rescue kit) is not on the map: the judge records it for each scored
    item of its parent."""
    parent = next(e for e in d["elements"] if e["key"] == el["source"]["children_of"])
    what = {
        "count": f"{el['label']}, how many",
        "check": f"{el['label']}, ticked",
        "visits": f"{el['label']}, which visit",
        "choice": f"{el['label']}, one of the choices",
    }.get(el.get("judge", "check"), el["label"])
    text = f"Recorded by the judge for each scored {lower(parent['label'])}: {what}"
    per = el.get("max_per_instance")
    if isinstance(per, dict):
        text += f", at most as many as its {lower(attribute_label(d, per['by_attribute']))}"
    if el.get("max_total") is not None:
        text += f", at most {el['max_total']} in a run"
    return text


def bonus_card(ctx, b, i, v):
    prefix, d = f"bonuses-{i}-", ctx.d
    what = [(f"count:{e['key']}", f"How many: {e['label']}") for e in d["elements"]]
    what += [
        (f"first:{e['key']}", f"How many, first visit only: {e['label']}")
        for e in d["elements"]
        if e.get("judge") == "visits"
    ]
    what += [(f"points:{e['key']}", f"Points of: {e['label']}") for e in d["elements"]]
    what += [(f"counter:{c['key']}", f"Count: {c['label']}") for c in d["counters"]]
    saved = [[term_value(t), str(t.get("times", 1))] for t in b.get("terms", [])]
    groups = [
        ("The bonus", [
            _field(prefix, "label", "Name", "text", v("label", b["label"])),
            _field(prefix, "constant", "Fixed part", "number", v("constant", b.get("constant", 0))),
            _rows(prefix, "term", "Plus", [{"name": "what", "label": "Adds", "kind": "pick", "choices": what}, {"name": "times", "label": "Times", "kind": "number"}], saved, add="Add a part", help="Use a negative number to take points off."),
        ]),
        ("Limits", [
            _field(prefix, "min", "Lowest value", "number", v("min", "" if b.get("min") is None else b["min"])),
            _field(prefix, "max", "Highest value", "number", v("max", "" if b.get("max") is None else b["max"])),
        ]),
        ("Only counts if", [_conds_field(prefix, d, b.get("when", []))]),
    ]  # fmt: skip
    return groups, bonus_summary(b, d), ""


def multiplier_card(ctx, m, i, v):
    prefix, d = f"multipliers-{i}-", ctx.d
    if "constant_milli" in m["source"]:
        groups = [
            ("The multiplier", [
                _field(prefix, "label", "Name", "text", v("label", m["label"])),
                _field(prefix, "factor", "Multiply the score by", "text", v("factor", from_milli(m["source"]["constant_milli"])), help="For example 1.1."),
            ]),
            ("Only counts if", [_conds_field(prefix, d, m.get("when", []))]),
        ]  # fmt: skip
        return groups, multiplier_summary(m), ""
    po = m["per_occurrence"]
    fields = [
        _field(prefix, "label", "Name", "text", v("label", m["label"])),
        _field(
            prefix,
            "factor",
            "Factor for each entry that counts",
            "text",
            v("factor", from_milli(po["factor_milli"])),
            help="For example 1.4.",
        ),
        _field(
            prefix,
            "floor",
            "Never lower than",
            "text",
            v("floor", from_milli(po.get("floor_milli", 0))),
        ),
    ]
    if "minus_per_counter" in po:
        less = from_milli(po["minus_per_counter"]["milli"])
        fields.append(
            _field(prefix, "minus", "Less for each count in its section", "text", v("minus", less))
        )
    return [("The multiplier", fields)], multiplier_summary(m), ""


def map_item_card(ctx, item, i, v):
    prefix, d = f"map_items-{i}-", ctx.d
    rows = []
    for attr in item["attributes"]:
        for value in attr.get("values") or [{"label": ""}]:
            rows.append(
                [attr["label"], value["label"], attr["set_by"], attr["key"], value.get("key", "")]
            )
    groups = [
        (
            "The map item",
            [
                _field(prefix, "label", "Name", "text", v("label", item["label"])),
                _field(
                    prefix,
                    "where",
                    "Where it sits",
                    "pick",
                    v("where", item["where"]),
                    choices=list(WHERE.items()),
                ),
                _field(
                    prefix,
                    "repeats",
                    "A tile can hold several of them",
                    "check",
                    v("repeats", item["repeats"]),
                ),
            ],
        ),
        (
            "What each one has",
            [
                _rows(
                    prefix,
                    "attr",
                    "",
                    [
                        {"name": "name", "label": "Attribute", "kind": "text"},
                        {"name": "value", "label": "Value", "kind": "text"},
                        {
                            "name": "set_by",
                            "label": "Set by",
                            "kind": "pick",
                            "choices": [("map", "The map"), ("judge", "The judge")],
                        },
                        {"name": "akey", "label": "", "kind": "hidden"},
                        {"name": "vkey", "label": "", "kind": "hidden"},
                    ],
                    rows,
                    add="Add an attribute value",
                    noun="attribute value",
                    help="One row per value of a choice, such as a victim's type. Leave Value empty for a number. An attribute the judge sets, such as a linear or floating tile, is recorded on the judge screen.",
                )
            ],
        ),
    ]
    users = [e["label"] for e in d["elements"] if e["source"] == {"map_items": item["key"]}]
    summary = f"{WHERE[item['where']]}" + (", several per tile" if item["repeats"] else "")
    note = f"Scored by: {', '.join(users)}" if users else "No scoring element uses it yet."
    return groups, summary, note


def deduction_card(ctx, ded, i, v):
    prefix = f"deductions-{i}-"
    groups = [
        ("The deduction", [
            _field(prefix, "label", "Name", "text", v("label", ded.get("label", ded["key"]))),
            _field(prefix, "counter", "Taken for each count of", "pick", v("counter", ded["counter"]), choices=ctx.counter_choices),
            _field(prefix, "points", "Points for each", "number", v("points", ded["points"]), help="Use a negative number to take points off."),
        ])
    ]  # fmt: skip
    name = dict(ctx.counter_choices).get(ded["counter"], "count")
    return groups, f"{name}: {ded['points']} points each", ""


def counter_card(ctx, c, i, v):
    prefix = f"counters-{i}-"
    groups = [
        ("The counter", [
            _field(prefix, "label", "Name", "text", v("label", c["label"])),
            _field(prefix, "scope", "Counted", "pick", v("scope", c["scope"]), choices=[("run", "For the whole run"), ("section", "Per section")]),
            _field(prefix, "min", "Lowest value", "number", v("min", c.get("min", 0))),
        ])
    ]  # fmt: skip
    users = uses(ctx.d, "counters", c["key"])
    return (
        groups,
        f"Used by {', '.join(users) if users else 'nothing yet'} · {counter_scope_text(c)}",
        "",
    )


def input_card(ctx, item, i, v):
    prefix = f"inputs-{i}-"
    groups = [
        ("The input", [
            _field(prefix, "label", "Name", "text", v("label", item["label"])),
            _field(prefix, "kind", "The judge gives", "pick", v("kind", item["kind"]), choices=[("check", "A tick"), ("number", "A number")]),
            _field(prefix, "min", "Lowest value", "number", v("min", "" if item.get("min") is None else item["min"]), show=("kind", ["number"])),
            _field(prefix, "max", "Highest value", "number", v("max", "" if item.get("max") is None else item["max"]), show=("kind", ["number"])),
        ])
    ]  # fmt: skip
    users = uses(ctx.d, "inputs", item["key"])
    return groups, f"Used by {', '.join(users) if users else 'nothing yet'}", ""


CARD_BUILDERS = {
    "elements": element_card, "bonuses": bonus_card, "multipliers": multiplier_card,
    "deductions": deduction_card,
    "map_items": map_item_card, "counters": counter_card, "inputs": input_card,
}  # fmt: skip


def final_groups(definition, v):
    prefix, final = "final-0-", definition["final"]
    return [
        ("", [
            _field(prefix, "rounding", "Rounding", "pick", v("rounding", final["rounding"]), choices=ROUNDING),
            _field(prefix, "raw_score", "The raw score shown with a run is", "pick", v("raw_score", final["raw_score"]), choices=RAW),
            _field(prefix, "min", "Lowest possible score", "number", v("min", "" if final["min"] is None else final["min"]), help="Applied after the deductions. 0 means the score is never below 0."),
            _field(prefix, "max", "Highest possible score", "number", v("max", "" if final["max"] is None else final["max"])),
            _field(prefix, "time_limit", "Time limit in seconds", "number", v("time_limit", "" if definition.get("time_limit_seconds") is None else definition["time_limit_seconds"])),
        ])
    ]  # fmt: skip


def final_summary(definition) -> str:
    final = definition["final"]
    parts = ["Rounded to whole points" if final["rounding"] == "half_up" else "Not rounded"]
    if final["min"] is not None:
        parts.append(
            "Never below 0" if final["min"] == 0 else f"Lowest possible score {final['min']}"
        )
    if final["max"] is not None:
        parts.append(f"Highest possible score {final['max']}")
    return " · ".join(parts)


def _values(data, prefix, shown):
    """``v(name, default)`` of a card: what was typed when the card is ``shown`` (it had a
    problem), else the draft's own value."""
    if not shown:
        return lambda name, default: default
    typed = sub(data, prefix)
    return lambda name, default: typed.get(name, default)


def _mark(groups, errors):
    for _title, fields in groups:
        for field in fields:
            field["error"] = errors.get(field["name"].split("-", 2)[2], "")


def build(draft, league_type, *, data=None, errors=None, focus=None, counts=None, tried=None):
    """The page's tabs: ``[{key, label, intro, n_problems, sections: [{key, title, add_label,
    cards: [...]}], card: final's}]``. ``errors``: ``{(section, index): {field: sentence}}`` for
    cards with a problem; ``focus``: ``(section, index)`` to open; ``tried``: Try it's result."""
    data, errors = data or {}, errors or {}
    ctx = Ctx(draft, league_type, counts)
    tabs = []
    for key, label, section_keys, intro in TABS:
        sections, n_problems, final = [], 0, None
        for section in section_keys:
            cards = []
            for i, item in enumerate(draft[section]):
                errs = errors.get((section, i), {})
                v = _values(data, f"{section}-{i}-", bool(errs))
                token = _TYPED.set(sub(data, f"{section}-{i}-") if errs else None)
                try:
                    groups, summary, note = CARD_BUILDERS[section](ctx, item, i, v)
                finally:
                    _TYPED.reset(token)
                _mark(groups, errs)
                n_problems += bool(errs)
                if item.get("counts", True) is False:
                    summary += " \u00b7 not counted in the Final score"
                cards.append({
                    "id": f"{section}-{i}", "section": section, "index": i, "title": item.get("label", item["key"]),
                    "summary": summary, "note": note, "groups": [{"title": t, "fields": fs} for t, fs in groups],
                    "problem": errs.get("_card", ""), "has_problem": bool(errs),
                    "closed": not (errs or focus == (section, i)),
                    "focus": focus == (section, i),
                    "first": i == 0, "last": i == len(draft[section]) - 1,
                })  # fmt: skip
            sections.append(
                {
                    "key": section,
                    "title": {"counters": "Counters", "inputs": "Inputs"}.get(section, ""),
                    "cards": cards,
                    "add_label": ADD_LABELS[section],
                }
            )
        if key == "final":
            errs = errors.get(("final", 0), {})
            groups = final_groups(draft, _values(data, "final-0-", bool(errs)))
            _mark(groups, errs)
            n_problems += bool(errs)
            formula = describe(draft, sub(data, "final-0-") if errs else None)
            for step in formula["steps"]:
                for item in step["items"]:
                    item["error"] = errs.get(item["name"], "")
            final = {
                "formula": formula,
                "groups": [{"title": t, "fields": fs} for t, fs in groups],
                "problem": errs.get("_card", ""),
                "summary": final_summary(draft),
            }
        tabs.append(
            {
                "key": key,
                "label": label,
                "intro": intro,
                "sections": sections,
                "final": final,
                "n_problems": n_problems,
            }
        )
    return {"tabs": tabs}
