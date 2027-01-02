"""The to-do engine (#386): what is left to do in each league, from setup to winners.

One list per league (and one tournament-wide group for what no league owns). Each sport
adds its items through a provider in ``<sport>/todo.py``; this module holds the types, the
shared loading (:class:`TodoContext`, a constant number of queries per tournament), the
urgency buckets and :func:`next_step`, the one primary action.

Items are told apart by state: open, done, and dismissed (a host decided not to do it).
Dismissals are stored per tournament (:class:`core.models.TodoDismissal`).
"""

from __future__ import annotations

import hashlib
import importlib
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta, tzinfo
from enum import IntEnum
from functools import cached_property
from zoneinfo import ZoneInfo

from django.db import transaction
from django.db.models import Count
from django.utils import timezone

from core.activity.audit import audit_context
from core.archive import lock_tournament
from core.models import League, Stage, Team, TodoDismissal, Tournament
from core.roles import Cap
from core.setup.todo_rules import TodoRules, kind_of

#: Phases: setup items come first, then each stage in order (see the providers).
PHASE_SETUP = 0
PHASE_STAGES = 100
PHASE_STAGE_STEP = 10


class Urgency(IntEnum):
    OVERDUE = 0
    NOW = 1
    TODAY = 2
    #: Work for the event's days (results, once matches run), before it starts or as it runs.
    DURING_EVENT = 3
    BEFORE_EVENT = 4
    NO_DATE = 5


URGENCY_LABELS = {
    Urgency.OVERDUE: "Overdue",
    Urgency.NOW: "Now",
    Urgency.TODAY: "Today",
    Urgency.DURING_EVENT: "During the tournament",
    Urgency.BEFORE_EVENT: "Before the tournament",
    Urgency.NO_DATE: "No date",
}


class State:
    OPEN = "open"
    DONE = "done"
    DISMISSED = "dismissed"


