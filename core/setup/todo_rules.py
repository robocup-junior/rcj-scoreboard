"""The settings of a to-do: whether it shows, and the number it goes by ("4 hours before the
match", "60 seconds after the last update", "5 failed attempts").

They are :class:`core.models.ReminderRule` rows, like the reminders of the calendar items: the
category is ``todo.<step>`` and ``reminders`` holds one entry, or none when the to-do is off.
A row of the league wins over its sport's, the tournament's and the site's (a row without a
tournament); without any row the default in the code counts.

A new kind is one :class:`TodoKind` in a ``KINDS`` tuple of the module that builds the to-do,
and that module's name in :data:`MODULES`. The to-do list leaves out what is off
(``core.setup.todo.TodoContext.shows``); a number is read where the item is built. The settings pages (``core.views.todo_settings``)
follow from it.
"""

from __future__ import annotations

import importlib
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import timedelta
from functools import cache

from core.models import ReminderRule

#: Modules with a ``KINDS`` tuple, in the order of the settings pages.
MODULES = (
    "core.setup.todo_rules",
    "core.calendar.screen_todo",
    "inspection.todo",
    "documents.todo",
    "interviews.todo",
)

PREFIX = "todo."
BEFORE, AFTER, LIMIT, URGENT = "before", "after_s", "limit", "urgent"


@dataclass(frozen=True)
class TodoKind:
    """One to-do with settings. At most one of ``before``, ``after_s`` and ``limit`` is set; it
    is the default. With none of them the to-do is only on or off."""

    step: str  # ``TodoItem.step``; at most 35 characters
    label: str
    before: int | None = None  # minutes before the match, the deadline or the end
    after_s: int | None = None  # seconds after something happened
    limit: int | None = None
    #: The smallest (0: at once) and largest number that may be set, in the unit of the default.
    lowest: int = 1
    highest: int = 60 * 24 * 60
    #: What the number is about: "the match" (before), "the last update" (after), "failed
    #: attempts in a row" (limit).
    unit: str = ""
    help: str = ""
    #: About the whole site: only the site's row counts, and site admins change it.
    site: bool = False
    #: Default of "urgent": on the tournament's days it is e-mailed at once, not with the daily
    #: digest, and it stands under "Most urgent".
    urgent: bool = False
    #: False: a number that something always needs, so it cannot be switched off.
    can_be_off: bool = True

    @property
    def entry_key(self) -> str:
        """The key of its entry in ``ReminderRule.reminders``; "" when it has no number."""
        for key in (BEFORE, AFTER, LIMIT):
            if getattr(self, key) is not None:
                return key
        return ""

    @property
    def default(self) -> int | None:
        return getattr(self, self.entry_key) if self.entry_key else None

    @property
    def category(self) -> str:
        return PREFIX + self.step

    def clamp(self, number: int) -> int:
        return min(max(number, self.lowest), self.highest)


#: "Due now" on every to-do list.
NOW = "due_now"
KINDS = (
    TodoKind(
        NOW,
        "A to-do moves to Now",
        before=240,
        lowest=15,
        highest=2880,
        unit="its due time",
        can_be_off=False,
    ),
)


@cache
def kinds() -> dict[str, TodoKind]:
    """Every kind by its step, in the order of :data:`MODULES`."""
    found = {}
    for module in MODULES:
        for kind in importlib.import_module(module).KINDS:
            if kind.step in found or len(kind.category) > 40:
                raise ValueError(f"The to-do kind {kind.step!r} is a duplicate or too long.")
            found[kind.step] = kind
    return found


@dataclass(frozen=True)
class Value:
    """A kind's setting in force somewhere."""

    on: bool
    number: int | None
    urgent: bool = False


def default_value(kind: TodoKind) -> Value:
    return Value(True, kind.default, kind.urgent)


def _value(kind: TodoKind, reminders) -> Value:
    """What a stored ``reminders`` list says; its number is kept within the kind's bounds."""
    if not reminders and kind.can_be_off:
        return Value(False, kind.default, kind.urgent)
    entry = reminders[0] if reminders and isinstance(reminders[0], dict) else {}
    number = entry.get(kind.entry_key)
    if kind.default is None:
        number = None
    elif not isinstance(number, int) or isinstance(number, bool):
        number = kind.default
    else:
        number = kind.clamp(number)
    return Value(True, number, bool(entry.get(URGENT, kind.urgent)))


