"""The stored judge-screen layout of a rule set: element types, how each input is entered, controls.

The score-affecting part (:func:`scoring_part`: which input a type feeds, the values it assigns,
the flags that change linear / floating, the rules of controls) belongs to the rule-set version; the
rest is cosmetic. A rule set with no stored layout uses :func:`starter.starter` of its graph.
"""

from __future__ import annotations

import copy
import hashlib
import json

FORMAT = "rcj-judge-layout"
VERSION = 2


class LayoutFormatError(ValueError):
    """The stored layout is not one this code can read; the message is a plain sentence."""


def graph_hash(graph) -> str:
    from rescue.rules.graph import model as graph_model

    text = json.dumps(graph_model.canonical(graph), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def is_layout(data) -> bool:
    return isinstance(data, dict) and data.get("format") == FORMAT


def read(data) -> dict:
    """``data`` as a layout, or :class:`LayoutFormatError`. A higher version is refused, like the graph."""
    if not is_layout(data):
        raise LayoutFormatError("The judge screen is not in the layout format.")
    version = data.get("version")
    if not isinstance(version, int) or isinstance(version, bool) or version != VERSION:
        raise LayoutFormatError(
            f"The judge screen layout is version {version}; this site reads version {VERSION}."
        )
    for key, kind in (("element_types", list), ("inputs", dict), ("controls", dict)):
        if not isinstance(data.get(key, kind()), kind):
            raise LayoutFormatError(f"The judge screen layout's {key} are malformed.")
    if not all(
        isinstance(t, dict) and isinstance(t.get("id"), str) for t in data.get("element_types", [])
    ):
        raise LayoutFormatError("An element type of the judge screen layout has no id.")
    return canonical(data)


def canonical(layout: dict) -> dict:
    """A deep copy with every section present; element types keep list order, the rest is sorted
    by ``json.dumps(sort_keys=True)`` wherever it is hashed."""
    out = copy.deepcopy(layout)
    out.setdefault("format", FORMAT)
    out.setdefault("version", VERSION)
    out.setdefault("graph_hash", "")
    out["element_types"] = list(out.get("element_types") or [])
    for key in ("inputs", "controls", "pages"):
        out[key] = dict(out.get(key) or {})
    return out


def element_types(layout: dict) -> dict[str, dict]:
    return {t["id"]: t for t in layout["element_types"]}


def scoring_part(layout: dict) -> dict:
    """What of ``layout`` the evaluator reads; a change here is a new rule version."""
    types = [
        {
            **{k: t.get(k) for k in ("id", "scored_by", "flags", "store") if t.get(k) is not None},
            # What an attribute says to the judge's rows and the algorithms, not its label.
            "attributes": [
                {k: v for k, v in a.items() if k != "label"} for a in t.get("attributes") or []
            ],
        }
        for t in layout.get("element_types", [])
    ]
    controls = {
        cid: {
            "fills": c.get("fills"),  # a fill sets an input from the control: it changes scores
            "when": [
                {
                    "is": rule.get("is"),
                    "do": [a for a in rule.get("do", []) if a.get("op") != "advance"],
                }
                for rule in (c.get("when") or [])
            ],
        }
        for cid, c in (layout.get("controls") or {}).items()
    }
    return {"element_types": types, "controls": controls, "inputs": layout.get("inputs", {})}


def effective(graph: dict, stored, year: int | None = None) -> dict:
    """The layout in force: the stored one, or the starter of ``graph`` (for the rules of ``year``)
    when none is stored."""
    from rescue.rules.layout.starter import starter

    return read(stored) if stored else starter(graph, year=year)