@dataclass(frozen=True)
class TodoItem:
    key: str  # stable across requests; the dismissal is stored under it
    league: League | None  # None: tournament-wide
    stage: Stage | None
    phase: int
    title: str
    hint: str
    url: str | None
    cap: Cap | None  # what it takes to do it; None: anyone who sees the list
    required: bool
    due: datetime | None
    done: bool
    #: Machine name of the step ("generate_fixtures", "swiss_round", "advance", ...).
    step: str = ""
    #: False while something earlier blocks it; such an item is never the next step.
    ready: bool = True
    #: What a not-ready item waits for, as the end of "held back until ...": "Swiss is over".
    waits_for: str = ""
    dismissed: bool = False
    #: Who dismissed it last (empty when the account is gone), and when.
    dismissed_by: str = field(default="", compare=False, repr=False)
    dismissed_at: datetime | None = field(default=None, compare=False, repr=False)
    #: When set, the item's dismissal is stored under these keys instead of ``key``, and the item
    #: is dismissed while every one of them is. A clash notice has one per clash, so it stays
    #: dismissed when one of its clashes goes away, and comes back with a new one.
    covers: tuple[str, ...] = field(default=(), compare=False, repr=False)
    #: Whoever sees the item may dismiss it: ``covers`` name the viewer, so it hides from nobody
    #: else. Without it an item of no league is the hosts' to dismiss.
    own_dismissal: bool = field(default=False, compare=False, repr=False)
    #: Belongs to the event's running (results), not to the set-up before it.
    during_event: bool = False
    #: Requires a decision on its own page, even when the dashboard card is folded.
    requires_confirmation: bool = False
    #: Something is held back until a person allows it: its dismissal is that clearance.
    clearance: bool = field(default=False, compare=False, repr=False)
    #: The tournament's zone, for "Today" (the local calendar day).
    tz: tzinfo = field(default=UTC, compare=False, repr=False)
    #: When what it is about happened ("a goal arrived"); None: not known.
    since: datetime | None = field(default=None, compare=False, repr=False)
    #: Due within this long counts as "now": the tournament's setting.
    now_window: timedelta = field(default=timedelta(hours=4), compare=False, repr=False)
    #: Switched off, or not there yet, by the tournament's settings (``core.setup.todo_rules``): no
    #: list shows it. The next step of a league and a stage still leads there.
    hidden: bool = field(default=False, compare=False, repr=False)
    #: A schedule clash notice the row shows instead of its title (``components/clash_notice.html``).
    notice: object | None = field(default=None, compare=False, repr=False)
    #: The leagues an item of no league counts for (a volunteer to-do: the leagues the
    #: application wishes for), in tournament order, every league of ``sports`` included.
    #: ``league`` stays None, so who sees, does and dismisses it is unchanged.
    leagues: tuple[League, ...] = field(default=(), compare=False, repr=False)
    #: The sport of an item of no league that only that sport's staff can do ("No interviewers
    #: for soccer"): ``cap`` is asked there. None: in any sport.
    cap_sport: str | None = field(default=None, compare=False, repr=False)
    #: The sports such an item names without one of their leagues (a Referee wish: soccer).
    sports: tuple[str, ...] = field(default=(), compare=False, repr=False)

    @property
    def covers_digest(self) -> str:
        """What ``covers`` names, for a form to send back: a clearance is given only for what the
        person saw."""
        return hashlib.sha256("\n".join(sorted(self.covers)).encode()).hexdigest()[:16]

    @property
    def tournament_wide(self) -> bool:
        """It counts for no league: the dashboard's "Whole tournament" rows."""
        return self.league is None and not self.leagues

    @property
    def league_ids(self) -> set[int]:
        """The ids of the leagues it counts for: the dashboard's League filter matches them."""
        if self.league is not None:
            return {self.league.pk}
        return {league.pk for league in self.leagues}

    @property
    def tags(self) -> list[tuple[str, str]]:
        """The row's league tags as ``(text, title)``: the league's code (its name on hover),
        one per league it counts for, one naming each of its ``sports`` (instead of their
        leagues); "Whole tournament" when it counts for no league."""
        if self.league is not None:
            return [(self.league.abbrev, self.league.name)]
        tags = [
            (league.abbrev, league.name)
            for league in self.leagues
            if league.league_type not in self.sports
        ]
        for sport in self.sports:
            label = League.Type(sport).label
            tags.append((label, f"Every {label} league"))
        return tags or [("Whole tournament", "")]

    @property
    def state(self) -> str:
        if self.done:
            return State.DONE
        return State.DISMISSED if self.dismissed else State.OPEN

    @property
    def state_label(self) -> str:
        return {
            State.OPEN: "To do",
            State.DONE: "Done",
            State.DISMISSED: "Cleared" if self.clearance else "Dismissed",
        }[self.state]

    @property
    def need_label(self) -> str:
        return "Needed" if self.required else "Optional"

    def urgency(self, now: datetime) -> Urgency:
        if self.due is None:
            return Urgency.NO_DATE
        if self.due < now:
            return Urgency.OVERDUE
        if self.due <= now + self.now_window:
            return Urgency.NOW
        if self.due.astimezone(self.tz).date() == now.astimezone(self.tz).date():
            return Urgency.TODAY
        if self.during_event:
            return Urgency.DURING_EVENT
        return Urgency.BEFORE_EVENT

    def actionable_by(self, staff) -> bool:
        return self.cap is None or self.cap in staff.caps(self.league, self.cap_sport)


@dataclass
class TodoSport:
    """What a sport adds: ``load`` reads its rows once per tournament, ``items`` builds a league's."""

    load: Callable[[TodoContext], object]
    items: Callable[[League, TodoContext], list[TodoItem]]
    #: The steps whose dismissals lapse once their problem is solved (``lapse_solved``). Their keys
    #: read ``league:<id>:<step>:...``.
    lapsing: frozenset[str] = frozenset()
    #: The items of these steps alone, for a context without ``data``.
    lapsing_items: Callable[[TodoContext], list[TodoItem]] | None = None


_SPORT_MODULES = {"soccer": "soccer.todo", "rescue": "rescue.todo"}


def sport_for(league_type: str) -> TodoSport | None:
    """The provider registered for a league type (imported on first use, like ``core.sports``)."""
    module = _SPORT_MODULES.get(league_type)
    return importlib.import_module(module).SPORT if module else None


