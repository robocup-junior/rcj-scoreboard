"""What the judge-screen controls and score rules do to the entries, derived from the answers of the log.

Two sources of effects, applied together:

* ``layout["score_rules"]`` (spec D108, the score actions of the screen's flows; shape in
  :mod:`rescue.rules.layout.score_rules`): ``{"if": EXPR, "op": "add" | "set" | "at_least", "input",
  "field"?, "n" | "value", "scope": "stretch" | "tile" | "run"}``. A rule is tried on every *row* of its
  scope (a stretch of the map's route, a tile the judge entered rows or answers for, the run) and
  scores there when ``if`` holds. An answer is read at the row of its question's ``per`` (a round
  question at the stretch, a tile question at the tile, a run question at ``run``); a question of
  another scope than the row has no answer there. Facts come from the :class:`FlowContext`.
* the legacy ``layout["controls"][id]["when"]``: ``{"is": value, "do": [{"op": "add", "input",
  "field"?, "n"} | {"op": "set" | "at_least", "input", "field"?, "value"} | {"op": "advance"}]}`` apply
  while the control sits at ``is`` (old rule sets). *Advance* scores nothing, in either. A rule
  with ``"mirror": true`` is the copy of a score rule that :func:`rescue.judge.flow_rules.mirror_when`
  keeps for the code before score rules; it is skipped here, the score rule counts.

The log holds only the answers (``controls[id][row]``: ``True`` / ``False`` / unset), never the
effect, so unsetting one (Undo) gives the judge's own entry back.

For one entry (an input's number, or one field of one row of a list input) the effect is, in this order:
the judge's entry plus every *add* that applies (they sum); raised to the highest *at_least* that
applies; unless a *set* applies, which replaces the whole thing (the later one wins: controls first,
then score rules, each in layout order); then clamped to the entry's limits. An *add* or *set* on
a list field applies to the row the rule is on; on a count to the input as a whole (a tile rule on a
count counts once per tile it holds on). A tile rule on a list field applies to the rows on that tile
(:func:`resolve` ``tile=``).
:mod:`rescue.judge.values` reads each entry through :func:`resolve`. The browser shows the same
numbers (display only) in ``static/js/judge/model.js`` and ``flow_eval.js``; both are held to
``rescue/tests/fixtures/judge_controls.json``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import NamedTuple

from rescue.judge.log import InvalidJudgeLog

#: key of an entry: (input id, row id or None, field key or None)
Key = tuple[str, str | None, str | None]


class Round(NamedTuple):
    """A stretch row of a Line run: its id and whether it holds the evacuation zone."""

    id: str
    zone: bool = False


@dataclass
class FlowContext:
    """The facts a score rule reads that are not answers, built by the caller from the run:

    * ``rounds``: the stretches of the run's map in order (Line); the last one is the last stretch,
      the position (from 1) is its round number.
    * ``victims``: the victims the map holds (Line live + dead, Maze placed victims).
    * ``tiles``: ``{tile id: {"kind": normal | blue | black, "linear": linear | floating}}`` (Maze).
    * ``entered``: the tile ids the judge entered rows for; with the tiles of the tile questions
      answered they are the rows of a ``tile`` scope.
    * ``clock_running``, ``time_left``: whether the clock runs, the seconds left (None: not known).
    * ``round``: the competition round of the run (:func:`round_number`), read in a run or tile row;
      a stretch row's round number is its place in ``rounds``.
    * ``time_left``: :func:`time_left` of the clock's Time input.
    """

    rounds: tuple[Round, ...] = ()
    victims: int = 0
    tiles: dict[str, dict[str, str]] = field(default_factory=dict)
    entered: tuple[str, ...] = ()
    clock_running: bool = False
    time_left: int | None = None
    round: int = 1


def round_number(name: str) -> int:
    """The competition round of a run from its round's name: the first number in it ("Round 2" is
    2, "R10 final" 10); 1 for a run without a round, a name with no number, or 0. The browser reads
    it the same way (``flow_eval.js`` ``roundNo``)."""
    found = re.search(r"\d+", name or "")
    return int(found.group()) or 1 if found else 1


def time_left(limit: int | None, seconds: int | None) -> int | None:
    """The seconds left of the run: the limit less the recorded time (the whole limit until the run
    ends, never below 0); None when the Time input has no limit."""
    return None if limit is None else max(limit - (seconds or 0), 0)


class _Row(NamedTuple):
    scope: str
    round_id: str | None = None
    tile: str | None = None
    number: int = 1
    zone: bool = False
    last: bool = False


def _yes(value: bool) -> str:
    return "yes" if value else "no"


def _read(src: dict, row: _Row, context: FlowContext, controls: dict, values: dict):
    """The value of a source at ``row``: "yes" / "no" / a word / a number, None when it has none."""
    ((group, name),) = src.items()
    if group == "answer":
        per = (controls.get(name) or {}).get("per")
        at = row.round_id if per == "round" else row.tile if per == "tile" else "run"
        answer = (values.get(name) or {}).get(at) if at is not None else None
        return None if answer is None else _yes(answer)
    stretch = row.scope == "stretch"
    match name:
        case "zone":
            return _yes(row.zone) if stretch else None
        case "last":
            return _yes(row.last) if stretch else None
        case "has_zone":
            return _yes(any(r.zone for r in context.rounds))
        case "victims":
            return context.victims
        case "kind" | "linear":
            return (context.tiles.get(row.tile) or {}).get(name) if row.tile is not None else None
        case "clock":
            return _yes(context.clock_running)
        case "left":
            return context.time_left
        case _:  # round
            return row.number


def evaluate(expr: dict, read) -> bool:
    """Whether ``expr`` (see :mod:`rescue.rules.layout.score_rules`) holds, ``read(source)`` giving
    each source's value. A source without a value makes ``is``, ``isnot`` and ``cmp`` false."""
    if "is" in expr:
        value = read(expr["is"])
        return value is not None and value == expr["value"]
    if "isnot" in expr:
        value = read(expr["isnot"])
        return value is not None and value != expr["value"]
    if "cmp" in expr:
        value = read(expr["cmp"])
        if not isinstance(value, int):
            return False
        n = expr["n"]
        return {"<": value < n, "≤": value <= n, "=": value == n, "≥": value >= n, ">": value > n}[
            expr["op"]
        ]
    if "all" in expr:
        return all(evaluate(e, read) for e in expr["all"])
    if "any" in expr:
        return any(evaluate(e, read) for e in expr["any"])
    return not evaluate(expr["not"], read)


