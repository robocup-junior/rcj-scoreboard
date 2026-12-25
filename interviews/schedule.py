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
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from django.db import transaction

from core.audience import Audience, Directory, effective, load_columns
from core.calendar.busy import holds
from core.calendar.component import plan_item
from core.calendar.hours import TournamentHours
from core.models import Field, Team, tournament_tz
from core.people.seats import INTERVIEWER
from core.team_events.models import TeamEvent
from core.team_events.plan import PlanError, busy_spans, posted_rows
from core.team_events.planner import ALIGN_MINUTES, align_up
from core.team_events.service import RED_KINDS, _blocking, team_event_intervals
from core.team_events.writes import (
    probe_items,
    save_team_events,
    set_cancelled,
    transition_of,
)
from interviews.models import Interview
from interviews.scoring import assignments_qs

Span = tuple[datetime.datetime, datetime.datetime]
STEP = datetime.timedelta(minutes=ALIGN_MINUTES)
NO_WINDOW = "no free time in the chosen window: "


@dataclass(frozen=True)
class Group:
    """Teams interviewed together, each with the interview it sits in, as ``(interview, team)``.
    ``interviewers``: the accounts assigned to any of them."""

    pairs: tuple[tuple, ...]
    interviewers: tuple
    length: datetime.timedelta
    before: datetime.timedelta = datetime.timedelta()
    after: datetime.timedelta = datetime.timedelta()

    @property
    def teams(self) -> list:
        return [team for _, team in self.pairs]


@dataclass
class Busy:
    """What keeps things taken. ``games``: a team's matches and runs (kept clear by the buffers,
    at least the transition); ``items``: its other calendar items (kept clear by the transition)."""

    rooms: dict[object, list[Span]] = field(default_factory=dict)
    games: dict[object, list[Span]] = field(default_factory=dict)
    items: dict[object, list[Span]] = field(default_factory=dict)
    users: dict[object, list[Span]] = field(default_factory=dict)
    transition: datetime.timedelta = datetime.timedelta()


@dataclass
class Slot:
    """A placed group as the page and the saver read it: one calendar item. ``warnings``: the
    calendar's check of it (``EventWarning``), filled by ``_mark``."""

    pairs: list[tuple]  # (interview, team)
    interviewers: list
    room: object
    start: datetime.datetime
    end: datetime.datetime
    warnings: list = field(default_factory=list)

    @property
    def teams(self) -> list:
        return [team for _, team in self.pairs]

    @property
    def interviews(self) -> list:
        return list(dict.fromkeys(interview for interview, _ in self.pairs))

    @property
    def name(self) -> str:
        interviews = " / ".join(dict.fromkeys(i.name for i in self.interviews))
        return f"{interviews}: {', '.join(t.name for t in self.teams)}"[:120]

    @property
    def level(self) -> str:
        """The calendar's colour of the check: red, amber or ok."""
        if any(w.kind in RED_KINDS for w in self.warnings):
            return "red"
        return "amber" if self.warnings else "ok"

    @property
    def reasons(self) -> list[str]:
        return list(dict.fromkeys(w.text for w in self.warnings))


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


def _starts(windows: dict[object, list[Span]], length) -> list[tuple[datetime.datetime, object]]:
    """Every aligned ``(start, room)`` that fits a window, earliest first, then in the order of
    ``windows``."""
    found = []
    for room, spans in windows.items():
        for first, last in spans:
            moment = align_up(first)
            while moment + length <= last:
                found.append((moment, room))
                moment += STEP
    return sorted(found, key=lambda place: place[0])


