"""What the judge-screen controls do to the entries, derived from the control values of the log.

A control (``layout["controls"]``) is a tap that is not a graph input (Checkpoint reached). Its
rules ``{"is": value, "do": [{"op": "add", "input", "field"?, "n"} | {"op": "set", "input",
"field"?, "value"} | {"op": "advance"}]}`` apply while the control sits at ``is``; the log holds only
the values (``controls[id][row]``: ``True`` / ``False`` / unset), never the effect, so unsetting a
control (Undo) gives the judge's own entry back. *Advance* moves the screen and scores nothing.

For one entry (an input's number, or one field of one row of a list input) the effect is: the judge's
entry plus every *add* that applies (they sum), unless a *set* applies, which replaces the whole
thing (the later one in layout order wins), then clamped to the entry's limits. An *add* or *set* on
a list field applies to the row the control is on; on a count to the input as a whole.
:mod:`rescue.judge.values` reads each entry through :func:`resolve`. The browser has the same logic
in ``static/js/judge/controls.js`` (a parity fixture covers both).
"""

from __future__ import annotations

from rescue.judge.log import InvalidJudgeLog

#: key of an entry: (input id, row id or None, field key or None)
Key = tuple[str, str | None, str | None]


def derive(layout: dict, values: dict) -> dict[Key, dict]:
    """The effects of the control ``values`` (``{control id: {row id: bool | None}}``) by entry:
    ``{"add": total}`` and, when a rule sets it, ``"set": value``. :class:`InvalidJudgeLog` for a
    control the layout does not have."""
    controls = layout.get("controls") or {}
    if not values.keys() <= controls.keys():
        raise InvalidJudgeLog
    effects: dict[Key, dict] = {}
    for control_id, control in controls.items():  # layout order: a later set beats an earlier one
        for row, value in (values.get(control_id) or {}).items():
            if value is None:
                continue
            fills = control.get("fills")
            if fills:
                effects.setdefault((fills["input"], row, fills["field"]), {"add": 0})["set"] = value
            for rule in control.get("when") or []:
                if rule.get("is") != value:
                    continue
                for action in rule.get("do") or []:
                    if action.get("op") not in ("add", "set"):
                        continue
                    field = action.get("field")
                    slot = effects.setdefault(
                        (action["input"], row if field else None, field), {"add": 0}
                    )
                    if action["op"] == "add":
                        slot["add"] += action["n"]
                    else:
                        slot["set"] = action["value"]
    return effects


def resolve(effects: dict[Key, dict], key: Key, entered, low=None, high=None):
    """The value of the entry ``key`` the judge entered ``entered`` (a number, or a bool for a tick
    field a control fills), after the controls' rules, held within ``low`` .. ``high``."""
    slot = effects.get(key)
    if slot is None:
        return entered
    value = slot["set"] if "set" in slot else entered + slot["add"]
    if isinstance(value, bool):
        return value
    if low is not None:
        value = max(value, low)
    return min(value, high) if high is not None else value
