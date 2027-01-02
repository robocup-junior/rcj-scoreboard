"""The volunteers' duties on the tournament's to-do list (``core.people.todo``): someone assigned
to two things at the same time, someone on duty outside the hours they gave, and a calendar item
that starts soon with seats still empty.

Each condition is read with the code the calendar reads it with:

- two things at the same time: a person on a calendar item that keeps people busy
  (``core.team_events.service._blocking``), refereeing a match (with an account or without) or
  on a Rescue run (``core.calendar.busy.holds``), where two of them overlap
  (``core.team_events.overlaps``). A match or run already played is over for its people,
  whatever its slot says. Two matches of one referee are Soccer's to-do, and a pair with a
  pending run not yet due that they judge is Rescue's (its clash to-do), so neither makes an
  item here;
- outside their hours: a person on a calendar item or a Rescue run that no window of the hours
  they gave (``core.PersonAvailability``) holds whole (``core.people.availability.within_hours``,
  the rule of a referee's matches). Someone who gave no hours is never outside them, and a
  referee's matches are Soccer's to-do. The item names the person, their hours and their page,
  so a committee gets it only for the people whose page it may open
  (``core.people.applications.people_in_scope``);
- short of people: a calendar item that starts within the set time (``ctx.rules.before``) with
  a seat of its category's needs empty, counted as the calendar counts it
  (``core.calendar.feed.FeedContext.people``: ``core.people.seats.staffing``).

Who is on a calendar item are its seat rows (``core.people.seats``), on a run its ``RunPerson``
rows. Only what has not ended counts, and never an interview the interviews' Schedule step made
(the interviews have to-dos of their own). The organizers see every item (those who manage the
volunteers, and the hosts, who change any calendar item); a sport's committee sees those about a
match, a run or a calendar item of its leagues (``Cap.SCHEDULE_EDIT``, what the calendar asks to
move them), and a calendar item for the whole competition is none of theirs.

One item per person, or per calendar item when it is short of people, due when the first of its
things starts. Each overlap, each duty outside the hours and each empty seat is a cover of its
own: a dismissed item stays dismissed when one of them goes away and comes back with a new one.
Each source reads a fixed number of queries, however many people and items there are.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from functools import cached_property

from django.db.models import Q

from core.calendar.busy import holds
from core.people import seats
from core.people.applications import people_in_scope
from core.people.availability import within_hours
from core.people.models import PersonAvailability
from core.people.todo import _day, _item
from core.roles import Cap
from core.setup.todo import TodoContext
from core.setup.todo_rules import VOLUNTEERS, TodoKind
from core.team_events.categories import categories_of
from core.team_events.feed import _seated
from core.team_events.models import TeamEvent
from core.team_events.overlaps import _clash
from core.team_events.service import _blocking, event_league_ids, is_host

OVERLAPS = "volunteer_overlaps"
HOURS = "volunteer_hours"
STAFFING = "volunteer_staffing"
KINDS = (
    TodoKind(
        OVERLAPS,
        "A volunteer is assigned to two things at the same time",
        VOLUNTEERS,
        due="the first of them starts",
    ),
    TodoKind(
        HOURS,
        "A volunteer is on duty outside the hours they gave",
        VOLUNTEERS,
        due="the duty starts",
    ),
    TodoKind(
        STAFFING,
        "A calendar item that starts soon is short of people",
        VOLUNTEERS,
        before=1440,
        lowest=60,
        highest=10080,
        unit="the item starts",
    ),
)
#: Things a hint names at most; the rest are counted.
_NAMED = 3


def items(ctx: TodoContext, viewer):
    """``(since, item)`` of the duties the viewer (``core.people.todo._Viewer``) sees."""
    scope = _Scope(ctx, viewer)
    if not scope.some:
        return  # most staff (scorers, referees) see none: nothing is read for them
    found = _Found(ctx, viewer)
    for step, source in ((OVERLAPS, _overlaps), (HOURS, _hours), (STAFFING, _staffing)):
        if ctx.rules.on(step):
            yield from source(ctx, viewer, scope, found)


@dataclass(frozen=True)
class _Duty:
    """A calendar item (``ref`` ``e<pk>``), a match (``m<pk>``) or a Rescue run (``r<pk>``)."""

    ref: str
    name: str
    start: datetime
    end: datetime
    url: str
    #: Empty for a calendar item for the whole competition: no committee's own.
    league_ids: frozenset[int] = frozenset()


class _Scope:
    """Which duties the viewer sees (the module docstring)."""

    def __init__(self, ctx: TodoContext, viewer):
        self.all = Cap.TOURNAMENT_VOLUNTEERS_MANAGE in ctx.staff.caps() or is_host(ctx.staff)
        self.some = self.all or Cap.SCHEDULE_EDIT in ctx.staff.caps()
        self._ctx, self._viewer = ctx, viewer

    @cached_property
    def mine(self) -> set[int]:
        """The leagues whose calendar the viewer changes."""
        caps = self._ctx.staff.caps
        return {lg.pk for lg in self._viewer.leagues if Cap.SCHEDULE_EDIT in caps(lg)}

    def owns(self, duty: _Duty) -> bool:
        return self.all or bool(duty.league_ids & self.mine)

    def sees(self, *duties: _Duty) -> bool:
        return any(self.owns(duty) for duty in duties)


class _Found:
    """What the sources read, each part once and only when a source asks for it."""

    def __init__(self, ctx: TodoContext, viewer):
        self.ctx, self.viewer, self.tournament = ctx, viewer, ctx.tournament
        #: ``{"referee-<pk>": name}`` of the referees without an account that ``who`` and
        #: ``match_seats`` came across.
        self.no_account: dict[str, str] = {}

    @cached_property
    def events(self) -> list[TeamEvent]:
        """The calendar items that have not ended, not cancelled and not interviews."""
        return list(
            TeamEvent.objects.filter(
                tournament=self.tournament,
                status=TeamEvent.Status.SCHEDULED,
                ends_at__gt=self.ctx.now,
            )
            # The interviews: those the Schedule step made, and any other of the category.
            .exclude(Q(kind=TeamEvent.Kind.INTERVIEW) | Q(interview_sources__isnull=False))
            .prefetch_related(
                "leagues",
                "teams",
                # What the calendar reads its seats from (``core.team_events.feed``).
                "teameventuser_set",
                "teameventreferee_set__referee__person",
            )
            .order_by("starts_at", "pk")
        )

    @cached_property
    def seated(self) -> dict[int, list[tuple[str, seats.SeatPerson]]]:
        return _seated(self.tournament, self.events)

    @cached_property
    def event_duties(self) -> dict[int, _Duty]:
        out = {}
        for event in self.events:
            league_ids = (
                frozenset()
                if event.is_competition_wide
                else frozenset(
                    event_league_ids(
                        event,
                        leagues=self.viewer.leagues,
                        team_league_ids={team.league_id for team in event.teams.all()},
                    )
                )
            )
            out[event.pk] = _Duty(
                f"e{event.pk}",
                event.name,
                event.starts_at,
                event.ends_at,
                self.viewer.url("team_event_edit", pk=event.pk),
                league_ids,
            )
        return out

    @cached_property
    def blocking(self) -> set[int]:
        """The calendar items that keep their people busy."""
        return set(_blocking(self.tournament, self.ctx.now, None).values_list("pk", flat=True))

    @cached_property
    def referees(self) -> dict[int, object]:
        """``{referee id: Person}`` of the referees seated on the calendar items."""
        return {
            row.referee_id: row.referee.person
            for event in self.events
            for row in event.teameventreferee_set.all()
        }

    def event_seats(self, events=None):
        """``(duty, seat key, role)`` of every seat on the calendar items (of ``events`` pks)."""
        for event_id, rows in self.seated.items():
            if events is None or event_id in events:
                duty = self.event_duties[event_id]
                for role, person in rows:
                    yield duty, person.key, role

    def who(self, key: str) -> int | str | None:
        """The human on the seat ``key``: their account id, or ``referee-<pk>`` for a referee
        without an account."""
        kind, pk = seats.split_key(key) or ("", None)
        if kind != "referee":
            return pk
        person = self.referees[pk]
        return person.user_id or self._no_account(pk, person.first_name, person.last_name)

    def _no_account(self, referee_id: int, first: str, last: str) -> str:
        key = f"referee-{referee_id}"
        self.no_account[key] = f"{first} {last}".strip()
        return key

    @cached_property
    def holds(self):
        """The matches and runs that have not ended, with someone on them."""
        return [
            hold
            for hold in holds(self.tournament, self.ctx.now, None, everything=True)
            if hold.user_ids or hold.referee_ids
        ]

    @cached_property
    def match_seats(self) -> list[tuple[_Duty, int | str, str]]:
        """``(duty, who, role)`` of the referees in the matches (``who`` as :meth:`who`)."""
        from soccer.models import Match, Referee

        matches = [hold for hold in self.holds if hold.kind == "match"]
        if not matches:
            return []
        leagues, played = {}, set()
        for pk, league_id, status in Match.objects.filter(
            pk__in=[hold.pk for hold in matches]
        ).values_list("pk", "stage__league_id", "status"):
            leagues[pk] = league_id
            if status in Match.REPORTED_STATUSES:
                played.add(pk)
        alone = {
            pk: self._no_account(pk, first, last)
            for pk, first, last in Referee.objects.filter(
                pk__in=set().union(*(hold.referee_ids for hold in matches)),
                person__user__isnull=True,
            ).values_list("pk", "person__first_name", "person__last_name")
        }
        out = []
        for hold in matches:
            if hold.pk in played:
                continue  # played or forfeited before its slot ends: its referees are free
            duty = _Duty(
                f"m{hold.pk}",
                f"match {hold.label}",
                hold.start,
                hold.end,
                self._calendar(hold.start),
                frozenset({leagues[hold.pk]}),
            )
            on = sorted(hold.user_ids)
            on += [alone[pk] for pk in sorted(hold.referee_ids) if pk in alone]
            out += [(duty, who, seats.REFEREE) for who in on]
        return out

    @cached_property
    def run_seats(self) -> list[tuple[_Duty, int, str, bool]]:
        """``(duty, user id, role, pending)`` of the people on the runs not played yet (a
        running one still holds its judge)."""
        from rescue.models import RescueRun, RunPerson

        runs = {hold.pk: hold for hold in self.holds if hold.kind == "run"}
        if not runs:
            return []
        out = []
        for run_id, user_id, role, status, league_id in RunPerson.objects.filter(
            run_id__in=list(runs),
            run__status__in=(RescueRun.Status.PENDING, RescueRun.Status.RUNNING),
        ).values_list("run_id", "user_id", "role", "run__status", "run__stage__league_id"):
            hold = runs[run_id]
            duty = _Duty(
                f"r{run_id}",
                hold.label,
                hold.start,
                hold.end,
                self._calendar(hold.start),
                frozenset({league_id}),
            )
            out.append((duty, user_id, role, status == RescueRun.Status.PENDING))
        return out

    @cached_property
    def hours(self) -> dict[int, tuple[str, int | None, list]]:
        """``{person id: (name, user id, [(start, end)])}`` of everyone who gave hours."""
        out: dict[int, tuple[str, int | None, list]] = {}
        for person_id, user_id, first, last, start, end in PersonAvailability.objects.filter(
            person__tournament=self.tournament
        ).values_list(
            "person_id",
            "person__user_id",
            "person__first_name",
            "person__last_name",
            "starts_at",
            "ends_at",
        ):
            out.setdefault(person_id, (f"{first} {last}".strip(), user_id, []))[2].append(
                (start, end)
            )
        return out

    def _calendar(self, when: datetime) -> str:
        """The calendar on the day of ``when``: where a match or a run is moved."""
        return f"{self.viewer.url('calendar')}?day={when.astimezone(self.ctx.tz).date():%Y-%m-%d}"


def _span(ctx: TodoContext, start: datetime, end: datetime) -> str:
    """``Sat 14 Mar 10:00-11:00 GMT`` in the tournament's zone."""
    start, end = start.astimezone(ctx.tz), end.astimezone(ctx.tz)
    if start.date() == end.date():
        return f"{_day(ctx, start)} {start:%H:%M}-{end:%H:%M %Z}"
    return f"{_day(ctx, start)} {start:%H:%M %Z} to {_day(ctx, end)} {end:%H:%M %Z}"


