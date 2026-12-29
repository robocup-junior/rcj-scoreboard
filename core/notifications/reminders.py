"""Reminders as rules (C2 section 1.2): which reminders apply to a calendar item.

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
from django.utils.translation import gettext, ngettext

from core.concurrency import snapshot_token

BRIEFING, SHIFT, MATCH = "briefing", "shift", "match"

LUNCH = "lunch"
#: The category of the wildcard row: any event category without a row of its own.
ANY = ""

#: The rows a tournament starts with (category -> (reminders, minimum), minutes before).
#: A category with no row of its own (an interview, a jury walk) falls to the wildcard: one
#: reminder 30 minutes before (INT-2 b). Lunch has an empty row, so it gets nothing: nobody
#: needs a reminder for it by default.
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

LEVELS = ("item", "team", "league", "discipline", "tournament")


# -- rules ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Target:
    """What a rule is matched against: an item, or the place a rule is being edited."""

    category: str = ""
    discipline: str = ""
    league_id: int | None = None
    team_id: int | None = None
    item_key: str = ""


def load_rules(tournament, *, include_seed=False) -> list:
    """Every rule of the tournament, in one query."""
    from core.notifications.models import ReminderRule

    rules = list(ReminderRule.objects.filter(tournament=tournament))
    if include_seed:
        existing = {
            rule.category
            for rule in rules
            if not (rule.discipline or rule.league_id or rule.team_id or rule.item_key)
        }
        for category, (befores, floor) in SEED.items():
            if category not in existing:
                rules.append(
                    ReminderRule(
                        tournament=tournament,
                        category=category,
                        reminders=as_entries(list(befores)),
                        minimum=as_entries(list(floor)),
                    )
                )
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
    for name, flag in zip(LEVELS, specificity(rule)[:4], strict=False):
        if flag:
            return name
    return "tournament"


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


def _before(entries) -> list[int]:
    return _minutes(e.get("before") for e in entries or () if isinstance(e, dict) and "before" in e)


def _at(entries) -> list[datetime.datetime]:
    found = set()
    for e in entries or ():
        raw = e.get("at") if isinstance(e, dict) else None
        parsed = parse_datetime(raw) if isinstance(raw, str) else None
        if parsed is not None and parsed.tzinfo is not None:
            found.add(parsed)
    return sorted(found)


def as_entries(before: list[int], at: list | None = None) -> list[dict]:
    """The stored shape: ``[{"before": 15}, {"at": "2026-11-08T18:00:00+01:00"}]``."""
    entries = [{"before": m} for m in _minutes(before)]
    entries += [{"at": a.isoformat() if hasattr(a, "isoformat") else a} for a in at or ()]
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
    def befores(self) -> list[int]:
        return _before(self.reminders)

    @property
    def fixed_times(self) -> list[datetime.datetime]:
        return _at(self.reminders)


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
            out |= set(_minutes(_before(rule.minimum)))
    return sorted(out, reverse=True)


def effective_with_source(rules, target) -> Effective:
    """The winning rule's reminders plus the minimum from its level and above."""
    found = [r for r in rules if matches(r, target)]
    if not found:
        return Effective([], None, [])
    winner = max(found, key=_order)
    floor = minimum_above(found, target, below=specificity(winner), inclusive=True)
    before = sorted(set(_before(winner.reminders)) | set(floor), reverse=True)
    return Effective(as_entries(before, _at(winner.reminders)), winner, floor)


def resolve(rules, target) -> list[dict]:
    """The reminders of ``target``: ``[]`` when no rule applies."""
    return effective_with_source(rules, target).reminders


def points(reminders: list[dict], start: datetime.datetime) -> list[tuple[str, datetime.datetime]]:
    """``[(key, when)]``: the moments those reminders fire for an item starting at ``start``.

    Keys are stable (``m15``, ``a<epoch>``) so a point is only ever sent once.
    """
    out = [(f"m{m}", start - datetime.timedelta(minutes=m)) for m in _before(reminders)]
    out += [(f"a{int(at.timestamp())}", at) for at in _at(reminders) if at < start]
    return out