@dataclass
class TodoContext:
    """Everything the providers read, loaded once for a tournament (or some of its leagues)."""

    tournament: Tournament
    now: datetime
    staff: object
    leagues: list[League]
    stages_by_league: dict[int, list[Stage]]
    team_counts: dict[int, int]
    dismissed: dict[str, TodoDismissal]
    tz: tzinfo
    #: False: stage steps only (Progress's Next), so the setup rows are not even read.
    setup: bool = True
    data: dict[str, object] = field(default_factory=dict)
    #: The viewer's account: the volunteer items (``core.people.todo``) are the applications,
    #: enquiries and notices it may act on. None: no volunteer items.
    user: object = None

    @classmethod
    def load(
        cls,
        tournament,
        *,
        staff,
        now=None,
        leagues: Iterable[League] | None = None,
        setup: bool = True,
        user=None,
        data: bool = True,
    ):
        """``data=False`` leaves out what the providers read (``lapsing_items`` read their own)."""
        now = now or timezone.now()
        leagues = list(
            leagues if leagues is not None else tournament.leagues.order_by("order", "name")
        )
        league_ids = [league.pk for league in leagues]
        stages_by_league = defaultdict(list)
        for stage in (
            Stage.objects.filter(league_id__in=league_ids)
            .select_related("soccer_config")
            .order_by("league_id", "order")
        ):
            stages_by_league[stage.league_id].append(stage)
        team_counts = (
            dict(
                Team.objects.filter(league_id__in=league_ids)
                .values_list("league_id")
                .annotate(n=Count("pk"))
                .order_by()
            )
            if setup
            else {}
        )
        ctx = cls(
            tournament=tournament,
            now=now,
            staff=staff,
            leagues=leagues,
            stages_by_league=stages_by_league,
            team_counts=team_counts,
            dismissed={row.key: row for row in TodoDismissal.objects.filter(tournament=tournament)},
            tz=_zone(tournament),
            setup=setup,
            user=user,
        )
        if not data:
            return ctx
        for league_type in {league.league_type for league in leagues}:
            sport = sport_for(league_type)
            if sport is not None:
                ctx.data[league_type] = sport.load(ctx)
        if setup:
            from documents import todo as documents_todo

            ctx.data["documents"] = documents_todo.load(ctx)
            from interviews import todo as interviews_todo

            ctx.data["interviews"] = interviews_todo.load(ctx)
            from inspection import todo as inspection_todo

            ctx.data["inspection"] = inspection_todo.load(ctx)
        return ctx

    @cached_property
    def rules(self) -> TodoRules:
        """The tournament's to-do settings: which kinds are on, and their numbers."""
        return TodoRules.load(self.tournament)

    @property
    def event_start(self) -> datetime:
        """Midnight of the tournament's first day, in its zone: when setup falls due."""
        return datetime.combine(self.tournament.start_date, time.min, tzinfo=self.tz)

    def item(self, **kwargs) -> TodoItem:
        """A :class:`TodoItem` in this tournament's zone, dismissed if its key is, or, for an item
        with ``covers``, if every one of those keys is."""
        done = kwargs.get("done", False)
        rows = [self.dismissed.get(key) for key in kwargs.get("covers") or (kwargs["key"],)]
        # A setup step is never dismissed: the banner and the badge count it (V5-12).
        dismissed = all(rows) and not done and not kwargs["key"].startswith("wizard:")
        if dismissed:
            last = max(rows, key=lambda row: row.dismissed_at)
            kwargs["dismissed_by"] = self._account_names.get(last.dismissed_by_id, "")
            kwargs["dismissed_at"] = last.dismissed_at
        # Its kind has the settings (``core.setup.todo_rules``), so no item goes without.
        step, league = kwargs["step"], kwargs["league"]
        return TodoItem(
            tz=self.tz,
            now_window=self.rules.now_window(step, league),
            hidden=not self.rules.on(step, league)
            or not (
                done
                or self.rules.appears(
                    step, league, kwargs.get("due"), self.now, kwargs.get("since")
                )
            ),
            dismissed=dismissed,
            **kwargs,
        )

    @cached_property
    def _account_names(self) -> dict[int, str]:
        from core.people.seats import user_names

        return user_names(
            self.tournament, {row.dismissed_by_id for row in self.dismissed.values()} - {None}
        )