def _days(ctx: TodoContext, duty: _Duty) -> tuple[datetime, datetime]:
    """The local midnights around the days ``duty`` touches."""
    first = datetime.combine(duty.start.astimezone(ctx.tz).date(), time(), tzinfo=ctx.tz)
    last = datetime.combine(duty.end.astimezone(ctx.tz).date(), time(), tzinfo=ctx.tz)
    return first, last + timedelta(days=1)


def _when(ctx: TodoContext, duty: _Duty) -> str:
    return f"{duty.name} ({_span(ctx, duty.start, duty.end)})"


def _named(parts: list[str]) -> str:
    more = len(parts) - _NAMED
    return "; ".join(parts[:_NAMED]) + (f"; and {more} more" if more > 0 else "")


def _leagues(viewer, duties) -> dict:
    """The ``leagues`` of an item about ``duties``: those of each that is not for everyone."""
    ids = set().union(*(duty.league_ids for duty in duties))
    return viewer.counts_for([lg for lg in viewer.leagues if lg.pk in ids], ())


def _overlaps(ctx: TodoContext, viewer, scope: _Scope, found: _Found):
    # {account id or "referee-<pk>": {ref: (duty, roles, pending run)}}
    jobs: dict[int | str, dict[str, tuple[_Duty, set[str], bool]]] = defaultdict(dict)

    def add(who, duty, role, pending=False):
        if who is not None:
            jobs[who].setdefault(duty.ref, (duty, set(), pending))[1].add(role)

    for duty, key, role in found.event_seats(found.blocking):
        add(found.who(key), duty, role)
    for duty, who, role in found.match_seats:
        add(who, duty, role)
    for duty, user_id, role, pending in found.run_seats:
        add(user_id, duty, role, pending)

    def judged(duty, roles, pending) -> bool:
        # Rescue's clash to-do, which lists a pending run until its start (``_to_come``).
        return pending and seats.JUDGE in roles and duty.start >= ctx.now

    clashes: dict[int | str, list[tuple[_Duty, _Duty]]] = {}
    for who, held in jobs.items():
        duties = sorted(held.values(), key=lambda job: (job[0].start, job[0].ref))
        pairs = []
        for i, (a, *a_seat) in enumerate(duties):
            if judged(a, *a_seat):
                continue
            for b, *b_seat in duties[i + 1 :]:
                if b.start >= a.end:
                    break  # by start: no later one overlaps ``a``
                if (
                    _clash(a.start, a.end, b.start, b.end)
                    and not a.ref[0] == b.ref[0] == "m"  # two matches: Soccer's to-do
                    and not judged(b, *b_seat)
                    and scope.sees(a, b)
                ):
                    pairs.append((a, b))
        if pairs:
            clashes[who] = pairs
    if not clashes:
        return
    accounts = [who for who in clashes if isinstance(who, int)]
    names = seats.user_names(ctx.tournament, accounts) | found.no_account

    def shown(duty) -> str:
        # A committee sees its own side of a pair; the other may be another sport's duty or a
        # calendar item its calendar does not show, so only its time is named.
        if scope.owns(duty):
            return _when(ctx, duty)
        return f"another duty ({_span(ctx, duty.start, duty.end)})"

    for who, pairs in clashes.items():
        first = pairs[0][0]
        # A calendar item the viewer may change, else the calendar on the day of the first.
        mine = [duty for pair in pairs for duty in pair if duty.ref[0] == "e" and scope.owns(duty)]
        yield (
            first.start,
            _item(
                ctx,
                "overlaps",
                who,
                title=f"{names.get(who, '')} is assigned to two things at the same time",
                # The viewer's own side first, so a hint never opens with "another duty".
                hint=_named(
                    [
                        f"{shown(a)} and {shown(b)}"
                        if scope.owns(a)
                        else f"{shown(b)} and {shown(a)}"
                        for a, b in pairs
                    ]
                )
                + ". Take them off one of them.",
                url=mine[0].url if mine else found._calendar(first.start),
                due=first.start,
                # One per overlap, the duties in time order.
                covers=tuple(f":{a.ref}-{b.ref}" for a, b in pairs),
                own_dismissal=True,
                **_leagues(viewer, [duty for pair in pairs for duty in pair if scope.owns(duty)]),
            ),
        )