class TodoRules:
    """The settings of every kind for one tournament, or for the site (``tournament`` None)."""

    def __init__(self, tournament, rows: Iterable[ReminderRule]):
        self.tournament = tournament
        self._rows = {
            (row.category, row.tournament_id, row.league_id, row.discipline): row for row in rows
        }

    @classmethod
    def load(cls, tournament=None) -> TodoRules:
        """The rows of ``tournament`` and the site's, in one query."""
        return cls(tournament, rows_of(tournament) | rows_of(None))

    def _row(self, kind: TodoKind, league) -> ReminderRule | None:
        places = [(None, None, "")]
        if self.tournament is not None and not kind.site:
            pk = self.tournament.pk
            places.insert(0, (pk, None, ""))
            if league is not None:
                places[:0] = [(pk, league.pk, ""), (pk, None, league.league_type)]
        for place in places:
            row = self._rows.get((kind.category, *place))
            if row is not None:
                return row
        return None

    def value(self, step: str, league=None) -> Value:
        kind = kinds()[step]
        row = self._row(kind, league)
        return default_value(kind) if row is None else _value(kind, row.reminders)

    def on(self, step: str, league=None) -> bool:
        """Whether the to-do shows at all."""
        return self.value(step, league).on

    def urgent(self, step: str, league=None) -> bool:
        """Whether it is e-mailed at once on the tournament's days."""
        return self.value(step, league).urgent

    def before(self, step: str, league=None) -> timedelta:
        return timedelta(minutes=self._number(step, league, BEFORE))

    def after(self, step: str, league=None) -> timedelta:
        return timedelta(seconds=self._number(step, league, AFTER))

    def limit(self, step: str, league=None) -> int:
        return self._number(step, league, LIMIT)

    def _number(self, step: str, league, key: str) -> int:
        kind = kinds()[step]
        if kind.entry_key != key:
            raise ValueError(f"The to-do {step!r} has no {key!r} number.")
        return self.value(step, league).number


def rows_of(tournament):
    """The to-do rows of ``tournament``, or the site's (None)."""
    return ReminderRule.objects.filter(tournament=tournament, category__startswith=PREFIX)


def editable_kinds(tournament) -> list[TodoKind]:
    """What the settings page of ``tournament`` lists; the site's page (None) lists all."""
    return [kind for kind in kinds().values() if tournament is None or not kind.site]


def inherited(tournament) -> dict[str, Value]:
    """By step, the setting that counts at ``tournament`` (None: the site) without a row of its
    own. One query."""
    if tournament is None:
        return {step: default_value(kind) for step, kind in kinds().items()}
    site = TodoRules.load(None)
    return {step: site.value(step) for step in kinds()}


def save_rule(tournament, step: str, value: Value, *, by, base: Value | None = None) -> None:
    """Store ``value`` for ``tournament`` (None: the site). A value equal to the inherited one
    leaves no row, so the place follows a later change of the default. The caller holds the
    write lock and has checked what the page had read; ``base`` is the inherited value if it has
    that too."""
    kind = kinds()[step]
    rows = rows_of(tournament).filter(
        category=kind.category, league=None, team=None, discipline="", item_key=""
    )
    number = None if value.number is None else kind.clamp(value.number)
    value = Value(value.on or not kind.can_be_off, number, value.urgent)
    base = base or inherited(tournament)[step]
    row = rows.first()
    # A to-do that is off keeps nothing else.
    if value == base or (not value.on and not base.on):
        if row is not None:
            row.delete()
        return
    entry = {kind.entry_key: value.number} if kind.entry_key else {}
    if value.urgent != kind.urgent:
        entry[URGENT] = value.urgent
    reminders = [entry] if value.on else []
    if row is None:
        row = ReminderRule(tournament=tournament, category=kind.category)
    elif row.reminders == reminders:
        return
    row.reminders, row.set_by = reminders, by
    row.save()
