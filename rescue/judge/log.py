"""The judge log, version 2: what a judge entered, never what it scores.

``{"v": 2, "start", "clock", "inputs", "controls", "events"}`` (plain dicts and a list; the sections
are the spec's "Data model"; the signatures are rows of their own, ``RunSignature``). ``inputs`` holds the entries by graph input id (the shape
of each follows the layout's entry for it: :mod:`rescue.judge.values`), ``controls`` the values of
the judge-screen controls by row, ``clock.seconds`` the time of the run. The effect of a control and
the score are derived, so a re-score gets the same number from the same log; ``breakdown`` and
``earned`` are written next to them by the scorer.

What only the server decides sits in sections the browser never writes (:data:`SERVER_SECTIONS`:
``submitted`` ``{by, at}``, ``reopened`` ``[{by, at, reason}]``, ``generation`` (how often the entries were
wiped, :func:`rescue.run_writes.generation`) and ``hand_scored``, set when Submit kept a
score staff entered): :func:`clean` drops them from a
browser's log and :func:`server_part` carries the stored ones over.
"""

from __future__ import annotations

from core.rule_graph.units import whole
from rescue.run_writes import InvalidJudgeLog

__all__ = [
    "SERVER_SECTIONS",
    "VERSION",
    "InvalidJudgeLog",
    "bounds",
    "clean",
    "field_bounds",
    "is_v2",
    "number",
    "server_part",
]

VERSION = 2
SECTIONS = {
    "start": dict,
    "clock": dict,
    "inputs": dict,
    "controls": dict,
    "events": list,
}
#: Written by the server's views and never read from a browser's log.
SERVER_SECTIONS = ("submitted", "reopened", "hand_scored", "generation")


def is_v2(log) -> bool:
    return isinstance(log, dict) and log.get("v") == VERSION


def server_part(stored) -> dict:
    """The server-only sections of a run's stored judge log (to carry over a browser's log)."""
    if not isinstance(stored, dict):
        return {}
    return {key: stored[key] for key in SERVER_SECTIONS if key in stored}


def clean(raw) -> dict:
    """The sections of a browser-sent log, each of its container type (missing ones empty), the
    clock's seconds a whole number and every control value a bool or unset; anything else is dropped.
    Raises :class:`InvalidJudgeLog`. What the entries mean is checked against the layout and the
    map when they are read (:func:`rescue.judge.values.build_values`)."""
    if not is_v2(raw):
        raise InvalidJudgeLog
    out: dict = {"v": VERSION}
    for key, kind in SECTIONS.items():
        value = raw.get(key, kind())
        if not isinstance(value, kind):
            raise InvalidJudgeLog
        out[key] = value
    if not all(isinstance(event, dict) for event in out["events"]):
        raise InvalidJudgeLog
    if not isinstance(out["start"].get("checks") or {}, dict):
        raise InvalidJudgeLog
    seconds = out["clock"].get("seconds")
    if seconds is not None and not (whole(seconds) is not None and seconds >= 0):
        raise InvalidJudgeLog
    for rows in out["controls"].values():
        if not isinstance(rows, dict) or not all(
            isinstance(v, bool) or v is None for v in rows.values()
        ):
            raise InvalidJudgeLog
    return out


def bounds(node: dict) -> tuple[int | None, int | None]:
    """The legal range ``(low, high)`` (None: open) of an input node's number, as the graph's
    evaluator clamps it."""
    settings = node.get("settings") or {}
    match node["type"]:
        case "time":
            return 0, whole(settings.get("limit"))
        case "capped":
            return 0, whole(settings.get("max"), 0)
        case _:  # count: an empty Lowest is open, no Lowest at all is 0
            return whole(settings.get("min", 0)), whole(settings.get("max"))


def field_bounds(field: dict) -> tuple[int | None, int | None]:
    """The legal range of a number field of a list input."""
    low = whole(field.get("min"))
    if field["kind"] in ("count", "capped"):
        low = max(low or 0, 0)
    return low, whole(field.get("max"))


def number(value, low: int | None, high: int | None) -> int:
    """``value`` if it is a whole number within ``low`` .. ``high``; else :class:`InvalidJudgeLog`."""
    if (
        whole(value) is None
        or (low is not None and value < low)
        or (high is not None and value > high)
    ):
        raise InvalidJudgeLog
    return value
