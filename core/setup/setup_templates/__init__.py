"""Tournament setup templates (#310): what a new tournament starts from.

A template is a JSON file in this folder (D-SETUP-04-2, option B: files in the repo; the league
catalog stays a Python constant in ``core.league_catalog``). The strict loader below is the only
reader. Moving templates to database rows later (option C) would change ``available()`` and
``load()``, not the format and not the callers.

Published versions are never edited in place: change the rules by adding ``version: 2`` under a
new file name and keep the old one, because a tournament records the version it was made from
(``Tournament.setup_template``, ``"rcj-standard@1"``).

The default template, and which leagues it pre-ticks, are still open on #232 (D-SETUP-04-1,
D-SETUP-01-2): ``DEFAULT_KEY`` and each file's ``leagues.preticked`` are the seams.
"""

from __future__ import annotations

import datetime
import json
import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from core.league_catalog import BY_KEY

#: The template preselected on the create form.
DEFAULT_KEY = "rcj-standard"

_DIR = Path(__file__).resolve().parent
_TIME = re.compile(r"([01]\d|2[0-3]):[0-5]\d")
#: A block time counted from the day's start: "+01:00" is one hour after it.
_OFFSET = re.compile(r"\+([01]\d|2[0-3]):[0-5]\d")
_KEY = re.compile(r"[a-z0-9][a-z0-9-]*")
BLOCK_KINDS = ("blocked", "lunch", "info")
GRID_AFTER = ("restart", "keep", "")
STAGE_TYPES = ("round_robin", "swiss", "single_elim")
KNOCKOUT_FORMATS = ("bracket", "page_playoff", "final_third")


class TemplateError(ValueError):
    """A template file is malformed. The message names the file and the offending key."""


@dataclass(frozen=True)
class BlockSpec:
    name: str
    day: str | int  # "first", "last", "each" or a 1-based day number
    # A clock time, or a timedelta counted from the day's start ("+01:00" in the file).
    start: datetime.time | datetime.timedelta
    end: datetime.time | datetime.timedelta
    kind: str
    grid_after: str = ""


@dataclass(frozen=True)
class TableBatchSpec:
    table_type: str
    prefix: str


@dataclass(frozen=True)
class PlanStageSpec:
    name: str
    type: str
    rounds: str | int | None = None  # "auto", a number, or None
    format: str | None = None  # a knockout format, e.g. "page_playoff"
    qualifiers: int | None = None  # how many of this stage's entries advance


@dataclass(frozen=True)
class SoccerSpec:
    slot_minutes: int
    grid_anchor: datetime.time | None
    referees_per_match: int
    tables: tuple[TableBatchSpec, ...]
    profile_name: str
    stage_plan: tuple[PlanStageSpec, ...]
    #: Minutes a team needs between two of its non-match items (EVT-4: 15).
    transition_minutes: int = 15


@dataclass(frozen=True)
class SetupTemplate:
    key: str
    version: int
    label: str
    preticked: tuple[str, ...]
    hours: tuple[datetime.time, datetime.time] | None
    blocks: tuple[BlockSpec, ...]
    soccer: SoccerSpec

    @property
    def ref(self) -> str:
        """What ``Tournament.setup_template`` stores: ``"rcj-standard@1"``."""
        return f"{self.key}@{self.version}"


def day_numbers(day: str | int, day_count: int) -> list[int]:
    """The 1-based days of an ``day_count``-day event a block's ``day`` names.

    ``first`` / ``last`` / ``each`` or a number; a number beyond the event is dropped.
    """
    if day == "first":
        return [1]
    if day == "last":
        return [day_count]
    if day == "each":
        return list(range(1, day_count + 1))
    return [day] if isinstance(day, int) and 1 <= day <= day_count else []


def available() -> list[SetupTemplate]:
    """Every template file, default first, then by label."""
    templates = [_load_file(path) for path in sorted(_DIR.glob("*.json"))]
    return sorted(templates, key=lambda t: (t.key != DEFAULT_KEY, t.label))


def load(ref_or_key: str) -> SetupTemplate | None:
    """The template named by a key (``"rcj-standard"``) or a stored ref (``"rcj-standard@1"``).

    ``None`` for a blank, a ``copy:`` ref or an unknown name.
    """
    key = (ref_or_key or "").partition("@")[0]
    if not _KEY.fullmatch(key):
        return None
    path = _DIR / f"{key}.json"
    return _load_file(path) if path.is_file() else None


@cache
def _load_file(path: Path) -> SetupTemplate:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise TemplateError(f"{path.name}: not valid JSON ({exc})") from exc
    return parse(raw, source=path.name)


def parse(raw: object, *, source: str = "template") -> SetupTemplate:
    """Build a template from decoded JSON, refusing anything it does not know."""
    top = _obj(raw, source, {"key", "version", "label", "leagues", "days", "soccer"})
    key = _str(top, "key", source)
    if not _KEY.fullmatch(key):
        raise TemplateError(f"{source}: key {key!r} must be lowercase letters, digits and dashes")
    version = top.get("version")
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise TemplateError(f"{source}: version is required and must be a whole number from 1")
    leagues = _obj(top.get("leagues", {}), f"{source}: leagues", {"preticked"})
    preticked = tuple(leagues.get("preticked", ()))
    for catalog_key in preticked:
        if catalog_key not in BY_KEY:
            raise TemplateError(f"{source}: unknown catalog league {catalog_key!r}")
    days = _obj(top.get("days", {}), f"{source}: days", {"hours", "blocks"})
    hours = None
    if days.get("hours") is not None:
        pair = days["hours"]
        if not isinstance(pair, list) or len(pair) != 2:
            raise TemplateError(f"{source}: days.hours must be [start, end]")
        hours = (_time(pair[0], source, "days.hours"), _time(pair[1], source, "days.hours"))
        if hours[1] <= hours[0]:
            raise TemplateError(f"{source}: days.hours must end after it starts")
    blocks = tuple(_block(b, source) for b in days.get("blocks", ()))
    return SetupTemplate(
        key=key,
        version=version,
        label=_str(top, "label", source),
        preticked=preticked,
        hours=hours,
        blocks=blocks,
        soccer=_soccer(top.get("soccer", {}), source),
    )


