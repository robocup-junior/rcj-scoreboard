"""The Schedule tab's planner: put the interviews of the chosen interviews on the calendar.

``chunk`` and ``place_groups`` are pure functions over busy spans (unit-tested without a
database). ``run`` reads the tournament, plans, and either saves the groups as draft calendar
items or only reports them. Both go through the same code, so a preview is what Save writes.

A group is the teams that sit in one interview together (``teams_per_interview`` of them). Teams
of interviews with ``mix_leagues`` of the same sport, length and group size share one pool, so a
group may hold teams of several leagues. A group takes the earliest 5-minute aligned start, over
the days in order, where the room is free, every team is clear of its matches, runs and other
calendar items, and its assigned interviewers are not seated elsewhere.
"""

from __future__ import annotations

import datetime
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from django.db import transaction

from core import audience as audience_module
from core.availability import intersect_windows
from core.event_plan import _busy
from core.event_planner import ALIGN_MINUTES, align_up
from core.hours import TournamentHours
from core.models import tournament_tz
from core.people import INTERVIEWER
from core.team_event_models import TeamEvent
from core.team_events import (
    _blocking,
    probe_items,
    save_team_events,
    team_event_intervals,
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


@dataclass
class Slot:
    """A placed group as the page and the saver read it."""

    start: datetime.datetime
    end: datetime.datetime
    room: object
    teams: list
    interviewers: list
    interviews: list
    name: str
    warnings: list = field(default_factory=list)


@dataclass
class Plan:
    slots: list[Slot] = field(default_factory=list)
    unplaced: list[tuple[str, str]] = field(default_factory=list)  # (team or interview, reason)
    also: list[tuple[str, str]] = field(default_factory=list)  # (interview taken along, with which)


def _groups(interviews, published, assigned) -> tuple[list[Group], list[tuple[str, str]], dict]:
    """The groups of the chosen interviews, the teams left out with their reason, and
    ``{team id: Team}`` of the ones grouped."""
    pools: dict[tuple, list] = defaultdict(list)
    seen_in_league: Counter = Counter()
    unplaced, teams_by_id = [], {}
    for interview in interviews:
        nth = seen_in_league[interview.league_id]
        seen_in_league[interview.league_id] += 1
        teams = list(interview.league.teams.order_by("name", "pk"))
        if not teams:
            unplaced.append((interview.name, "no teams in league"))
        # An interview is its own pool unless it mixes; two mixing interviews of one league never
        # share a pool, so a team is never in a group twice.
        key = (
            (
                interview.league.league_type,
                interview.duration_minutes,
                interview.teams_per_interview,
                nth,
            )
            if interview.mix_leagues
            else ("own", interview.pk)
        )
        for team in teams:
            if (interview.pk, team.pk) in published:
                unplaced.append((team.name, "already has a published interview item"))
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
    return groups, unplaced, teams_by_id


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


def _user_spans(tournament, user_ids) -> dict[int, list[Span]]:
    """When each account is seated on, or reached by, a scheduled calendar item."""
    spans: dict[int, list[Span]] = defaultdict(list)
    if not user_ids:
        return spans
    events = _blocking(tournament, None, None).prefetch_related(
        "teams", "leagues", "staff_referees", "staff_users"
    )
    directory = audience_module.Directory(tournament)
    for event in events:
        for user in audience_module.user_ids(event, directory) & user_ids:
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


def _plan(tournament, interviews, rooms, days, start, end) -> Plan:
    assigned: dict[tuple[int, int], list] = defaultdict(list)
    for row in (
        InterviewAssignment.objects.filter(interview__in=interviews)
        .select_related("interviewer")
        .order_by("interviewer__first_name", "interviewer__last_name", "interviewer__email")
    ):
        assigned[(row.interview_id, row.team_id)].append(row.interviewer)
    published = {
        (interview.pk, team_id)
        for interview in interviews
        for event in interview.calendar_items.filter(
            published_at__isnull=False, status=TeamEvent.Status.SCHEDULED
        ).prefetch_related("teams")
        for team_id in (t.pk for t in event.teams.all())
    }
    groups, unplaced, teams = _groups(
        interviews, published, {k: [u.pk for u in v] for k, v in assigned.items()}
    )
    plan = Plan(unplaced=unplaced)
    if not rooms or not days:
        why = "no room chosen" if not rooms else "no day chosen"
        plan.unplaced += [(teams[t].name, why) for g in groups for t in g.teams]
        return plan
    users = {u.pk: u for us in assigned.values() for u in us}
    team_ids = list(teams)
    team_busy, room_busy = _busy(tournament, team_ids, [r.pk for r in rooms])
    items = team_event_intervals(tournament, team_ids)
    busy = Busy(
        rooms=room_busy,
        games={t: _minus(spans, items.get(t, [])) for t, spans in team_busy.items()},
        items=items,
        users=_user_spans(tournament, set(users)),
        transition=transition_of(tournament),
        user_names={pk: u.get_full_name() or u.email for pk, u in users.items()},
    )
    placed, failed = place_groups(groups, _windows(tournament, rooms, days, start, end), busy)
    by_pk = {i.pk: i for i in interviews}
    room_of = {r.pk: r for r in rooms}
    for p in placed:
        group_teams = [teams[t] for t in p.group.teams]
        group_interviews = [by_pk[i] for i in p.group.interviews]
        plan.slots.append(
            Slot(
                start=p.start,
                end=p.end,
                room=room_of[p.room],
                teams=group_teams,
                interviewers=[users[u] for u in p.group.interviewers],
                interviews=group_interviews,
                name=(
                    f"{' / '.join(dict.fromkeys(i.name for i in group_interviews))}: "
                    f"{', '.join(t.name for t in group_teams)}"
                )[:120],
            )
        )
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


def _widen(interviews) -> tuple[list, list[tuple[str, str]]]:
    """``interviews`` plus every interview that shares an unpublished draft with them (a mixed
    group is one item for several interviews), repeated until stable, and ``(added, shared with)``
    names. Replacing a shared draft for one interview alone would drop the others' teams."""
    through = Interview.calendar_items.through
    chosen = {i.pk: i for i in interviews}
    also = []
    while True:
        owner = {}
        for draft, interview in through.objects.filter(
            interview_id__in=chosen, teamevent__published_at__isnull=True
        ).values_list("teamevent_id", "interview_id"):
            owner.setdefault(draft, interview)
        shared = {}
        for draft, interview in (
            through.objects.filter(teamevent_id__in=owner)
            .exclude(interview_id__in=chosen)
            .values_list("teamevent_id", "interview_id")
        ):
            shared.setdefault(interview, chosen[owner[draft]].name)
        if not shared:
            break
        for interview in Interview.objects.filter(pk__in=shared).select_related("league"):
            chosen[interview.pk] = interview
            also.append((interview.name, shared[interview.pk]))
    ordered = sorted(chosen.values(), key=lambda i: (i.league.order, i.league.abbrev, i.name, i.pk))
    return ordered, also


def run(tournament, interviews, rooms, days, start, end, *, save: bool) -> Plan:
    """Plan the chosen interviews. The interviews' earlier unpublished draft items are deleted
    first, so they do not block the plan; with ``save`` the new drafts are written and linked to
    their interviews, else everything is rolled back and each slot carries its warnings."""
    with transaction.atomic():
        interviews, also = _widen(interviews)
        old = TeamEvent.objects.filter(
            interview_sources__in=interviews, published_at__isnull=True
        ).values_list("pk", flat=True)
        TeamEvent.objects.filter(pk__in=list(old)).delete()
        plan = _plan(tournament, interviews, rooms, days, start, end)
        plan.also = also
        for slot in plan.slots:
            data, items = _form(slot)
            if save:
                # The preview showed the warnings; saving confirms them.
                (event,) = save_team_events(tournament, data, items, confirm=True)
                for interview in slot.interviews:
                    interview.calendar_items.add(event)
            else:
                found = probe_items(tournament, data, items)[0]
                slot.warnings = list(dict.fromkeys(w.text for w in found))
        if not save:
            transaction.set_rollback(True)
    return plan
