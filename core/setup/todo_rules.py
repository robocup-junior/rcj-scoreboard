"""The settings of each kind of to-do: whether it shows, when it appears, from when it stands
under Now, and how it goes out by e-mail.

They are :class:`core.models.ReminderRule` rows, like the reminders of the calendar items: the
category is ``todo.<step>`` and ``reminders`` holds one entry, or none when the to-do is off.
A row of the league wins over its sport's, the tournament's and the site's (a row without a
tournament); without any row the defaults in the code count.

**Every step has a kind** (``core/tests/test_todo_rules.py`` finds one without): a
:class:`TodoKind` in a ``KINDS`` tuple of the module that builds the to-do, and that module's name
in :data:`MODULES`. The settings pages (``core.views.todo_settings``) follow from it.
``core.setup.todo.TodoContext.item`` applies what holds for every kind: a to-do that is off or not
there yet is ``hidden``. A number that the condition itself needs (``before``, ``after_s`` and
``limit`` with a default) is read where the item is built.
"""

from __future__ import annotations

import importlib
import re
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import timedelta
from functools import cache

from core.models import League, ReminderRule
from core.setup import wizard

#: Modules with a ``KINDS`` tuple.
MODULES = (
    "core.setup.todo_rules",
    "soccer.todo_kinds",
    "soccer.results.todo",
    "rescue.todo",
    "rescue.run_todos",
    "documents.todo",
    "interviews.todo",
    "inspection.todo",
    "core.people.todo",
    "core.calendar.screen_todo",
    "core.site_tasks.messages",
    "core.site_tasks.server",
    "core.site_tasks.timed_work",
    "core.site_tasks.tournaments",
)

#: The areas of the settings page, in their order. A kind names one of them.
GENERAL = "All to-dos"
WIZARD = "Setup wizard"
TEAMS = "Teams and leagues"
FIXTURES = "Fixtures and rounds"
SCHEDULE = "Schedule"
RESULTS = "Results"
REFEREES = "Referees"
RESCUE = "Rescue"
DOCUMENTS = "Documents"
INTERVIEWS = "Interviews"
INSPECTION = "Inspection"
VOLUNTEERS = "Volunteers"
DISPLAYS = "Displays"
MESSAGES = "Messages"
SITE = "The site"
GROUPS = (
    GENERAL,
    WIZARD,
    TEAMS,
    FIXTURES,
    SCHEDULE,
    RESULTS,
    REFEREES,
    RESCUE,
    DOCUMENTS,
    INTERVIEWS,
    INSPECTION,
    VOLUNTEERS,
    DISPLAYS,
    MESSAGES,
    SITE,
)

#: Areas whose to-dos belong to no league.
_WHOLE = (WIZARD, VOLUNTEERS, DISPLAYS, MESSAGES, SITE)

PREFIX = "todo."
#: Minutes to 60 days.
LONGEST = 60 * 24 * 60
BEFORE, AFTER, LIMIT = "before", "after_s", "limit"
#: The other keys of an entry: minutes before the due time, and how it is e-mailed.
NOW_FROM, MAIL = "now", "mail"

#: At once on the tournament's days, with the daily digest, or never.
ONCE, DIGEST, NEVER = "once", "digest", "never"
MAILS = (ONCE, DIGEST, NEVER)


#: The common start of Now, for every kind without one of its own.
NOW = "due_now"


