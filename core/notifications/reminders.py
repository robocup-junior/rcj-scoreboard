"""Reminders as rules: which reminders apply to a calendar item.

``core.ReminderRule`` rows say what reminds whom, how long before. The selectors a rule
sets are its *level*: ``item_key`` (one item), ``team``, ``league``, ``discipline`` or none
(the tournament). ``category`` ("match", "shift", "briefing", ...; ``""`` for any) narrows a
rule at any level. Selectors are a level, not an audience.

* **Resolution** (``resolve``): of the rules that match an item on every selector they set,
  the one with the highest ``specificity`` wins: item, then team, league, discipline, then
  a set category over the wildcard.
* **Minimum** (``minimum_above``): the ``minimum`` lists of the matching rules *above* the
  winner (and its own) are always added; a lower level may not drop them.
* No matching rule: no reminders.

Nothing here writes to the database except ``seed``. Rules are loaded once per pass
(``load_rules``) and matched in memory. A rule whose ``item_key`` belongs to no live item
(a regenerated fixture) matches nothing and is ignored.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass

from django.utils.dateparse import parse_datetime

from core.concurrency import snapshot_token
from core.ids import parse_pk

BRIEFING, SHIFT, MATCH = "briefing", "shift", "match"

LUNCH = "lunch"
#: The category of the wildcard row: any event category without a row of its own.
ANY = ""

#: The rows a tournament starts with (category -> (reminders, minimum), minutes before).
#: A category with no row of its own (an interview, a jury walk) falls to the wildcard: one
#: reminder 30 minutes before. Lunch has an empty row, so it gets nothing.
SEED = {
    MATCH: ((15, 10, 5), (5,)),
    SHIFT: ((12,), ()),
    BRIEFING: ((1440, 360, 15), ()),
    ANY: ((30,), ()),
    LUNCH: ((), ()),
}
#: A reminder reaches at most this far back from the start (14 days).
MAX_MINUTES = 14 * 24 * 60
MAX_REMINDERS_PER_RULE = 8
UNITS = (("minutes", 1), ("hours", 60), ("days", 1440))

#: Every level, the most specific first, and how a rule of it is named as the source.
SOURCES = {
    "item": "its own reminders",
    "team": "the team",
    "league": "the league",
    "discipline": "the discipline",
    "tournament": "the tournament",
}


# -- rules ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Target:
    """What a rule is matched against: an item, or the place a rule is being edited."""

    category: str = ""
    discipline: str = ""
    league_id: int | None = None
    team_id: int | None = None
    item_key: str = ""


def suggested_rules(tournament) -> list:
    """The rules of ``SEED``, unsaved."""
    from core.notifications.models import ReminderRule

    return [
        ReminderRule(
            tournament=tournament,
            category=category,
            reminders=as_entries(before),
            minimum=as_entries(floor),
        )
        for category, (before, floor) in SEED.items()
    ]


def load_rules(tournament, *, include_seed=False) -> list:
    """Every rule of the tournament, in one query. ``include_seed``: and the suggested rule of
    each category that has no tournament-level one, as ``seed`` would write it."""
    from core.notifications.models import ReminderRule

    rules = list(ReminderRule.objects.filter(tournament=tournament))
    if include_seed:
        existing = {rule.category for rule in rules if level(rule) == "tournament"}
        rules += [rule for rule in suggested_rules(tournament) if rule.category not in existing]
    return rules


def edit_token(tournament, rules) -> str:
    """Snapshot the reminder rules the editor read, including the selectors and the floor."""
    return snapshot_token(
        tournament,
        sorted(
            (
                r.pk,
                r.category,
                r.discipline,
                r.league_id,
                r.team_id,
                r.item_key,
                r.reminders,
                r.minimum,
            )
            for r in rules
        ),
    )


def specificity(rule) -> tuple[int, int, int, int, int]:
    """Higher wins: ``(item_key set, team set, league set, discipline set, category set)``."""
    return (
        int(bool(rule.item_key)),
        int(rule.team_id is not None),
        int(rule.league_id is not None),
        int(bool(rule.discipline)),
        int(bool(rule.category)),
    )


def level(rule) -> str:
    """``item``, ``team``, ``league``, ``discipline`` or ``tournament``."""
    set_here = (*specificity(rule)[:4], True)
    return next(name for name, flag in zip(SOURCES, set_here, strict=True) if flag)


def matches(rule, target) -> bool:
    """The rule applies to ``target``: every selector it sets equals the target's."""
    return (
        (not rule.item_key or rule.item_key == getattr(target, "item_key", ""))
        and (rule.team_id is None or rule.team_id == getattr(target, "team_id", None))
        and (rule.league_id is None or rule.league_id == getattr(target, "league_id", None))
        and (not rule.discipline or rule.discipline == getattr(target, "discipline", ""))
        and (not rule.category or rule.category == getattr(target, "category", ""))
    )


