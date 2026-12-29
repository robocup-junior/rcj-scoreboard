"""The stored judge-screen layout of a rule set: how each input is entered, controls, pages.

The score-affecting part (:func:`scoring_part`: how each input is entered and the rules of controls)
belongs to the rule-set version; the rest is cosmetic. Element types are not part of a layout (spec
D60, D69): a type names the input it feeds (``link``) and lives in the map that uses it. A rule set
with no stored layout uses :func:`starter.starter` of its graph.
"""

from __future__ import annotations

import copy
import hashlib
import json

from django.utils.translation import gettext as _

FORMAT = "rcj-judge-layout"
VERSION = 2


class LayoutFormatError(ValueError):
    """The stored layout is not one this code can read; the message is a plain sentence."""


def graph_hash(graph) -> str:
    from core.rule_graph import model as graph_model

    text = json.dumps(graph_model.canonical(graph), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def is_layout(data) -> bool:
    return isinstance(data, dict) and data.get("format") == FORMAT


def read(data) -> dict:
    """``data`` as a layout, or :class:`LayoutFormatError`. A higher version is refused, like the graph."""
    if not is_layout(data):
        raise LayoutFormatError(_("The judge screen is not in the layout format."))
    version = data.get("version")
    if not isinstance(version, int) or isinstance(version, bool) or version != VERSION:
        raise LayoutFormatError(
            _("The judge screen layout is version %(version)s; this site reads version %(known)s.")
            % {"version": version, "known": VERSION}
        )
    for key, kind in (("inputs", dict), ("controls", dict)):
        if not isinstance(data.get(key, kind()), kind):
            raise LayoutFormatError(
                _("The judge screen layout's inputs are malformed.")
                if key == "inputs"
                else _("The judge screen layout's controls are malformed.")
            )
    return canonical(data)


def canonical(layout: dict) -> dict:
    """A deep copy with every section present (the element types of an older layout are dropped);
    hashed with ``json.dumps(sort_keys=True)``."""
    out = copy.deepcopy(layout)
    out.pop("element_types", None)
    out.setdefault("format", FORMAT)
    out.setdefault("version", VERSION)
    out.setdefault("graph_hash", "")
    for key in ("inputs", "controls", "pages"):
        out[key] = dict(out.get(key) or {})
    return out


def scoring_part(layout: dict) -> dict:
    """What of ``layout`` the evaluator reads; a change here is a new rule version."""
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
    return {"controls": controls, "inputs": layout.get("inputs", {})}


def effective(graph: dict, stored) -> dict:
    """The layout in force: the stored one, or the starter of ``graph`` when none is stored."""
    from rescue.rules.layout.starter import starter

    return read(stored) if stored else starter(graph)