@dataclass(frozen=True)
class TodoKind:
    """One kind of to-do. At most one of ``before``, ``after_s`` and ``limit`` is set: a number
    that its condition needs, and its default."""

    step: str  # ``TodoItem.step``; at most 35 characters
    label: str
    group: str = ""  # one of ``GROUPS``
    #: What its due time is, after "before": "the match", "the first day". "": it has none, or is
    #: due as soon as it appears, so there is nothing to set about Now.
    due: str = ""
    #: The event it starts with, after "after": "the last result". Its items say when that was
    #: (``TodoItem.since``), so it can appear some time after it. Not for a kind with ``due``.
    since: str = ""
    before: int | None = None  # minutes before ``due``
    after_s: int | None = None  # seconds after something happened
    limit: int | None = None
    #: The smallest (0: at once) and largest number that may be set, in the unit of the default.
    lowest: int = 1
    highest: int = LONGEST
    #: What the number is about: "the last update" (after), "failed attempts in a row" (limit).
    unit: str = ""
    #: A few words on when it appears, for a kind without a number.
    help: str = ""
    #: About the whole site: only the site's row counts, and site admins change it.
    site: bool = False
    #: Its items belong to no league, so a row of a sport or a league never counts. Known by
    #: itself for the areas in ``_WHOLE``.
    whole: bool = False
    #: The sports whose leagues have it; empty: every sport. Known by itself for a module of a
    #: sport's app.
    sports: tuple[str, ...] = ()
    #: Default of ``mail``: e-mailed at once on the tournament's days, not with the daily digest.
    urgent: bool = False
    #: Why it cannot be switched off; "": it can.
    always: str = ""

    def __post_init__(self):
        if self.before is not None and not self.due and self.step != NOW:
            object.__setattr__(self, "due", self.unit)

    def counts_in(self, sport: str) -> bool:
        """Whether leagues of ``sport`` have settings of their own for it."""
        whole = self.whole or self.site or self.group in _WHOLE
        return not whole and (not self.sports or sport in self.sports)

    @property
    def number_key(self) -> str:
        """The key of its number in an entry; "" when nothing can be set about when it appears."""
        for key in (AFTER, LIMIT):
            if getattr(self, key) is not None:
                return key
        if self.since:
            return AFTER
        return BEFORE if self.before is not None or self.due else ""

    @property
    def default(self) -> int | None:
        """The default of the number; None: it appears as soon as it applies."""
        return getattr(self, self.number_key) if self.number_key else None

    @property
    def number_about(self) -> str:
        return self.unit or self.since or self.due

    @property
    def category(self) -> str:
        return PREFIX + self.step

    @property
    def bounds(self) -> tuple[int, int]:
        """The smallest and largest number, in the unit it is stored in."""
        if self.default is not None:
            return self.lowest, self.highest
        return 0, LONGEST * 60 if self.number_key == AFTER else LONGEST

    def clamp(self, number: int) -> int:
        low, high = self.bounds
        return min(max(number, low), high)


KINDS = (
    TodoKind(
        NOW,
        "A to-do moves to Now",
        GENERAL,
        before=240,
        lowest=15,
        highest=2880,
        unit="its due time",
        always="Every to-do list has a part called Now.",
        help="A kind of to-do can have a time of its own below.",
    ),
    # Steps of more than one sport.
    TodoKind("teams", "Add the teams of a league", TEAMS, due="the first day"),
    TodoKind(
        "enter_results",
        "Enter results",
        RESULTS,
        since="the first match or run without a result started",
    ),
    *(
        TodoKind(
            f"wizard_{step.key}",
            f"Setup wizard: {step.label}",
            WIZARD,
            due="the first day",
            always="The setup wizard counts its open steps.",
        )
        for step in wizard.STEPS
    ),
)


@cache
def kinds() -> dict[str, TodoKind]:
    """Every kind by its step, in the order of the settings page."""
    found = {}
    for module in MODULES:
        for kind in importlib.import_module(module).KINDS:
            if kind.step in found or len(kind.category) > 40:
                raise ValueError(f"The to-do kind {kind.step!r} is a duplicate or too long.")
            app = module.partition(".")[0]
            if app in League.Type.values and not kind.sports:
                kind = replace(kind, sports=(app,))
            found[kind.step] = kind
    order = {group: number for number, group in enumerate(GROUPS)}
    return dict(sorted(found.items(), key=lambda row: order.get(row[1].group, len(order))))