def place_groups(
    groups: list[Group], windows: dict[object, list[Span]], busy: Busy
) -> tuple[list[Slot], list[tuple[Group, str]]]:
    """Place each group, in order, at the earliest start that nothing blocks. ``windows`` is
    ``{room: open spans}``. A group nothing fits is returned with the reason in words. Rooms,
    teams and interviewers are only compared, never read, except the name in a reason."""
    taken_room = {room: list(busy.rooms.get(room, ())) for room in windows}
    taken_user: dict[object, list[Span]] = defaultdict(list)
    taken_team: dict[object, list[Span]] = defaultdict(list)

    def blocker(group, room, span) -> tuple[str, object]:
        """What keeps ``group`` out of ``room`` at ``span``, and the interviewer when it is one;
        ``("", None)`` for nothing."""
        if any(_clash(span, b) for b in taken_room[room]):
            return "room", None
        pads = max(group.before, busy.transition), max(group.after, busy.transition)
        for team in group.teams:
            if any(_clash(span, b, *pads) for b in busy.games.get(team, ())):
                return "games", None
            items = (*busy.items.get(team, ()), *taken_team[team])
            if any(_clash(span, b, busy.transition, busy.transition) for b in items):
                return "items", None
        for user in group.interviewers:
            if any(_clash(span, b) for b in (*busy.users.get(user, ()), *taken_user[user])):
                return "user", user
        return "", None

    starts: dict[datetime.timedelta, list] = {}
    placed, failed = [], []
    for group in groups:
        if group.length not in starts:
            starts[group.length] = _starts(windows, group.length)
        tally: Counter = Counter()
        culprits: Counter = Counter()
        for start, room in starts[group.length]:
            span = (start, start + group.length)
            cause, user = blocker(group, room, span)
            if not cause:
                placed.append(Slot(list(group.pairs), list(group.interviewers), room, *span))
                taken_room[room].append(span)
                for team in group.teams:
                    taken_team[team].append(span)
                for user in group.interviewers:
                    taken_user[user].append(span)
                break
            tally[cause] += 1
            if user is not None:
                culprits[user] += 1
        else:
            failed.append((group, _reason(group, tally, culprits)))
    return placed, failed


def _reason(group, tally, culprits) -> str:
    if not tally:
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
    user = culprits.most_common(1)[0][0]
    return f"interviewer {user.get_full_name() or user.email} is busy at every free room time"


# --- Reading and writing the tournament ------------------------------------------------

UNREADABLE = "The planned interviews could not be read. Preview again."


@dataclass
class Plan:
    slots: list[Slot] = field(default_factory=list)
    unplaced: list[tuple[str, str]] = field(default_factory=list)  # (team or interview, reason)
    also: list[tuple[str, str]] = field(default_factory=list)  # (interview taken along, with which)
    kept: list[tuple[str, bool]] = field(default_factory=list)  # (team, published) left alone
    replaced: list[dict] = field(default_factory=list)  # the calendar items Schedule replaces
    calendar: dict = field(default_factory=dict)  # what ``preview``'s ``calendar`` read


def _groups(interviews, scheduled, assigned) -> tuple[list[Group], list, list]:
    """The groups of the chosen interviews, the teams left out with their reason, and the teams
    left alone because ``scheduled`` holds them."""
    pools: dict[tuple, list] = defaultdict(list)
    mixing_in_league: Counter = Counter()
    unplaced, kept = [], []
    for interview in interviews:
        teams = list(interview.league.teams.order_by("name", "pk"))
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
                kept.append((team.name, scheduled[(interview.pk, team.pk)]))
                continue
            pools[key].append((interview.league_id, (interview, team)))
    groups = []
    for entries in pools.values():
        first = entries[0][1][0]
        for members in chunk(entries, first.teams_per_interview):
            groups.append(
                Group(
                    pairs=tuple(members),
                    interviewers=tuple(_interviewers(members, assigned)),
                    length=datetime.timedelta(minutes=first.duration_minutes),
                    before=datetime.timedelta(
                        minutes=max(i.buffer_before_minutes for i, _ in members)
                    ),
                    after=datetime.timedelta(
                        minutes=max(i.buffer_after_minutes for i, _ in members)
                    ),
                )
            )
    return groups, unplaced, kept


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
    """When each account is seated on, or reached by, a scheduled calendar item, and when it
    referees a match or judges a run."""
    spans: dict[int, list[Span]] = defaultdict(list)
    if not user_ids:
        return spans
    for hold in holds(tournament, user_ids=user_ids):
        for user in hold.user_ids & user_ids:
            spans[user].append((hold.start, hold.end))
    events = list(_blocking(tournament, None, None))
    load_columns(events)
    directory = Directory(tournament)
    for event in events:
        for user in effective(event).people_reached(directory).user_ids & user_ids:
            spans[user].append((event.starts_at, event.ends_at))
    return spans