def _hours(ctx: TodoContext, viewer, scope: _Scope, found: _Found):
    hours = found.hours
    if not hours:
        return
    by_user = {user_id: pk for pk, (_name, user_id, _w) in hours.items() if user_id is not None}
    # {person id: {ref: duty}}: a referee's matches are Soccer's to-do.
    duties: dict[int, dict[str, _Duty]] = defaultdict(dict)
    for duty, key, _role in found.event_seats():
        kind, pk = seats.split_key(key) or ("", None)
        person = found.referees[pk].pk if kind == "referee" else by_user.get(pk)
        if person in hours:
            duties[person][duty.ref] = duty
    for duty, user_id, _role, _pending in found.run_seats:
        if user_id in by_user:
            duties[by_user[user_id]][duty.ref] = duty
    found_outside = {}
    for person_id, held in duties.items():
        windows = hours[person_id][2]
        outside = sorted(
            (
                duty
                for duty in held.values()
                if not within_hours(windows, duty.start, duty.end) and scope.sees(duty)
            ),
            key=lambda duty: (duty.start, duty.ref),
        )
        if outside:
            found_outside[person_id] = outside
    # Their page and their hours: for organizers, and a committee for the people of its sports.
    shown = people_in_scope(ctx.staff, ctx.tournament, found_outside)
    for person_id, outside in found_outside.items():
        if person_id not in shown:
            continue
        name, _user, windows = hours[person_id]
        # Every window that covers part of a day of these duties, also one of several days.
        days = {_days(ctx, duty) for duty in outside}
        gave = [
            _span(ctx, start, end)
            for start, end in sorted(windows)
            if any(start < day_end and day_start < end for day_start, day_end in days)
        ]
        none = "that day" if len(days) == 1 else "those days"
        theirs = f"Their hours: {', '.join(gave)}." if gave else f"They gave no hours {none}."
        first = outside[0]
        yield (
            first.start,
            _item(
                ctx,
                "hours",
                person_id,
                title=f"{name} is on duty outside the hours they gave",
                hint=f"{_named([_when(ctx, duty) for duty in outside])}. {theirs} "
                "Change the duty or their hours.",
                url=viewer.url("person_edit", pk=person_id),
                due=first.start,
                covers=tuple(f":{duty.ref}" for duty in outside),
                own_dismissal=True,
                **_leagues(viewer, outside),
            ),
        )