def _zone(tournament) -> tzinfo:
    try:
        return ZoneInfo(tournament.timezone)
    except Exception:  # unknown zone name: fall back rather than break the page
        return UTC


def league_todo(league: League, *, ctx: TodoContext) -> list[TodoItem]:
    """The league's items in the order they come up (shared tournament items included)."""
    sport = sport_for(league.league_type)
    items = sport.items(league, ctx) if sport else []
    if "documents" in ctx.data:
        from documents import todo as documents_todo

        items += documents_todo.items(league, ctx)
    if "interviews" in ctx.data:
        from interviews import todo as interviews_todo

        items += interviews_todo.items(league, ctx)
    if "inspection" in ctx.data:
        from inspection import todo as inspection_todo

        items += inspection_todo.items(league, ctx)
    return sorted(items, key=lambda item: item.phase)


def tournament_todo(
    tournament, *, staff, user=None, now=None, ctx: TodoContext | None = None
) -> dict[League | None, list[TodoItem]]:
    """``{league: items}`` for the dashboard; ``None`` holds the items no single league owns."""
    ctx = ctx or TodoContext.load(tournament, staff=staff, now=now, user=user)
    grouped: dict[League | None, list[TodoItem]] = {}
    shared: dict[str, TodoItem] = {}
    from core.setup import wizard

    # The wizard's steps are host to-dos: for anyone else the league's own item stays (V5-26).
    host = ctx.staff is None or Cap.TOURNAMENT_SETTINGS in ctx.staff.caps()
    for league in ctx.leagues:
        own = []
        for item in league_todo(league, ctx=ctx):
            if item.league is None:
                shared.setdefault(item.key, item)
            elif not (host and wizard.covers_league_item(ctx, item.key)):
                own.append(item)
        grouped[league] = own
    if ctx.setup:
        # The setup wizard's steps are to-dos too (S20); a skipped step's stays open.
        from core.setup import wizard

        for item in wizard.todo_items(ctx):
            shared.setdefault(item.key, item)
        from core.people import todo as volunteer_todo

        for item in volunteer_todo.items(ctx):
            shared.setdefault(item.key, item)
        from core.calendar import screen_todo

        for item in screen_todo.items(ctx):
            shared.setdefault(item.key, item)
    if shared:
        grouped = {None: sorted(shared.values(), key=lambda item: item.phase), **grouped}
    return grouped


def lapse_solved(tournament, now) -> int:
    """Delete the dismissals of problems that are solved, so that the same problem comes back when
    it happens again: the reason why somebody lived with it may not hold any more. Part of the
    timed work (``generate_regular_notifications``), as opening a page writes nothing and not
    everybody's page has every item. With nothing dismissed it is one query.

    Live scores take the tournament's lock for every event, so the problems are read without it,
    and only a delete takes it. A problem that comes back in between was gone, so its dismissal
    lapses all the same."""
    sports = {kind: sport for kind in _SPORT_MODULES if (sport := sport_for(kind)).lapsing}
    steps = frozenset().union(*(sport.lapsing for sport in sports.values()))
    dismissed = [
        row
        for row in TodoDismissal.objects.filter(tournament=tournament)
        if row.key.startswith("league:") and row.key.split(":")[2] in steps
    ]
    if not dismissed:
        return 0
    unsolved = set()
    for league_type, sport in sports.items():
        ctx = TodoContext.load(
            tournament,
            staff=None,
            now=now,
            leagues=tournament.leagues.filter(league_type=league_type),
            setup=False,
            data=False,
        )
        for item in sport.lapsing_items(ctx):
            unsolved.update(item.covers or (item.key,))
    solved = [row.pk for row in dismissed if row.key not in unsolved]
    if not solved:
        return 0
    with (
        transaction.atomic(),
        audit_context(additional_data={"reason": "The to-do no longer applies."}),
    ):
        lock_tournament(tournament.pk)
        rows = list(TodoDismissal.objects.filter(pk__in=solved))  # not those undone meanwhile
        for row in rows:
            row.delete()  # one by one, so each reaches the audit trail
    return len(rows)


def visible_items(items: Iterable[TodoItem], staff) -> list[TodoItem]:
    """What ``staff`` sees: what they can do, plus (muted, "Ask a host") the rest for people
    who run the league. A scorekeeper sees only their own items."""
    return [
        item
        for item in items
        if not item.hidden
        and (item.actionable_by(staff) or _coordinates(staff, item.league, item.cap_sport))
    ]