def _rows(scope: str, context: FlowContext, controls: dict, values: dict) -> list[_Row]:
    if scope == "run":
        return [_Row("run", number=context.round)]
    if scope == "stretch":
        last = len(context.rounds) - 1
        return [
            _Row("stretch", round_id=r.id, number=i + 1, zone=r.zone, last=i == last)
            for i, r in enumerate(context.rounds)
        ]
    answered = (
        row
        for cid, control in controls.items()
        if control.get("per") == "tile"
        for row, answer in (values.get(cid) or {}).items()
        if answer is not None
    )
    return [
        _Row("tile", tile=t, number=context.round)
        for t in dict.fromkeys((*context.entered, *answered))
    ]


def _apply(effects: dict, key: Key, op: str, number: int) -> None:
    slot = effects.setdefault(key, {"add": 0})
    if op == "add":
        slot["add"] += number
    elif op == "at_least":
        slot["at_least"] = max(slot.get("at_least", number), number)
    else:
        slot["set"] = number


def derive(layout: dict, values: dict, context: FlowContext | None = None) -> dict[Key, dict]:
    """The effects of the answers ``values`` (``{control id: {row id: bool | None}}``) by entry:
    ``{"add": total}``, ``"at_least": value`` when a rule raises it and ``"set": value`` when a rule
    sets it. ``context``: the facts the layout's score rules read (none: an empty run).
    A score rule of the ``tile`` scope on a list field is under ``(input, tile id, field)``, read
    through :func:`resolve` ``tile=``. :class:`InvalidJudgeLog` for a control the layout does not have."""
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
                if rule.get("mirror") or rule.get("is") != value:
                    continue  # a mirror is a score rule's copy for older code: counted once, there
                for action in rule.get("do") or []:
                    if action.get("op") not in ("add", "set", "at_least"):
                        continue
                    field = action.get("field")
                    key = (action["input"], row if field else None, field)
                    _apply(
                        effects,
                        key,
                        action["op"],
                        action["n" if action["op"] == "add" else "value"],
                    )
    rules = layout.get("score_rules") or []
    if rules:
        context = context or FlowContext()
        rows = {
            scope: _rows(scope, context, controls, values) for scope in {r["scope"] for r in rules}
        }
        for rule in rules:  # layout order: a later set beats an earlier one
            op, field = rule["op"], rule.get("field")
            for row in rows[rule["scope"]]:
                if not evaluate(
                    rule["if"], lambda src, row=row: _read(src, row, context, controls, values)
                ):
                    continue
                at = row.round_id if row.scope == "stretch" else row.tile
                key = (rule["input"], at if field else None, field)
                _apply(effects, key, op, rule["n" if op == "add" else "value"])
    return effects


def _slot_for(effects: dict[Key, dict], key: Key, tile: str | None) -> dict | None:
    """The effect on ``key``: its own, joined with the one a tile rule put on the tile's rows."""
    own = effects.get(key)
    on_tile = effects.get((key[0], tile, key[2])) if tile is not None and key[2] else None
    if on_tile is None or own is None:
        return on_tile or own
    joined = {"add": own["add"] + on_tile["add"]}
    if "at_least" in own or "at_least" in on_tile:
        joined["at_least"] = max(
            own.get("at_least", on_tile.get("at_least")),
            on_tile.get("at_least", own.get("at_least")),
        )
    if "set" in own or "set" in on_tile:
        joined["set"] = on_tile["set"] if "set" in on_tile else own["set"]
    return joined


def resolve(effects: dict[Key, dict], key: Key, entered, low=None, high=None, tile=None):
    """The value of the entry ``key`` the judge entered ``entered`` (a number, or a bool for a tick
    field a control fills), after the rules, held within ``low`` .. ``high``. ``tile``: the tile
    the entry's row is on (the rules of the ``tile`` scope reach it)."""
    slot = _slot_for(effects, key, tile)
    if slot is None:
        return entered
    if "set" in slot:
        value = slot["set"]
    else:
        value = entered + slot["add"]
        if "at_least" in slot and not isinstance(value, bool):
            value = max(value, slot["at_least"])
    if isinstance(value, bool):
        return value
    if low is not None:
        value = max(value, low)
    return min(value, high) if high is not None else value