def _obj(value, where: str, allowed: set[str]) -> dict:
    if not isinstance(value, dict):
        raise TemplateError(f"{where}: expected an object")
    if unknown := sorted(set(value) - allowed):
        raise TemplateError(f"{where}: unknown key(s) {', '.join(unknown)}")
    return value


def _str(obj: dict, name: str, where: str) -> str:
    value = obj.get(name)
    if not isinstance(value, str) or not value.strip():
        raise TemplateError(f"{where}: {name} must be a non-empty string")
    return value


def _time(value, source: str, where: str) -> datetime.time:
    if not isinstance(value, str) or not _TIME.fullmatch(value):
        raise TemplateError(f"{source}: {where}: {value!r} is not a time like 09:00")
    return datetime.time.fromisoformat(value)


def _int(value, source: str, where: str, *, low: int, high: int | None = None) -> int:
    ok = isinstance(value, int) and not isinstance(value, bool) and value >= low
    if not ok or (high is not None and value > high):
        raise TemplateError(f"{source}: {where} must be a whole number from {low}")
    return value


def _block_time(value, source: str, where: str) -> datetime.time | datetime.timedelta:
    """A clock time like "09:00", or an offset from the day's start like "+01:00"."""
    if isinstance(value, str) and _OFFSET.fullmatch(value):
        hours, minutes = value[1:].split(":")
        return datetime.timedelta(hours=int(hours), minutes=int(minutes))
    return _time(value, source, where)


def _block(raw, source: str) -> BlockSpec:
    where = f"{source}: block"
    b = _obj(raw, where, {"name", "day", "start", "end", "kind", "grid_after"})
    day = b.get("day")
    if day not in ("first", "last", "each") and not (
        isinstance(day, int) and not isinstance(day, bool) and day >= 1
    ):
        raise TemplateError(f"{where} {b.get('name')!r}: day must be first, last, each or a number")
    kind = b.get("kind")
    if kind not in BLOCK_KINDS:
        raise TemplateError(f"{where} {b.get('name')!r}: kind must be one of {BLOCK_KINDS}")
    grid_after = b.get("grid_after", "")
    if grid_after not in GRID_AFTER or (grid_after and kind != "blocked"):
        raise TemplateError(
            f"{where} {b.get('name')!r}: grid_after is only for Avoid calendar items "
            f"and is one of {GRID_AFTER[:2]}"
        )
    start = _block_time(b.get("start"), source, "start")
    end = _block_time(b.get("end"), source, "end")
    if isinstance(start, datetime.timedelta) != isinstance(end, datetime.timedelta):
        raise TemplateError(
            f"{where} {b.get('name')!r}: start and end must both be offsets or both be times"
        )
    if end <= start:
        raise TemplateError(f"{where} {b.get('name')!r}: it must end after it starts")
    return BlockSpec(_str(b, "name", where), day, start, end, kind, grid_after)


def _soccer(raw, source: str) -> SoccerSpec:
    where = f"{source}: soccer"
    s = _obj(
        raw,
        where,
        {
            "slot_minutes",
            "grid_anchor",
            "referees_per_match",
            "tables",
            "profile_name",
            "stage_plan",
            "transition_minutes",
        },
    )
    anchor = s.get("grid_anchor")
    tables = []
    for t in s.get("tables", ()):
        t = _obj(t, f"{where}.tables", {"table_type", "prefix"})
        if t.get("table_type") not in ("1v1", "2v2"):
            raise TemplateError(f"{where}.tables: table_type must be 1v1 or 2v2")
        tables.append(TableBatchSpec(t["table_type"], _str(t, "prefix", f"{where}.tables")))
    plan = []
    for p in s.get("stage_plan", ()):
        p = _obj(p, f"{where}.stage_plan", {"name", "type", "rounds", "format", "qualifiers"})
        if p.get("type") not in STAGE_TYPES:
            raise TemplateError(f"{where}.stage_plan: type must be one of {STAGE_TYPES}")
        if p.get("format") is not None and p["format"] not in KNOCKOUT_FORMATS:
            raise TemplateError(f"{where}.stage_plan: format must be one of {KNOCKOUT_FORMATS}")
        rounds = p.get("rounds")
        if rounds is not None and rounds != "auto":
            rounds = _int(rounds, source, "stage_plan rounds", low=1)
        qualifiers = p.get("qualifiers")
        if qualifiers is not None:
            qualifiers = _int(qualifiers, source, "stage_plan qualifiers", low=1)
        plan.append(
            PlanStageSpec(
                _str(p, "name", f"{where}.stage_plan"),
                p["type"],
                rounds,
                p.get("format"),
                qualifiers,
            )
        )
    return SoccerSpec(
        slot_minutes=_int(s.get("slot_minutes", 40), source, "soccer.slot_minutes", low=1),
        grid_anchor=_time(anchor, source, "soccer.grid_anchor") if anchor is not None else None,
        referees_per_match=_int(
            s.get("referees_per_match", 1), source, "soccer.referees_per_match", low=0, high=5
        ),
        tables=tuple(tables),
        profile_name=_str(s, "profile_name", where) if "profile_name" in s else "",
        stage_plan=tuple(plan),
        transition_minutes=_int(
            s.get("transition_minutes", 15), source, "soccer.transition_minutes", low=0, high=240
        ),
    )