def _coordinates(staff, league, sport) -> bool:
    caps = staff.caps(league, sport)
    return Cap.LEAGUE_CONFIGURE in caps or Cap.SCHEDULE_EDIT in caps


def next_step(items: Iterable[TodoItem], staff) -> TodoItem | None:
    """The earliest open, required item the user can act on and nothing blocks."""
    candidates = [
        item
        for item in items
        if item.state == State.OPEN and item.required and item.ready and item.actionable_by(staff)
    ]
    return min(candidates, key=lambda item: item.phase, default=None)


def tournament_next_step(
    grouped: dict, staff, now: datetime, *, skip: Iterable[str] = ()
) -> TodoItem | None:
    """The most urgent next step across leagues (ties go to the earlier phase)."""
    skip = set(skip)
    candidates = [
        item
        for items in grouped.values()
        for item in items
        if item.step not in skip and next_step([item], staff) is not None
    ]
    return min(candidates, key=lambda item: (item.urgency(now), item.phase), default=None)


def stage_step(items: Iterable[TodoItem], stage: Stage, staff) -> TodoItem | None:
    """The progression step (next round, Advance, Final ranking) a stage's row links to."""
    mine = [
        item
        for item in items
        if item.stage is not None and item.stage.pk == stage.pk and item.step in PROGRESSION_STEPS
    ]
    step = next_step(mine, staff)
    if step is None:
        # A finished league keeps a plain link to its final ranking, though it is done.
        step = next(
            (
                i
                for i in mine
                if i.step == "publish_final_ranking" and i.done and i.actionable_by(staff)
            ),
            None,
        )
    return step


PROGRESSION_STEPS = frozenset({"swiss_round", "advance", "publish_final_ranking"})


def group_by_urgency(items: Iterable[TodoItem], now: datetime) -> list[tuple[Urgency, list]]:
    """Open items bucketed by urgency, most urgent first; empty buckets left out."""
    buckets: dict[Urgency, list[TodoItem]] = defaultdict(list)
    for item in items:
        if item.state == State.OPEN:
            buckets[item.urgency(now)].append(item)
    return [(urgency, buckets[urgency]) for urgency in Urgency if buckets[urgency]]


def split_by_state(items: Iterable[TodoItem]) -> dict[str, list[TodoItem]]:
    """``{"open": [...], "done": [...], "dismissed": [...]}``; each state has its own list."""
    out = {State.OPEN: [], State.DONE: [], State.DISMISSED: []}
    for item in items:
        out[item.state].append(item)
    return out


def all_done(items: Iterable[TodoItem]) -> bool:
    """True when every item is done. A dismissed item is not done: it keeps the list on the
    dashboard (in its own section, so it can be undone)."""
    items = list(items)
    return bool(items) and all(item.state == State.DONE for item in items)


# --- What the panels show ---------------------------------------------------------------


def can_dismiss(staff, item: TodoItem) -> bool:
    """Hosts dismiss anywhere; a committee member only in leagues of their own sport.

    Items no league owns (referees, rescue fields and rounds) stay host-only, except those whose
    dismissal is the viewer's own (``TodoItem.own_dismissal``). The check is the league's
    ``league.configure`` capability, which a committee holds per sport.
    """
    if item.requires_confirmation or item.key.startswith("wizard:"):
        return False  # Only the owning workflow can resolve this item.
    if item.own_dismissal:
        return Cap.LEAGUE_CONFIGURE in staff.caps()  # what the dismiss view itself asks for
    if item.league is None:
        return Cap.TOURNAMENT_SETTINGS in staff.caps()
    return Cap.LEAGUE_CONFIGURE in staff.caps(item.league)


@dataclass(frozen=True)
class TodoRow:
    """One line of a panel: the item, whether this user can do it, and its due text."""

    item: TodoItem
    actionable: bool
    due_text: str
    can_dismiss: bool = False
    #: The kind whose settings the viewer may change: the row links to its line.
    settings: str = ""