def _windows(tournament, rooms, days, start, end) -> dict[Field, list[Span]]:
    """When each room is open on ``days`` between ``start`` and ``end``, the rooms by pk."""
    hours = TournamentHours(tournament, rooms)
    rooms = sorted(rooms, key=lambda r: r.pk)
    return {room: hours.spans(room, days=days, within=(start, end)) for room in rooms}


def _scheduled(interviews) -> dict[tuple[int, int], bool]:
    """``{(interview id, team id): published}`` for each team that already has a scheduled (not
    cancelled) calendar item of the interview, draft or published."""
    return {
        (interview.pk, team.pk): event.published_at is not None
        for interview in interviews
        for event in interview.calendar_items.filter(
            status=TeamEvent.Status.SCHEDULED
        ).prefetch_related("teams")
        for team in event.teams.all()
    }


def _assigned(interviews) -> dict[tuple[int, int], list]:
    """``{(interview id, team id): [interviewer]}``, in name order, without the interviewers who
    declared a conflict with the team."""
    assigned: dict[tuple[int, int], list] = defaultdict(list)
    for row in (
        assignments_qs(interviews)
        .filter(conflict_declared=False)
        .select_related("interviewer")
        .order_by("interviewer__first_name", "interviewer__last_name", "interviewer__email")
    ):
        assigned[(row.interview_id, row.team_id)].append(row.interviewer)
    return assigned


def _owner(group, team):
    """The interview of ``group`` that ``team`` sits in: the one of its league (a group never
    holds two interviews of one league)."""
    return next((i for i in group if i.league_id == team.league_id), None)


def _interviewers(pairs, assigned) -> list:
    """The interviewers assigned to any of the ``(interview, team)`` pairs."""
    return list(dict.fromkeys(u for i, t in pairs for u in assigned.get((i.pk, t.pk), ())))


def _plan(tournament, interviews, rooms, days, start, end) -> Plan:
    assigned = _assigned(interviews)
    groups, unplaced, kept = _groups(interviews, _scheduled(interviews), assigned)
    plan = Plan(unplaced=unplaced, kept=kept)
    if not rooms or not days:
        why = "no room chosen" if not rooms else "no day chosen"
        plan.unplaced += [(team.name, why) for group in groups for team in group.teams]
        return plan
    teams = {team for group in groups for team in group.teams}
    users = {user for row in assigned.values() for user in row}
    team_ids = [team.pk for team in teams]
    team_busy, room_busy = busy_spans(tournament, team_ids, [r.pk for r in rooms])
    items = team_event_intervals(tournament, team_ids)
    user_busy = _user_spans(tournament, {user.pk for user in users})
    busy = Busy(
        rooms={room: room_busy.get(room.pk, []) for room in rooms},
        games={t: _minus(team_busy.get(t.pk, []), items.get(t.pk, [])) for t in teams},
        items={t: items.get(t.pk, []) for t in teams},
        users={user: user_busy.get(user.pk, []) for user in users},
        transition=transition_of(tournament),
    )
    plan.slots, failed = place_groups(groups, _windows(tournament, rooms, days, start, end), busy)
    plan.unplaced += [(team.name, reason) for group, reason in failed for team in group.teams]
    return plan


