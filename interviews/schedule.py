"""The Schedule tab's planner: put the interviews of the chosen interviews on the calendar.

``chunk`` and ``place_groups`` are pure functions over busy spans (unit-tested without a
database). ``preview`` reads the tournament, plans, and runs the calendar's own check on every
planned slot without writing anything. The page draws the slots on the calendar, where the host
may move them; ``apply`` reads the moved slots back and checks them again, or saves them as draft
calendar items.

A group is the teams that sit in one interview together (``teams_per_interview`` of them). Teams
of interviews with ``mix_leagues`` of the same sport, length and group size share one pool, so a
group may hold teams of several leagues. A group takes the earliest 5-minute aligned start, over
the days in order, where the room is free, every team is clear of its matches, runs and other
calendar items, and its assigned interviewers are not seated elsewhere.

A team that already has a scheduled calendar item of an interview (draft or published) is left
alone, unless the host replaces them: then drafts are deleted and published items cancelled.
"""

from __future__ import annotations

import datetime
import json
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import NamedTuple

from django.db import transaction

from core import audience as audience_module
from core import audience_readers
from core.calendar.availability import intersect_windows
from core.calendar.busy import holds
from core.calendar.component import plan_item
from core.calendar.hours import TournamentHours
from core.models import Field, Team, tournament_tz
from core.people.seats import INTERVIEWER
from core.team_events.models import TeamEvent
from core.team_events.plan import _busy
from core.team_events.planner import ALIGN_MINUTES, align_up
from core.team_events.service import RED_KINDS, _blocking, team_event_intervals
from core.team_events.writes import (
    probe_events,
    save_team_events,
    set_cancelled,
    transition_of,
)
from interviews.models import Interview, InterviewAssignment

Span = tuple[datetime.datetime, datetime.datetime]
STEP = datetime.timedelta(minutes=ALIGN_MINUTES)
NO_WINDOW = "no free time in the chosen window: "


@dataclass(frozen=True)
class Group:
    """Teams interviewed together. ``interviewers``: the accounts assigned to any of them."""

    interviews: tuple[int, ...]
    teams: tuple[int, ...]
    interviewers: tuple[int, ...]
    length: datetime.timedelta
    before: datetime.timedelta = datetime.timedelta()
    after: datetime.timedelta = datetime.timedelta()