def seed(tournament) -> None:
    """Insert the tournament-level rows of ``SEED`` that are not there yet."""
    from core.notifications.models import ReminderRule

    for category, (befores, floor) in SEED.items():
        ReminderRule.objects.get_or_create(
            tournament=tournament,
            category=category,
            discipline="",
            league=None,
            team=None,
            item_key="",
            defaults={"reminders": as_entries(list(befores)), "minimum": as_entries(list(floor))},
        )


def restore_suggested(tournament) -> None:
    """ "Back to the suggested reminders": every tournament-level row of ``SEED`` is written
    back to its suggested value (the editor says which rows change before it calls this)."""
    from core.notifications.models import ReminderRule

    for category, (befores, floor) in SEED.items():
        ReminderRule.objects.update_or_create(
            tournament=tournament,
            category=category,
            discipline="",
            league=None,
            team=None,
            item_key="",
            defaults={"reminders": as_entries(list(befores)), "minimum": as_entries(list(floor))},
        )


# -- reading and writing the form's rows ----------------------------------------------------


def split(minutes: int) -> tuple[int, str]:
    """``90`` is ``(90, "minutes")``, ``360`` is ``(6, "hours")``, ``1440`` is ``(1, "days")``."""
    for unit, size in reversed(UNITS):
        if minutes % size == 0:
            return minutes // size, unit
    return minutes, "minutes"


def describe(minutes: int) -> str:
    """ "15 minutes", "1 day"."""
    value, unit = split(minutes)
    text = {
        "minutes": ngettext("%(count)s minute", "%(count)s minutes", value),
        "hours": ngettext("%(count)s hour", "%(count)s hours", value),
        "days": ngettext("%(count)s day", "%(count)s days", value),
    }[unit]
    return text % {"count": value}


def before(minutes: list[int]) -> str:
    """ "15 minutes, 5 minutes before"."""
    return gettext("%(times)s before") % {"times": ", ".join(describe(m) for m in minutes)}


def unit_choices() -> list[tuple[str, str]]:
    """The units a row offers: ``(key, name)``."""
    return [
        ("minutes", gettext("minutes")),
        ("hours", gettext("hours")),
        ("days", gettext("days")),
    ]


def rows_minutes(rule) -> list[int]:
    """The "before" minutes a rule stores, latest first."""
    return _before(rule.reminders)


def rows(minutes: list[int]) -> list[dict]:
    return [dict(zip(("value", "unit"), split(m), strict=True)) for m in minutes]


class ReminderError(ValueError):
    pass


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
        if unit not in sizes or not raw.isdigit() or int(raw) < 1:
            values = {"value": repr(raw), "unit": dict(unit_choices()).get(unit, unit)}
            raise ReminderError(
                gettext("%(value)s %(unit)s is not a time before the start.") % values
            )
        minutes = int(raw) * sizes[unit]
        if minutes > MAX_MINUTES:
            raise ReminderError(gettext("A reminder can reach at most 14 days back."))
        out.append(minutes)
    out = _minutes(out)
    if len(out) > MAX_REMINDERS_PER_RULE:
        raise ReminderError(too_many())
    return out


def too_many() -> str:
    return gettext("At most %(count)s reminders per rule.") % {"count": MAX_REMINDERS_PER_RULE}


def check_lower_level(rules, target, own: list[int], below: tuple) -> list[int]:
    """A rule below the host's must keep every ``minimum`` of the rules above it: raise
    otherwise. ``below`` is the ``specificity`` of the rule being written."""
    floor = minimum_above(rules, target, below=below)
    if any(m not in own for m in floor):
        raise ReminderError(
            gettext("The tournament requires at least these reminders: %(times)s.")
            % {"times": ", ".join(before([m]) for m in floor)}
        )
    return own