def _staffing(ctx: TodoContext, viewer, scope: _Scope, found: _Found):
    until = ctx.now + ctx.rules.before(STAFFING)
    soon = [event for event in found.events if event.starts_at <= until]
    if not soon:
        return
    categories = {category.key: category for category in categories_of(ctx.tournament)}
    for event in soon:
        duty = found.event_duties[event.pk]
        if not scope.sees(duty):
            continue
        # As the calendar counts them (``core.team_events.feed``), without the "!" marks.
        rows = seats.staffing(
            seats.needs_of(categories.get(event.kind)), found.seated[event.pk], {}
        )
        short = [row for row in rows if row["missing"]]
        if not short:
            continue
        missing = sum(row["missing"] for row in short)
        yield (
            event.starts_at,
            _item(
                ctx,
                "staffing",
                event.pk,
                title=f"{event.name} needs {missing} more {'person' if missing == 1 else 'people'}",
                hint=f"It runs {_span(ctx, duty.start, duty.end)}. Empty seats: "
                + ", ".join(f"{row['label']} ({row['missing']})" for row in short)
                + ". Seat people on it.",
                url=duty.url,
                due=event.starts_at,
                # One per empty seat: it comes back when another seat empties, not when one fills.
                covers=tuple(
                    f":{row['role']}:{seat}"
                    for row in short
                    for seat in range(1, row["missing"] + 1)
                ),
                own_dismissal=True,
                **_leagues(viewer, [duty]),
            ),
        )