def kind_of(step: str) -> TodoKind | None:
    """The kind of an item's ``step``; the numbered steps of a kind share it
    (``shared_place_3``)."""
    return kinds().get(step) or kinds().get(re.sub(r"_\d+$", "", step))


@dataclass(frozen=True)
class Value:
    """The settings of a kind in force somewhere."""

    on: bool = True
    #: Its number (``TodoKind.number_key``); None: it appears as soon as it applies.
    number: int | None = None
    #: Minutes before its due time from which it stands under Now; None: as all to-dos.
    now: int | None = None
    mail: str = DIGEST

    @property
    def urgent(self) -> bool:
        return self.mail == ONCE


def default_value(kind: TodoKind) -> Value:
    return Value(True, kind.default, None, ONCE if kind.urgent else DIGEST)


def _number(entry, key: str) -> int | None:
    number = entry.get(key)
    return number if isinstance(number, int) and not isinstance(number, bool) else None


def _value(kind: TodoKind, reminders) -> Value:
    """What a stored ``reminders`` list says; its numbers are kept within bounds."""
    base = default_value(kind)
    if not reminders and not kind.always:
        return replace(base, on=False)
    entry = reminders[0] if reminders and isinstance(reminders[0], dict) else {}
    number = _number(entry, kind.number_key) if kind.number_key else None
    now = _number(entry, NOW_FROM) if kind.due else None
    mail = entry.get(MAIL)
    return Value(
        True,
        kind.default if number is None else kind.clamp(number),
        None if now is None else min(max(now, 0), LONGEST),
        mail if mail in MAILS else base.mail,
    )


class TodoRules:
    """The settings of every kind for one tournament, or for the site (``tournament`` None)."""

    def __init__(self, tournament, rows: Iterable[ReminderRule]):
        self.tournament = tournament
        self._rows = {
            (row.category, row.tournament_id, row.league_id, row.discipline): row for row in rows
        }
        self._values: dict = {}

    @classmethod
    def load(cls, tournament=None) -> TodoRules:
        """The rows of ``tournament`` and the site's, in one query."""
        return cls(tournament, rows_of(tournament) | rows_of(None))

    def row(self, kind: TodoKind, league=None, sport: str = "") -> ReminderRule | None:
        """The row that counts for ``league`` (or for the leagues of ``sport``); None: the default
        in the code."""
        places = [(None, None, "")]
        if self.tournament is not None and not kind.site:
            pk = self.tournament.pk
            places.insert(0, (pk, None, ""))
            if sport := league.league_type if league is not None else sport:
                places.insert(0, (pk, None, sport))
            if league is not None:
                places.insert(0, (pk, league.pk, ""))
        for place in places:
            row = self._rows.get((kind.category, *place))
            if row is not None:
                return row
        return None

    def at(self, kind: TodoKind, league=None, sport: str = "") -> Value:
        """The settings of ``kind`` in force at a place."""
        row = self.row(kind, league, sport)
        return default_value(kind) if row is None else _value(kind, row.reminders)

    def value(self, step: str, league=None) -> Value:
        """The settings of ``step``'s kind; an unknown step has none and always shows."""
        key = step, league and league.pk
        if key not in self._values:
            kind = kind_of(step)
            self._values[key] = self.at(kind, league) if kind else Value()
        return self._values[key]

    def on(self, step: str, league=None) -> bool:
        """Whether the to-do shows at all."""
        return self.value(step, league).on

    def appears(self, step: str, league, due, now, since=None) -> bool:
        """Whether an item due at ``due``, about something that happened at ``since``, is on the
        list yet. Only for a kind without a default
        number: else the condition asks for the number itself."""
        kind, value = kind_of(step), self.value(step, league)
        if kind is None or value.number is None or kind.default is not None:
            return True
        if kind.number_key == AFTER:
            return since is None or now >= since + timedelta(seconds=value.number)
        return due is None or now >= due - timedelta(minutes=value.number)

    def urgent(self, step: str, league=None) -> bool:
        """Whether it is e-mailed at once on the tournament's days."""
        return self.value(step, league).urgent

    def mail(self, step: str, league=None) -> str:
        """``ONCE``, ``DIGEST`` or ``NEVER``."""
        return self.value(step, league).mail

    def now_window(self, step: str, league=None) -> timedelta:
        """How long before its due time an item stands under Now."""
        own = self.value(step, league).now
        return self.before(NOW, league) if own is None else timedelta(minutes=own)

    def before(self, step: str, league=None) -> timedelta:
        return timedelta(minutes=self._number(step, league, BEFORE))

    def after(self, step: str, league=None) -> timedelta:
        return timedelta(seconds=self._number(step, league, AFTER))

    def limit(self, step: str, league=None) -> int:
        return self._number(step, league, LIMIT)

    def _number(self, step: str, league, key: str) -> int:
        kind = kinds()[step]
        if kind.number_key != key or kind.default is None:
            raise ValueError(f"The to-do {step!r} has no {key!r} number.")
        return self.value(step, league).number