def _form(slot: Slot) -> tuple[dict, list[dict]]:
    """The calendar's save call for one slot: the shared form data and its single item."""
    data = {
        "name": slot.name,
        "kind": "interview",
        "categories": ["interview"],
        "audience": Audience.of_scope(
            teams={team.pk: interview.league.league_type for interview, team in slot.pairs},
            users=[user.pk for user in slot.interviewers],
        ),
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


def _mark(tournament, slots: list[Slot]) -> None:
    """Each slot's warnings from the calendar's own check, made with every other slot on the
    calendar too (so two moved slots clash with each other). The caller rolls back."""
    events = [_write(tournament, slot) for slot in slots]
    for slot, event in zip(slots, events, strict=True):
        data, items = _form(slot)
        slot.warnings = probe_items(tournament, data, items, exclude_pk=event.pk)[0]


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


def _replace(tournament, interviews) -> list[dict]:
    """Clear the interviews' scheduled calendar items to plan their teams again: a draft is
    deleted, a published item cancelled (people see the cancellation with the next Publish).
    Returns them in words, for the warning before Schedule."""
    tz = tournament_tz(tournament)
    events = list(
        TeamEvent.objects.filter(
            interview_sources__in=interviews, status=TeamEvent.Status.SCHEDULED
        )
        .distinct()
        .prefetch_related("fields")
        .order_by("starts_at", "pk")
    )
    replaced = []
    for event in events:
        start, end = event.starts_at.astimezone(tz), event.ends_at.astimezone(tz)
        published = event.published_at is not None
        replaced.append(
            {
                "name": event.name,
                "when": f"{start:%a %-d %b %H:%M}-{end:%H:%M %Z}",
                "where": ", ".join(f.name for f in event.fields.all()),
                "published": published,
            }
        )
        if published:
            set_cancelled(tournament, event, cancelled=True)
        else:
            event.delete()
    return replaced


def _prepare(tournament, interviews, replace) -> tuple[list, list, list]:
    """``(interviews, also, replaced)``: with ``replace`` the interviews sharing items with them
    join (``_widen``) and all their items are cleared (``_replace``)."""
    if not replace:
        return list(interviews), [], []
    interviews, also = _widen(interviews)
    return interviews, also, _replace(tournament, interviews)


def preview(
    tournament, interviews, rooms, days, start, end, *, replace=False, calendar=None
) -> Plan:
    """Plan the chosen interviews and run the calendar's check on every slot; writes nothing.
    Teams that already have a scheduled item of an interview are left out (``Plan.kept``)
    unless ``replace``: then its items are cleared first (listed in ``Plan.replaced``).
    ``calendar(slots)`` reads the calendar as Schedule would find it (the replaced items gone);
    its answer is ``Plan.calendar``."""
    with transaction.atomic():
        interviews, also, replaced = _prepare(tournament, interviews, replace)
        plan = _plan(tournament, interviews, rooms, days, start, end)
        plan.also, plan.replaced = also, replaced
        if calendar is not None:
            plan.calendar = calendar(plan.slots)
        _mark(tournament, plan.slots)
        transaction.set_rollback(True)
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


def _parse(tournament, interviews, raw: str) -> list[Slot]:
    """The posted slots (``slots_json``), checked: each names interviews of ``interviews``, teams
    of their leagues, a location of the tournament and a start before its end on one day. A team
    is planned once per interview, and only when it has no scheduled item of it."""
    rows = posted_rows(
        raw, unreadable=UNREADABLE, empty="There is nothing to schedule. Preview first."
    )
    by_pk = {i.pk: i for i in interviews}
    teams = Team.objects.filter(league__in={i.league_id for i in interviews}).in_bulk()
    rooms = Field.objects.filter(tournament=tournament).in_bulk()
    taken, assigned = _scheduled(interviews), _assigned(interviews)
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
        slots.append(Slot(pairs, _interviewers(pairs, assigned), room, start, end))
    return slots


def apply(tournament, interviews, raw: str, *, replace=False, save: bool) -> list[Slot]:
    """The slots the page posts back, perhaps moved by the host, checked by ``_parse`` after
    ``replace`` cleared the interviews' items. With ``save`` they become draft calendar items
    linked to their interviews; without, nothing is written and each slot carries the
    calendar's check."""
    with transaction.atomic():
        interviews, _, _ = _prepare(tournament, interviews, replace)
        slots = _parse(tournament, interviews, raw)
        if save:
            for slot in slots:
                _write(tournament, slot)
        else:
            _mark(tournament, slots)
            transaction.set_rollback(True)
    return slots