@dataclass
class Busy:
    """What keeps things taken. ``games``: a team's matches and runs (kept clear by the buffers,
    at least the transition); ``items``: its other calendar items (kept clear by the transition)."""

    rooms: dict[int, list[Span]] = field(default_factory=dict)
    games: dict[int, list[Span]] = field(default_factory=dict)
    items: dict[int, list[Span]] = field(default_factory=dict)
    users: dict[int, list[Span]] = field(default_factory=dict)
    transition: datetime.timedelta = datetime.timedelta()
    user_names: dict[int, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Placed:
    group: Group
    room: int
    start: datetime.datetime
    end: datetime.datetime


@dataclass(frozen=True)
class Failed:
    group: Group
    reason: str


def chunk(entries: list[tuple[int, object]], size: int) -> list[list]:
    """Groups of ``size`` from ``(league id, item)`` entries: a league's full groups first, then
    the leftovers of every league together, so only those mix leagues. The last may be smaller."""
    by_league: dict[int, list] = {}
    for league, item in entries:
        by_league.setdefault(league, []).append(item)
    groups, rest = [], []
    for items in by_league.values():
        full = len(items) // size * size
        groups += [items[i : i + size] for i in range(0, full, size)]
        rest += items[full:]
    return groups + [rest[i : i + size] for i in range(0, len(rest), size)]


def _clash(a: Span, b: Span, pad_before=datetime.timedelta(), pad_after=datetime.timedelta()):
    """Do ``a`` and ``b`` overlap once ``b`` is widened by ``pad_before`` and ``pad_after``?"""
    return a[0] < b[1] + pad_after and b[0] - pad_before < a[1]


def _starts(windows: dict[int, list[Span]], length) -> list[tuple[datetime.datetime, int]]:
    """Every aligned ``(start, room)`` that fits a window, earliest first."""
    found = []
    for room, spans in windows.items():
        for first, last in spans:
            moment = align_up(first)
            while moment + length <= last:
                found.append((moment, room))
                moment += STEP
    return sorted(found)


def place_groups(
    groups: list[Group], windows: dict[int, list[Span]], busy: Busy
) -> tuple[list[Placed], list[Failed]]:
    """Place each group, in order, at the earliest start that nothing blocks. ``windows`` is
    ``{room id: open spans}``. A group nothing fits gets the reason in words."""
    taken_room = {room: list(busy.rooms.get(room, ())) for room in windows}
    taken_user: dict[int, list[Span]] = defaultdict(list)
    taken_team: dict[int, list[Span]] = defaultdict(list)
    starts: dict[datetime.timedelta, list] = {}
    placed, failed = [], []
    for group in groups:
        pad_before = max(group.before, busy.transition)
        pad_after = max(group.after, busy.transition)
        if group.length not in starts:
            starts[group.length] = _starts(windows, group.length)
        tally: Counter = Counter()
        culprit: Counter = Counter()
        found = None
        for start, room in starts[group.length]:
            span = (start, start + group.length)
            cause = who = None
            if any(_clash(span, b) for b in taken_room[room]):
                cause = "room"
            else:
                for team in group.teams:
                    if any(
                        _clash(span, b, pad_before, pad_after) for b in busy.games.get(team, ())
                    ):
                        cause = "games"
                    elif any(
                        _clash(span, b, busy.transition, busy.transition)
                        for b in (*busy.items.get(team, ()), *taken_team[team])
                    ):
                        cause = "items"
                    if cause:
                        break
                else:
                    for user in group.interviewers:
                        if any(
                            _clash(span, b) for b in (*busy.users.get(user, ()), *taken_user[user])
                        ):
                            cause, who = "user", user
                            break
            if cause is None:
                found = (start, room, span)
                break
            tally[cause] += 1
            if who is not None:
                culprit[who] += 1
        if found is None:
            failed.append(
                Failed(group, _reason(group, tally, culprit, busy, len(starts[group.length])))
            )
            continue
        start, room, span = found
        taken_room[room].append(span)
        for team in group.teams:
            taken_team[team].append(span)
        for user in group.interviewers:
            taken_user[user].append(span)
        placed.append(Placed(group, room, *span))
    return placed, failed


def _reason(group, tally, culprit, busy, candidates) -> str:
    if not candidates:
        minutes = int(group.length.total_seconds() // 60)
        return (
            f"{NO_WINDOW}the chosen rooms are closed, or open for less than {minutes} minutes, "
            "in the chosen days and times"
        )
    blockers = {k: n for k, n in tally.items() if k != "room"}
    if not blockers:
        return f"{NO_WINDOW}the chosen rooms are taken at every time"
    cause = max(blockers, key=blockers.get)
    if cause == "games":
        return f"{NO_WINDOW}matches or runs at every free room time"
    if cause == "items":
        return f"{NO_WINDOW}other calendar items of the teams at every free room time"
    user = culprit.most_common(1)[0][0]
    return f"interviewer {busy.user_names.get(user, 'someone')} is busy at every free room time"


# --- Reading and writing the tournament ------------------------------------------------

UNREADABLE = "The planned interviews could not be read. Preview again."


class PlanError(Exception):
    """The posted slots cannot be checked or saved; the message says why."""


@dataclass
class Slot:
    """A placed group as the page and the saver read it: one calendar item. ``warnings``: the
    calendar's check of it (``EventWarning``), filled by ``_mark``."""

    start: datetime.datetime
    end: datetime.datetime
    room: object
    teams: list
    interviewers: list
    interviews: list
    name: str
    warnings: list = field(default_factory=list)

    @property
    def level(self) -> str:
        """The calendar's colour of the check: red, amber or ok."""
        if any(w.kind in RED_KINDS for w in self.warnings):
            return "red"
        return "amber" if self.warnings else "ok"

    @property
    def reasons(self) -> list[str]:
        return list(dict.fromkeys(w.text for w in self.warnings))


@dataclass
class Plan:
    slots: list[Slot] = field(default_factory=list)
    unplaced: list[tuple[str, str]] = field(default_factory=list)  # (team or interview, reason)
    also: list[tuple[str, str]] = field(default_factory=list)  # (interview taken along, with which)
    kept: list[tuple[str, bool]] = field(default_factory=list)  # (team, published) left alone
    replaced: list[dict] = field(default_factory=list)  # the calendar items Schedule replaces
    calendar: dict = field(default_factory=dict)  # what ``preview``'s ``calendar`` read


def _groups(interviews, scheduled, assigned) -> tuple[list[Group], list, list, dict]:
    """The groups of the chosen interviews, the teams left out with their reason, the teams
    left alone because ``scheduled`` holds them, and ``{team id: Team}`` of the ones grouped."""
    pools: dict[tuple, list] = defaultdict(list)
    mixing_in_league: Counter = Counter()
    unplaced, kept, teams_by_id = [], [], {}
    league_ids = {interview.league_id for interview in interviews}
    teams_by_league: dict[int, list] = defaultdict(list)
    if league_ids:
        from core.models import Team

        for team in Team.objects.filter(league_id__in=league_ids).order_by("name", "pk"):
            teams_by_league[team.league_id].append(team)
    for interview in interviews:
        teams = teams_by_league[interview.league_id]
        if not teams:
            unplaced.append((interview.name, "no teams in league"))
        # An interview is its own pool unless it mixes; two mixing interviews of one league never
        # share a pool, so a team is never in a group twice.
        if interview.mix_leagues:
            spec = (
                interview.league.league_type,
                interview.duration_minutes,
                interview.teams_per_interview,
            )
            key = (*spec, mixing_in_league[(interview.league_id, spec)])
            mixing_in_league[(interview.league_id, spec)] += 1
        else:
            key = ("own", interview.pk)
        for team in teams:
            if (interview.pk, team.pk) in scheduled:
                kept.append((team.name, scheduled[(interview.pk, team.pk)].published))
                continue
            teams_by_id[team.pk] = team
            pools[key].append((interview.league_id, (interview, team)))
    groups = []
    for entries in pools.values():
        first = entries[0][1][0]
        for members in chunk(entries, first.teams_per_interview):
            used = list(dict.fromkeys(i for i, _ in members))
            users = dict.fromkeys(u for i, t in members for u in assigned.get((i.pk, t.pk), ()))
            groups.append(
                Group(
                    interviews=tuple(i.pk for i in used),
                    teams=tuple(t.pk for _, t in members),
                    interviewers=tuple(users),
                    length=datetime.timedelta(minutes=first.duration_minutes),
                    before=datetime.timedelta(minutes=max(i.buffer_before_minutes for i in used)),
                    after=datetime.timedelta(minutes=max(i.buffer_after_minutes for i in used)),
                )
            )
    return groups, unplaced, kept, teams_by_id


def _minus(spans: list[Span], taken: list[Span]) -> list[Span]:
    """``spans`` without one occurrence of each of ``taken``."""
    left = Counter(taken)
    out = []
    for span in spans:
        if left[span]:
            left[span] -= 1
        else:
            out.append(span)
    return out


def _user_spans(tournament, user_ids, without) -> dict[int, list[Span]]:
    """When each account is seated on, or reached by, a scheduled calendar item, and when it
    referees a match or judges a run; not the items whose pk is in ``without``."""
    spans: dict[int, list[Span]] = defaultdict(list)
    if not user_ids:
        return spans
    for hold in holds(tournament, user_ids=user_ids):
        for user in hold.user_ids & user_ids:
            spans[user].append((hold.start, hold.end))
    events = _blocking(tournament, None, None, without=without).prefetch_related(
        "teams", "leagues", "staff_referees", "staff_users"
    )
    directory = audience_module.Directory(tournament)
    for event in events:
        for user in audience_readers.user_ids(event, directory) & user_ids:
            spans[user].append((event.starts_at, event.ends_at))
    return spans


def _windows(tournament, rooms, days, start, end) -> dict[int, list[Span]]:
    tz = tournament_tz(tournament)
    hours = TournamentHours(tournament, rooms)
    return {
        room.pk: [
            (
                datetime.datetime.combine(day, a, tzinfo=tz),
                datetime.datetime.combine(day, b, tzinfo=tz),
            )
            for day in sorted(days)
            for a, b in intersect_windows(hours.windows(room, day), [(start, end)])
        ]
        for room in rooms
    }


class Scheduled(NamedTuple):
    """The calendar item that gives a team its interview time."""

    item_id: int
    starts_at: datetime.datetime
    ends_at: datetime.datetime
    published: bool


def scheduled_items(interviews, without=()) -> dict[tuple[int, int], Scheduled]:
    """``{(interview id, team id): Scheduled}`` for each team that already has a scheduled (not
    cancelled) calendar item of the interview, draft or published, but one in ``without``. Of
    several items the latest counts. Two queries; only items linked to the interview are seen,
    which the Schedule step makes."""
    interview_ids = [i.pk for i in interviews]
    if not interview_ids:
        return {}
    links = (
        Interview.calendar_items.through.objects.filter(
            interview_id__in=interview_ids,
            teamevent__status=TeamEvent.Status.SCHEDULED,
        )
        .exclude(teamevent_id__in=without)
        .order_by("teamevent__starts_at", "teamevent_id")
        .values_list(
            "interview_id",
            "teamevent_id",
            "teamevent__starts_at",
            "teamevent__ends_at",
            "teamevent__published_at",
        )
    )
    by_event: dict[int, list[tuple[int, Scheduled]]] = defaultdict(list)
    for interview_id, event_id, starts_at, ends_at, published_at in links:
        by_event[event_id].append(
            (interview_id, Scheduled(event_id, starts_at, ends_at, published_at is not None))
        )
    if not by_event:
        return {}
    out: dict[tuple[int, int], Scheduled] = {}
    # In the order of ``by_event`` (by start), so a team's latest item is the one kept.
    order = {event_id: n for n, event_id in enumerate(by_event)}
    for event_id, team_id in sorted(
        TeamEvent.teams.through.objects.filter(teamevent_id__in=by_event).values_list(
            "teamevent_id", "team_id"
        ),
        key=lambda row: order[row[0]],
    ):
        for interview_id, item in by_event[event_id]:
            out[(interview_id, team_id)] = item
    return out


def _assigned(interviews) -> dict[tuple[int, int], list]:
    """``{(interview id, team id): [interviewer]}``, in name order."""
    assigned: dict[tuple[int, int], list] = defaultdict(list)
    for row in (
        InterviewAssignment.objects.filter(interview__in=interviews)
        .select_related("interviewer")
        .order_by("interviewer__first_name", "interviewer__last_name", "interviewer__email")
    ):
        assigned[(row.interview_id, row.team_id)].append(row.interviewer)
    return assigned


def _owner(group, team):
    """The interview of ``group`` that ``team`` sits in: the one of its league (a group never
    holds two interviews of one league)."""
    return next((i for i in group if i.league_id == team.league_id), None)


def _slot(pairs, room, start, end, assigned) -> Slot:
    """The slot of ``(interview, team)`` pairs: its interviewers are those assigned to them."""
    interviews = list(dict.fromkeys(i for i, _ in pairs))
    teams = [t for _, t in pairs]
    return Slot(
        start=start,
        end=end,
        room=room,
        teams=teams,
        interviewers=list(
            dict.fromkeys(u for i, t in pairs for u in assigned.get((i.pk, t.pk), ()))
        ),
        interviews=interviews,
        name=(
            f"{' / '.join(dict.fromkeys(i.name for i in interviews))}: "
            f"{', '.join(t.name for t in teams)}"
        )[:120],
    )


def _plan(tournament, interviews, rooms, days, start, end, without) -> Plan:
    """The plan, with the calendar items in ``without`` out of the way."""
    assigned = _assigned(interviews)
    groups, unplaced, kept, teams = _groups(
        interviews,
        scheduled_items(interviews, without),
        {k: [u.pk for u in v] for k, v in assigned.items()},
    )
    plan = Plan(unplaced=unplaced, kept=kept)
    if not rooms or not days:
        why = "no room chosen" if not rooms else "no day chosen"
        plan.unplaced += [(teams[t].name, why) for g in groups for t in g.teams]
        return plan
    users = {u.pk: u for us in assigned.values() for u in us}
    team_ids = list(teams)
    team_busy, room_busy = _busy(tournament, team_ids, [r.pk for r in rooms], without=without)
    items = team_event_intervals(tournament, team_ids, without=without)
    busy = Busy(
        rooms=room_busy,
        games={t: _minus(spans, items.get(t, [])) for t, spans in team_busy.items()},
        items=items,
        users=_user_spans(tournament, set(users), without),
        transition=transition_of(tournament),
        user_names={pk: u.get_full_name() or u.email for pk, u in users.items()},
    )
    placed, failed = place_groups(groups, _windows(tournament, rooms, days, start, end), busy)
    by_pk = {i.pk: i for i in interviews}
    room_of = {r.pk: r for r in rooms}
    for p in placed:
        group = [by_pk[i] for i in p.group.interviews]
        pairs = [(_owner(group, teams[t]), teams[t]) for t in p.group.teams]
        plan.slots.append(_slot(pairs, room_of[p.room], p.start, p.end, assigned))
    for f in failed:
        plan.unplaced += [(teams[t].name, f.reason) for t in f.group.teams]
    return plan


def _form(slot: Slot) -> tuple[dict, list[dict]]:
    """The calendar's save call for one slot: the shared form data and its single item."""
    data = {
        "name": slot.name,
        "kind": "interview",
        "categories": ["interview"],
        "teams": slot.teams,
        "staff_users": slot.interviewers,
        "staff_roles": {f"user:{u.pk}": INTERVIEWER for u in slot.interviewers},
    }
    return data, [{"start": slot.start, "end": slot.end, "tables": [slot.room]}]


def _write(tournament, slot: Slot) -> TeamEvent:
    """``slot`` as a draft calendar item linked to its interviews. The page showed the
    calendar's warnings; saving confirms them."""
    data, items = _form(slot)
    (event,) = save_team_events(tournament, data, items, confirm=True)
    for interview in slot.interviews:
        interview.calendar_items.add(event)
    return event


def _mark(tournament, slots: list[Slot], without) -> None:
    """Each slot's warnings from the calendar's own check, with every other slot on the calendar
    too (so two moved slots clash with each other) and the items in ``without`` gone."""
    planned = []
    for slot in slots:
        data, (item,) = _form(slot)
        planned.append((data, item))
    found = probe_events(tournament, planned, without=without)
    for i, slot in enumerate(slots):
        slot.warnings = found[i]


def _widen(interviews) -> tuple[list, list[tuple[str, str]]]:
    """``interviews`` plus every interview that shares a scheduled calendar item with them (a
    mixed group is one item for several interviews), repeated until stable, and ``(added, shared
    with)`` names. Replacing a shared item for one interview alone would drop the others' teams."""
    through = Interview.calendar_items.through
    chosen = {i.pk: i for i in interviews}
    also = []
    while True:
        owner = {}
        for item, interview in through.objects.filter(
            interview_id__in=chosen, teamevent__status=TeamEvent.Status.SCHEDULED
        ).values_list("teamevent_id", "interview_id"):
            owner.setdefault(item, interview)
        shared = {}
        for item, interview in (
            through.objects.filter(teamevent_id__in=owner)
            .exclude(interview_id__in=chosen)
            .values_list("teamevent_id", "interview_id")
        ):
            shared.setdefault(interview, chosen[owner[item]].name)
        if not shared:
            break
        for interview in Interview.objects.filter(pk__in=shared).select_related("league"):
            chosen[interview.pk] = interview
            also.append((interview.name, shared[interview.pk]))
    ordered = sorted(chosen.values(), key=lambda i: (i.league.order, i.league.abbrev, i.name, i.pk))
    return ordered, also


def _items(interviews) -> list[TeamEvent]:
    """The scheduled calendar items of the interviews: what Replace clears."""
    return list(
        TeamEvent.objects.filter(
            interview_sources__in=interviews, status=TeamEvent.Status.SCHEDULED
        )
        .distinct()
        .prefetch_related("fields")
        .order_by("starts_at", "pk")
    )


def _in_words(tournament, events) -> list[dict]:
    """The items Schedule replaces, for the warning before it."""
    tz = tournament_tz(tournament)
    return [
        {
            "name": event.name,
            "when": (
                f"{event.starts_at.astimezone(tz):%a %-d %b %H:%M}"
                f"-{event.ends_at.astimezone(tz):%H:%M %Z}"
            ),
            "where": ", ".join(f.name for f in event.fields.all()),
            "published": event.published_at is not None,
        }
        for event in events
    ]


def _clear(tournament, events) -> None:
    """Make room to plan the teams of ``events`` again: a draft is deleted, a published item
    cancelled (people see the cancellation with the next Publish)."""
    for event in events:
        if event.published_at is not None:
            set_cancelled(tournament, event, cancelled=True)
        else:
            event.delete()


def _prepare(interviews, replace) -> tuple[list, list, list]:
    """``(interviews, also, items to replace)``: with ``replace`` the interviews sharing items
    with them join (``_widen``), and all their items are to be replaced."""
    if not replace:
        return list(interviews), [], []
    interviews, also = _widen(interviews)
    return interviews, also, _items(interviews)


def preview(
    tournament, interviews, rooms, days, start, end, *, replace=False, calendar=None
) -> Plan:
    """Plan the chosen interviews and run the calendar's check on every slot; only reads.
    Teams that already have a scheduled item of an interview are left out (``Plan.kept``)
    unless ``replace``: then the plan is made as if its items were gone (``Plan.replaced``).
    ``calendar(slots, without)`` reads the calendar as Schedule would leave it, without the items
    whose pks are in ``without``; its answer is ``Plan.calendar``."""
    interviews, also, items = _prepare(interviews, replace)
    without = frozenset(event.pk for event in items)
    plan = _plan(tournament, interviews, rooms, days, start, end, without)
    plan.also, plan.replaced = also, _in_words(tournament, items)
    if calendar is not None:
        plan.calendar = calendar(plan.slots, without)
    _mark(tournament, plan.slots, without)
    return plan


def slots_json(tournament, slots: list[Slot]) -> list[dict]:
    """The slots for the page, in local time: what ``apply`` reads back (``interviews``,
    ``teams``, ``table`` (the room), ``start``, ``end``) plus the name, the check's ``level`` and
    ``reasons``, and the time and room in words."""
    return [
        {
            **plan_item(
                tournament,
                slot.start,
                slot.end,
                slot.room,
                ", ".join(t.name for t in slot.teams),  # the calendar card's title
                slot.level,
                slot.reasons,
            ),
            "interviews": [i.pk for i in slot.interviews],
            "teams": [t.pk for t in slot.teams],
            "name": slot.name,
        }
        for slot in slots
    ]


def _parse(tournament, interviews, raw: str, without) -> list[Slot]:
    """The posted slots (``slots_json``), checked: each names interviews of ``interviews``, teams
    of their leagues, a location of the tournament and a start before its end on one day. A team
    is planned once per interview, and only when it has no scheduled item of it but one in
    ``without``."""
    try:
        rows = json.loads(raw or "")
    except ValueError:
        raise PlanError(UNREADABLE) from None
    if not isinstance(rows, list) or not rows:
        raise PlanError("There is nothing to schedule. Preview first.")
    by_pk = {i.pk: i for i in interviews}
    teams = Team.objects.filter(league__in={i.league_id for i in interviews}).in_bulk()
    rooms = Field.objects.filter(tournament=tournament).in_bulk()
    taken, assigned = scheduled_items(interviews, without), _assigned(interviews)
    tz = tournament_tz(tournament)
    seen, slots = set(), []
    for row in rows:
        try:
            if not isinstance(row["interviews"], list) or not isinstance(row["teams"], list):
                raise TypeError
            group = [by_pk[int(pk)] for pk in row["interviews"]]
            members = [teams[int(pk)] for pk in row["teams"]]
            room = rooms[int(row["table"])]
            start, end = (
                datetime.datetime.fromisoformat(row[k]).replace(tzinfo=tz) for k in ("start", "end")
            )
        except KeyError, TypeError, ValueError:
            raise PlanError(UNREADABLE) from None
        if not members or not start < end or start.date() != end.date():
            raise PlanError(UNREADABLE)
        pairs = []
        for team in members:
            interview = _owner(group, team)
            if interview is None:
                raise PlanError(UNREADABLE)
            if (interview.pk, team.pk) in seen or (interview.pk, team.pk) in taken:
                raise PlanError(
                    f"{team.name} already has a calendar item of {interview.name}. Preview again."
                )
            seen.add((interview.pk, team.pk))
            pairs.append((interview, team))
        slots.append(_slot(pairs, room, start, end, assigned))
    return slots


def apply(tournament, interviews, raw: str, *, replace=False, save: bool) -> list[Slot]:
    """The slots the page posts back, perhaps moved by the host, checked by ``_parse`` as if
    ``replace`` had cleared the interviews' items. With ``save`` it does clear them, and the slots
    become draft calendar items linked to their interviews; without, nothing is written and each
    slot carries the calendar's check."""
    interviews, _, items = _prepare(interviews, replace)
    without = frozenset(event.pk for event in items)
    slots = _parse(tournament, interviews, raw, without)
    if not save:
        _mark(tournament, slots, without)
        return slots
    with transaction.atomic():
        _clear(tournament, items)
        for slot in slots:
            _write(tournament, slot)
    return slots