def rows_of(tournament):
    """The to-do rows of ``tournament``, or the site's (None)."""
    return ReminderRule.objects.filter(tournament=tournament, category__startswith=PREFIX)


def editable_kinds(tournament, sport: str = "") -> list[TodoKind]:
    """What the settings page of ``tournament`` lists, or its part for ``sport`` (and a league of
    it); the site's page (None) lists all."""
    if sport:
        return [kind for kind in kinds().values() if kind.counts_in(sport)]
    return [kind for kind in kinds().values() if tournament is None or not kind.site]


def inherited(tournament, league=None, sport: str = "") -> dict[str, tuple[Value, str]]:
    """By step, the settings that count at a place without a row of its own, and where they come
    from: "Soccer", the tournament's name, "the site", or "" for the default in the code. The place
    is the site (``tournament`` None), a tournament, its leagues of ``sport``, or a ``league``. One
    query."""
    if tournament is None:
        return {step: (default_value(kind), "") for step, kind in kinds().items()}
    if league is not None:
        rules, above = TodoRules.load(tournament), {"sport": league.league_type}
    else:
        rules, above = TodoRules.load(tournament if sport else None), {}

    def source(row):
        if row is None:
            return ""
        if row.discipline:
            return str(League.Type(row.discipline).label)
        return "the site" if row.tournament_id is None else str(tournament)

    return {
        step: (rules.at(kind, **above), source(rules.row(kind, **above)))
        for step, kind in kinds().items()
    }


#: ``save_rule`` reads the row itself.
_READ = object()


def save_rule(
    tournament,
    step: str,
    value: Value,
    *,
    by,
    base: Value | None = None,
    league=None,
    sport="",
    row=_READ,
) -> None:
    """Store ``value`` for ``tournament`` (None: the site), for its leagues of ``sport``, or for
    ``league``. A value equal to the inherited one leaves no row, so the place follows a later
    change of the default. The caller holds the write lock and has checked what the page had read; ``base`` is the inherited value and
    ``row`` the place's own row (or None) if it has them too."""
    kind = kinds()[step]
    base = base or inherited(tournament, league, sport)[step][0]
    number = None if value.number is None else kind.clamp(value.number)
    value = replace(value, on=value.on or bool(kind.always), number=number)
    if row is _READ:
        row = (
            rows_of(tournament)
            .filter(category=kind.category, league=league, team=None, discipline=sport, item_key="")
            .first()
        )
    # A to-do that is off keeps nothing else.
    if value == base or (not value.on and not base.on):
        if row is not None:
            row.delete()
        return
    entry = {kind.number_key: value.number, NOW_FROM: value.now, MAIL: value.mail}
    reminders = [{k: v for k, v in entry.items() if k and v is not None}] if value.on else []
    if row is None:
        row = ReminderRule(
            tournament=tournament, category=kind.category, league=league, discipline=sport
        )
    elif row.reminders == reminders:
        return
    row.reminders, row.set_by = reminders, by
    row.save()