@dataclass
class TodoPanel:
    """An item list split by state: open ones grouped by urgency, then done, then dismissed."""

    groups: list[tuple[Urgency, str, list[TodoRow]]]
    done: list[TodoRow]
    dismissed: list[TodoRow]
    open_count: int
    #: The event has begun: "Before the event" reads "Later".
    started: bool = False
    #: Open items that cannot be done yet, kept out of ``groups``: ``[(waits for, rows)]``.
    held_back: list[tuple[str, list[TodoRow]]] = field(default_factory=list)

    @property
    def needed_count(self) -> int:
        """Open required rows the viewer can act on: the count a collapsed dashboard card shows."""
        return sum(
            1
            for _urgency, _label, rows in self.groups
            for row in rows
            if row.item.required and row.actionable
        )

    @property
    def held_count(self) -> int:
        return sum(len(rows) for _, rows in self.held_back)

    @property
    def held_line(self) -> str:
        """ "3 to-dos held back until Swiss is over": one quiet line over the held-back items."""
        n = self.held_count
        what = [waits or "an earlier step is done" for waits, _ in self.held_back]
        until = f" until {'; '.join(what)}"
        return f"{n} to-do{'s' if n != 1 else ''} held back{until}"

    @property
    def all_done(self) -> bool:
        return not self.open_count and not self.dismissed and bool(self.done)

    @property
    def empty(self) -> bool:
        return not (self.open_count or self.done or self.dismissed)


def _due_text(item: TodoItem, now: datetime) -> str:
    if item.due is None or item.due == now:  # due as long as it exists: no time to name
        return ""
    local, today = item.due.astimezone(item.tz), now.astimezone(item.tz).date()
    if local.date() < today:
        return f"overdue since {local:%a} {local.day} {local:%b}"
    if local.date() == today:
        if local.time() == time.min:
            return "overdue since today" if local < now.astimezone(item.tz) else "due today"
        if local < now.astimezone(item.tz):
            return f"overdue since today {local:%H:%M %Z}"
        return f"due today {local:%H:%M %Z}"
    if local.time() == time.min:
        return f"due {local:%a} {local.day} {local:%b}"
    return f"due {local:%a} {local.day} {local:%b %H:%M %Z}"


def _group_order(items: list[TodoItem]) -> list[TodoItem]:
    """One urgency group's order: needed before optional (a stable sort, so the order otherwise
    stays); then the volunteer items, in the places they hold, by due time, soonest first. The
    setup items keep their order."""
    from core.people.todo import is_volunteer_item  # the people app builds on this module

    items = sorted(items, key=lambda i: not i.required)
    places = [n for n, item in enumerate(items) if is_volunteer_item(item)]
    by_due = sorted((items[n] for n in places), key=lambda i: (i.due is None, i.due))
    for n, item in zip(places, by_due, strict=True):
        items[n] = item
    return items


def build_panel(
    items: Iterable[TodoItem],
    *,
    staff,
    now: datetime,
    started: bool = False,
    read_only: bool = False,
) -> TodoPanel:
    """The panel for what ``staff`` may see (:func:`visible_items`)."""
    shown = visible_items(items, staff)

    hosts = not read_only and Cap.TOURNAMENT_SETTINGS in staff.caps()

    def row(item):
        return TodoRow(
            item,
            item.actionable_by(staff),
            _due_text(item, now),
            can_dismiss=not read_only and can_dismiss(staff, item),
            settings=kind.step if hosts and (kind := kind_of(item.step)) else "",
        )

    parts = split_by_state(shown)
    # Items that depend on something not finished are not listed; one line expands them.
    held: dict[str, list[TodoItem]] = defaultdict(list)
    for item in parts[State.OPEN]:
        if not item.ready:
            held[item.waits_for].append(item)
    listed = [item for item in parts[State.OPEN] if item.ready]
    groups = [
        (urgency, URGENCY_LABELS[urgency], [row(i) for i in _group_order(rows)])
        for urgency, rows in group_by_urgency(listed, now)
    ]
    return TodoPanel(
        groups=groups,
        done=[row(i) for i in parts[State.DONE]],
        dismissed=[row(i) for i in parts[State.DISMISSED]],
        open_count=len(parts[State.OPEN]),
        started=started,
        held_back=[(waits, [row(i) for i in rows]) for waits, rows in held.items()],
    )