def _order(rule):
    return (specificity(rule), -(rule.pk or 0))


def _minutes(values) -> list[int]:
    """A clean, descending list of distinct minute counts."""
    out = set()
    for value in values or ():
        if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= MAX_MINUTES:
            out.add(value)
    return sorted(out, reverse=True)


def befores(entries) -> list[int]:
    """The minutes before the start among stored ``entries``, the longest first."""
    return _minutes(e.get("before") for e in entries or () if isinstance(e, dict) and "before" in e)


def fixed_times(entries) -> list[datetime.datetime]:
    """The fixed times among stored ``entries``, in order."""
    found = set()
    for e in entries or ():
        raw = e.get("at") if isinstance(e, dict) else None
        parsed = parse_datetime(raw) if isinstance(raw, str) else None
        if parsed is not None and parsed.tzinfo is not None:
            found.add(parsed)
    return sorted(found)


def as_entries(before, at=()) -> list[dict]:
    """The stored shape: ``[{"before": 15}, {"at": "2026-11-08T18:00:00+01:00"}]``."""
    entries = [{"before": m} for m in _minutes(before)]
    entries += [{"at": a.isoformat()} for a in at]
    return entries


@dataclass(frozen=True)
class Effective:
    """The reminders in force for one item, and where they come from."""

    reminders: list[dict]  # normalised entries: befores (latest first), then fixed times
    rule: object | None  # the winning rule; ``None``: no rule applies
    minimum: list[int]  # minutes added from the winner's level and above

    @property
    def level(self) -> str:
        return level(self.rule) if self.rule is not None else ""

    @property
    def source(self) -> str:
        """Where the reminders come from, in words."""
        return "no rule" if self.rule is None else SOURCES[self.level]

    @property
    def befores(self) -> list[int]:
        return befores(self.reminders)

    @property
    def fixed_times(self) -> list[datetime.datetime]:
        return fixed_times(self.reminders)


def minimum_above(
    rules, target, below: tuple | None = None, *, inclusive: bool = False
) -> list[int]:
    """The minutes every rule above ``below`` (a ``specificity`` tuple; ``inclusive``: and at
    it) that matches ``target`` insists on; with ``below=None``, every matching rule's."""
    out: set[int] = set()
    for rule in rules:
        if not matches(rule, target):
            continue
        spec = specificity(rule)
        if below is None or spec < below or (inclusive and spec == below):
            out |= set(_minutes(befores(rule.minimum)))
    return sorted(out, reverse=True)


def effective_with_source(rules, target) -> Effective:
    """The winning rule's reminders plus the minimum from its level and above."""
    found = [r for r in rules if matches(r, target)]
    if not found:
        return Effective([], None, [])
    winner = max(found, key=_order)
    floor = minimum_above(found, target, below=specificity(winner), inclusive=True)
    before = sorted(set(befores(winner.reminders)) | set(floor), reverse=True)
    return Effective(as_entries(before, fixed_times(winner.reminders)), winner, floor)


def resolve(rules, target) -> list[dict]:
    """The reminders of ``target``: ``[]`` when no rule applies."""
    return effective_with_source(rules, target).reminders


def points(reminders: list[dict], start: datetime.datetime) -> list[tuple[str, datetime.datetime]]:
    """``[(key, when)]``: the moments those reminders fire for an item starting at ``start``.

    Keys are stable (``m15``, ``a<epoch>``) so a point is only ever sent once.
    """
    out = [(f"m{m}", start - datetime.timedelta(minutes=m)) for m in befores(reminders)]
    out += [(f"a{int(at.timestamp())}", at) for at in fixed_times(reminders) if at < start]
    return out


def seed(tournament, *, overwrite=False) -> None:
    """Insert the tournament-level rows of ``SEED`` that are not there yet; with ``overwrite``
    also write the others back to their suggested values."""
    from core.notifications.models import ReminderRule

    objects = ReminderRule.objects
    write = objects.update_or_create if overwrite else objects.get_or_create
    for rule in suggested_rules(tournament):
        write(
            tournament=tournament,
            category=rule.category,
            discipline="",
            league=None,
            team=None,
            item_key="",
            defaults={"reminders": rule.reminders, "minimum": rule.minimum},
        )


# -- reading and writing the form's rows ----------------------------------------------------


def split(minutes: int) -> tuple[int, str]:
    """``90`` is ``(90, "minutes")``, ``360`` is ``(6, "hours")``, ``1440`` is ``(1, "days")``."""
    for unit, size in reversed(UNITS):
        if minutes % size == 0:
            return minutes // size, unit
    return minutes, "minutes"


def describe(minutes: int) -> str:
    value, unit = split(minutes)
    return f"{value} {unit[:-1] if value == 1 else unit}"


def rows(minutes: list[int]) -> list[dict]:
    return [dict(zip(("value", "unit"), split(m), strict=True)) for m in minutes]


class ReminderError(ValueError):
    """What a person typed cannot be saved; the message says why."""


def parse_rows(post, name: str) -> list[int]:
    """The minutes of one editor: ``<name>__value`` and ``<name>__unit`` lists, in step.

    Each row's unit is a pick list of radios named ``<name>__unit.<row>`` (radios sharing a name
    are one group), so the units are every ``<name>__unit`` / ``<name>__unit.*`` value in the
    order the page posted them. A blank row is ignored; a bad one raises ``ReminderError``
    naming it.
    """
    prefix = f"{name}__unit"
    units = [
        unit
        for key in post
        if key == prefix or key.startswith(prefix + ".")
        for unit in post.getlist(key)
    ]
    values = post.getlist(f"{name}__value")
    sizes = dict(UNITS)
    out = []
    for raw, unit in zip(values, units, strict=False):
        raw = raw.strip()
        if not raw:
            continue
        count = parse_pk(raw)
        if unit not in sizes or not count:
            raise ReminderError(f"{raw!r} {unit} is not a time before the start.")
        minutes = count * sizes[unit]
        if minutes > MAX_MINUTES:
            raise ReminderError("A reminder can reach at most 14 days back.")
        out.append(minutes)
    out = _minutes(out)
    if len(out) > MAX_REMINDERS_PER_RULE:
        raise ReminderError(f"At most {MAX_REMINDERS_PER_RULE} reminders per rule.")
    return out


def check_lower_level(rules, target, own: list[int], below: tuple) -> list[int]:
    """A rule below the host's must keep every ``minimum`` of the rules above it: raise
    otherwise. ``below`` is the ``specificity`` of the rule being written."""
    floor = minimum_above(rules, target, below=below)
    if any(m not in own for m in floor):
        raise ReminderError(
            "The tournament requires at least these reminders: "
            + ", ".join(describe(m) + " before" for m in floor)
            + "."
        )
    return own
