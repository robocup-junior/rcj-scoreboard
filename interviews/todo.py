"""The to-do items of a league's interview: no rubric, no interviewers for the sport, teams
with fewer interviewers than the interview asks for, and what the calendar and the scores say:
teams without a time, calendar items that name people who no longer interview the team,
interviews that overlap something else, requests to reopen a score and scores that are missing
after the interview. ``core.setup.todo`` calls this beside the sport's own provider, as it does
for documents.

An interview has a time only through the calendar items the Schedule step made
(``interviews.schedule.scheduled_items``); one entered on the calendar by hand is not seen.

A missing score is one rule (:func:`overdue_scores`) with two readers: the interviewer, ten
minutes after the scheduled end (their to-do, Home and My interviews through :func:`own_items`,
the message through :func:`personal_items`), and the organizers after an hour. When the
organizers dismiss theirs, the interviewer's ends too.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import cached_property, partial
from typing import NamedTuple
from zlib import crc32

from django.db.models import Exists, OuterRef
from django.urls import reverse
from django.utils import timezone

from core.models import League, Team, TodoDismissal, tournament_tz
from core.notifications.wording import fmt_when
from core.people.service import held_permissions
from core.roles import INTERVIEWER_ROLE_KEYS, Cap
from core.setup.todo import PHASE_SETUP, TodoContext, TodoItem
from core.setup.todo_rules import INTERVIEWS, TodoKind, TodoRules
from core.team_events.models import TeamEvent
from core.team_events.overlaps import event_warnings, summarise
from core.team_events.service import (
    STAFF_EVENT,
    STAFF_GAME,
    STAFF_REFEREEING,
    TEAM_EVENT,
    TEAM_RUN,
    EventWarning,
)
from documents.conflicts import conflict_reasons_many
from documents.todo import oldest_open
from interviews.interviewer import left_out, score_url
from interviews.models import Interview, InterviewAssignment, InterviewBlock, InterviewScore
from interviews.schedule import scheduled_items

NO_TIME = "interview_no_time"
NAMES_STALE = "interview_names_stale"
OVERLAP = "interview_overlap"
SCORE_OWN = "interview_score_own"
SCORE_MISSING = "interview_score_missing"

#: The to-dos of this module with settings (``core.setup.todo_rules``). The conflict and the
#: reopen to-dos share their kinds with the documents (``conflict_gap`` and ``reopen_asked`` in
#: ``documents.todo.KINDS``). The steps are written out where the items are built: the test of
#: the kinds reads them there.
KINDS: tuple[TodoKind, ...] = (
    TodoKind(
        "interview_interviewers",
        "No interviewers for a sport",
        INTERVIEWS,
        whole=True,
        due="the first day",
    ),
    TodoKind("interview_rubric", "An interview has no rubric", INTERVIEWS, due="the first day"),
    TodoKind(
        "interview_assign", "Interviews have too few interviewers", INTERVIEWS, due="the first day"
    ),
    TodoKind(NO_TIME, "Teams have no time for their interview", INTERVIEWS, due="the first day"),
    TodoKind(
        NAMES_STALE,
        "The calendar names people who no longer interview the team",
        INTERVIEWS,
        due="the interview",
    ),
    TodoKind(
        OVERLAP, "An interview overlaps a run or another duty", INTERVIEWS, due="the interview"
    ),
    TodoKind(
        SCORE_OWN,
        "An interviewer has not submitted their score after the interview",
        INTERVIEWS,
        after_s=600,
        lowest=0,
        highest=86400,
        unit="the scheduled end of the interview",
        help="Shown to the interviewer, on Home and on My interviews.",
    ),
    TodoKind(
        SCORE_MISSING,
        "Interview scores are missing after the interview",
        INTERVIEWS,
        after_s=3600,
        lowest=600,
        highest=172800,
        unit="the scheduled end of the interview",
        help="Shown to organizers and the committee.",
    ),
)

BY_STEP = "Only interviews made with the Schedule step are counted."

#: The calendar's warnings an interview to-do raises: the team has a Rescue run or another
#: calendar item, an interviewer runs another item, referees or judges, or their own team plays.
#: Not the team's soccer match (the soccer to-do raises it) and not a room.
OVERLAP_KINDS = frozenset({TEAM_RUN, TEAM_EVENT, STAFF_EVENT, STAFF_GAME, STAFF_REFEREEING})
_NAMED = 3  # how many overlaps a hint names before "and N more"

_FACTS = "interview_facts"
_OWN = "interview_own"


class Overdue(NamedTuple):
    """A score that is missing although the interview has ended."""

    interview: Interview
    team: Team
    interviewer: object
    ended_at: datetime


class Facts:
    """What the interview to-dos read, once for a tournament: times, assignments, scores and
    conflicts of ``interviews`` (each with its ``league`` loaded), or only ``interviewer``'s.
    Every part is read when first asked for, in a fixed number of queries."""

    def __init__(self, tournament, interviews, *, interviewer=None):
        self.tournament, self.interviews, self.interviewer = tournament, interviews, interviewer
        self.by_pk = {interview.pk: interview for interview in interviews}

    @cached_property
    def scheduled(self) -> dict:
        return scheduled_items(self.interviews)

    @cached_property
    def assignments(self) -> dict[tuple[int, int], list[InterviewAssignment]]:
        """``{(interview id, team id): [assignment]}``, each with its interviewer loaded."""
        rows = InterviewAssignment.objects.filter(interview__in=self.interviews).order_by("pk")
        if self.interviewer is None:
            rows = rows.select_related("interviewer")
        else:
            rows = rows.filter(interviewer=self.interviewer)
        found = defaultdict(list)
        for row in rows:
            if self.interviewer is not None:
                row.interviewer = self.interviewer
            found[(row.interview_id, row.team_id)].append(row)
        return dict(found)

    @cached_property
    def scores(self) -> dict[tuple[int, int, int], InterviewScore]:
        rows = InterviewScore.objects.filter(interview__in=self.interviews).only(
            "interview_id",
            "team_id",
            "interviewer_id",
            "submitted_at",
            "conflict_declared_at",
            "reopen_requested_at",
        )
        if self.interviewer is not None:
            rows = rows.filter(interviewer=self.interviewer)
        return {(s.interview_id, s.team_id, s.interviewer_id): s for s in rows}

    @cached_property
    def teams(self) -> dict[int, Team]:
        """The teams of the interviews' leagues; for one interviewer, only theirs."""
        if self.interviewer is not None:
            return Team.objects.in_bulk({team_id for _, team_id in self.assignments})
        return Team.objects.filter(
            league_id__in={interview.league_id for interview in self.interviews}
        ).in_bulk()

    @cached_property
    def conflicts(self) -> dict[int, dict[int, list[str]]]:
        users = {
            a.interviewer_id: a.interviewer for rows in self.assignments.values() for a in rows
        }
        teams = [
            self.teams[team_id]
            for team_id in {team_id for _, team_id in self.assignments}
            if team_id in self.teams
        ]
        if not users or not teams:
            return {}
        return conflict_reasons_many(list(users.values()), self.tournament, teams)

    def score_of(self, assignment) -> InterviewScore | None:
        return self.scores.get(
            (assignment.interview_id, assignment.team_id, assignment.interviewer_id)
        )

    def left_out(self, assignment) -> bool:
        """My interviews' rule: this interviewer does not score this team (a conflict)."""
        reasons = self.conflicts.get(assignment.interviewer_id, {}).get(assignment.team_id)
        return left_out(assignment, self.score_of(assignment), reasons)


def overdue_scores(facts: Facts, now: datetime) -> list[Overdue]:
    """The scores missing after their interview, earliest first: for each team whose calendar
    item has ended, each interviewer assigned to it who has not submitted a score and is not
    left out by a conflict. The one rule behind the interviewer's and the organizers' to-do."""
    found = []
    for key, slot in facts.scheduled.items():
        if slot.ends_at > now:
            continue
        team = facts.teams.get(key[1]) if key in facts.assignments else None
        if team is None:
            continue
        for assignment in facts.assignments[key]:
            score = facts.score_of(assignment)
            if (score is not None and score.submitted_at) or facts.left_out(assignment):
                continue
            found.append(Overdue(facts.by_pk[key[0]], team, assignment.interviewer, slot.ends_at))
    return sorted(found, key=lambda row: (row.ended_at, row.team.name, row.team.pk))


def _missing_cover(row: Overdue) -> str:
    """The dismissal key of one missing score in the organizers' to-do. With the scheduled end,
    as the interviewer's own item: a moved interview counts again."""
    return (
        f"league:{row.interview.league.pk}:{SCORE_MISSING}:{row.interview.pk}:{row.team.pk}:"
        f"{row.interviewer.pk}:{row.ended_at.astimezone(UTC):%Y%m%dT%H%M}"
    )


def _personal(facts, rules, now, make, *, dismissed, only=None) -> dict[int, list[TodoItem]]:
    """``{user id: [their "score this team" item]}`` for the scores that are overdue by the
    setting of ``interview_score_own``; ``only``: this user's. ``make`` builds the item.

    A score the organizers dismissed from their missing-score to-do is not asked for:
    ``dismissed`` takes those keys and returns the dismissed ones."""
    tz = tournament_tz(facts.tournament)
    found: dict[int, list[TodoItem]] = defaultdict(list)
    asked = []
    for row in overdue_scores(facts, now):
        league = row.interview.league
        if only is not None and row.interviewer.pk != only:
            continue
        if not rules.on(SCORE_OWN, league):
            continue
        due = row.ended_at + rules.after(SCORE_OWN, league)
        if due <= now:
            asked.append((row, due, _missing_cover(row)))
    gone = dismissed([cover for *_, cover in asked]) if asked else ()
    for row, due, cover in asked:
        if cover in gone:
            continue
        user_id, league = row.interviewer.pk, row.interview.league
        found[user_id].append(
            make(
                # The scheduled end is in the key: a moved interview counts again.
                key=(
                    f"interviews:u{user_id}:score_due:{row.interview.pk}:{row.team.pk}:"
                    f"{row.ended_at.astimezone(UTC):%Y%m%dT%H%M}"
                ),
                league=league,
                stage=None,
                phase=PHASE_SETUP + 6,
                # With the day and the zone, as every time on the site.
                title=f"Score {row.team.name}: the interview ended {fmt_when(row.ended_at, tz)}",
                hint="Enter and submit your score while the interview is fresh.",
                url=score_url(row.interview, row.team),
                cap=Cap.INTERVIEW_SCORE,
                required=True,
                due=due,
                done=False,
                step="interview_score_own",
                own_dismissal=True,
                during_event=True,
            )
        )
    return found


def own_items(user, tournament, now=None, *, sports=None) -> list[TodoItem]:
    """``user``'s "score this team" to-dos in ``tournament``, for Home and My interviews: the
    items the to-do list shows them, without running the list. Three queries when nothing is
    scheduled or over; the conflicts, the settings and the organizers' dismissals are read only
    for a score that is due."""
    found = Interview.objects.filter(league__tournament=tournament, assignments__interviewer=user)
    if sports is not None:
        found = found.filter(league__league_type__in=sports)
    interviews = list(found.distinct().select_related("league", "league__tournament"))
    if not interviews:
        return []
    facts = Facts(tournament, interviews, interviewer=user)
    if not facts.scheduled:
        return []
    return _personal(
        facts,
        _LazyRules(tournament),
        now or timezone.now(),
        partial(TodoItem, tz=tournament_tz(tournament)),
        dismissed=lambda keys: set(
            TodoDismissal.objects.filter(tournament=tournament, key__in=keys).values_list(
                "key", flat=True
            )
        ),
    ).get(user.pk, [])


class _LazyRules:
    """The tournament's to-do settings, read when first asked."""

    def __init__(self, tournament):
        self._tournament = tournament

    @cached_property
    def _rules(self) -> TodoRules:
        return TodoRules.load(self._tournament)

    def on(self, step, league):
        return self._rules.on(step, league)

    def after(self, step, league):
        return self._rules.after(step, league)


def personal_items(ctx: TodoContext) -> dict[int, list[TodoItem]]:
    """``{user id: [TodoItem]}``: for each interviewer with an account, their "score this team"
    items that are due now and not dismissed. One set of queries for the tournament."""
    facts = _facts(ctx)
    if facts is None or not facts.scheduled:
        return {}
    found = _personal(facts, ctx.rules, ctx.now, ctx.item, dismissed=ctx.dismissed.intersection)
    return {
        user_id: open_items
        for user_id, items in found.items()
        if (open_items := [item for item in items if not (item.dismissed or item.hidden)])
    }


def _facts(ctx: TodoContext) -> Facts | None:
    if _FACTS not in ctx.data and "interviews" not in ctx.data:
        _interviews(ctx)
    return ctx.data.get(_FACTS)


def _interviews(ctx: TodoContext) -> list[Interview]:
    """The interviews of the context's leagues; their :class:`Facts` go into the context."""
    leagues = {league.pk: league for league in ctx.leagues}
    interviews = list(
        Interview.objects.filter(league_id__in=leagues)
        .annotate(has_rubric=Exists(InterviewBlock.objects.filter(interview=OuterRef("pk"))))
        .order_by("pk")
    )
    for interview in interviews:
        interview.league = leagues[interview.league_id]
    if interviews:
        ctx.data[_FACTS] = Facts(ctx.tournament, interviews)
    return interviews


@dataclass
class LeagueInterview:
    interview: Interview
    has_rubric: bool
    #: Holders of the sport's interviewer role (who "Assign" spreads).
    interviewers: int
    #: Teams with fewer assignments than ``interviewers_per_team``.
    short: int
    #: The teams (ids) with enough assignments, of which a conflict leaves too few.
    gap: list[int] = field(default_factory=list)
    #: The teams (ids) without a time, when the Schedule step gave some team of the interview
    #: one.
    no_time: list[int] = field(default_factory=list)
    #: Calendar items, not yet over, that name somebody who no longer interviews their teams.
    stale: list[TeamEvent] = field(default_factory=list)
    #: Calendar items, not yet over, with the calendar's warnings this to-do raises.
    overlaps: list[tuple[TeamEvent, list[EventWarning]]] = field(default_factory=list)
    #: Submitted scores whose interviewer asks to reopen them.
    reopen: list[InterviewScore] = field(default_factory=list)
    #: Scores missing for longer than the organizers' setting.
    missing: list[Overdue] = field(default_factory=list)
    missing_due: datetime | None = None


def _live_events(facts: Facts, now) -> dict[int, TeamEvent]:
    """The interviews' calendar items that have not ended, as the calendar's check reads them."""
    ids = {slot.item_id for slot in facts.scheduled.values() if slot.ends_at > now}
    if not ids:
        return {}
    return TeamEvent.objects.prefetch_related(
        "teams", "leagues", "staff_referees", "staff_users", "fields"
    ).in_bulk(ids)


def _stale(facts: Facts, events: dict[int, TeamEvent]) -> set[int]:
    """The calendar items that name an account not assigned to any of their teams (the Schedule
    step copies the names once). An item with a team of a league not read here is not judged."""
    linked: dict[int, set[int]] = defaultdict(set)
    for (interview_id, _team_id), slot in facts.scheduled.items():
        linked[slot.item_id].add(interview_id)
    stale = set()
    for pk, event in events.items():
        team_ids = [team.pk for team in event.teams.all()]
        if any(team_id not in facts.teams for team_id in team_ids):
            continue
        assigned = {
            assignment.interviewer_id
            for interview_id in linked[pk]
            for team_id in team_ids
            for assignment in facts.assignments.get((interview_id, team_id), ())
        }
        if {user.pk for user in event.staff_users.all()} - assigned:
            stale.add(pk)
    return stale


def load(ctx: TodoContext) -> dict[int, list[LeagueInterview]]:
    """``{league_id: [LeagueInterview, ...]}`` for the context's leagues that have interviews."""
    interviews = _interviews(ctx)
    if not interviews:
        return {}
    facts: Facts = ctx.data[_FACTS]
    holders: dict[str, set[int]] = {}
    for role, user_id in held_permissions(
        person__tournament=ctx.tournament,
        role__permission__in=INTERVIEWER_ROLE_KEYS,
    ).values_list("role__permission", "person__user_id"):
        holders.setdefault(role.split(".")[0], set()).add(user_id)
    teams_of: dict[int, list[int]] = defaultdict(list)
    for team in facts.teams.values():
        teams_of[team.league_id].append(team.pk)
    events = _live_events(facts, ctx.now)
    stale = _stale(facts, events)
    warnings = {
        pk: kept
        for pk, found in (
            event_warnings(ctx.tournament, list(events.values())) if events else {}
        ).items()
        if (kept := [warning for warning in found if warning.kind in OVERLAP_KINDS])
    }
    reopen: dict[int, list[InterviewScore]] = defaultdict(list)
    for (interview_id, team_id, _user_id), score in facts.scores.items():
        if (
            score.reopen_requested_at
            and score.submitted_at
            and any(
                a.interviewer_id == score.interviewer_id
                for a in facts.assignments.get((interview_id, team_id), ())
            )
        ):
            reopen[interview_id].append(score)
    overdue: dict[int, list[Overdue]] = defaultdict(list)
    if facts.scheduled:
        for row in overdue_scores(facts, ctx.now):
            overdue[row.interview.pk].append(row)
        if ctx.user is not None:
            own = _personal(
                facts,
                ctx.rules,
                ctx.now,
                ctx.item,
                dismissed=ctx.dismissed.intersection,
                only=ctx.user.pk,
            )
            by_league: dict[int, list[TodoItem]] = defaultdict(list)
            for item in own.get(ctx.user.pk, ()):
                by_league[item.league.pk].append(item)
            ctx.data[_OWN] = by_league
    out: dict[int, list[LeagueInterview]] = {}
    for interview in interviews:
        league = interview.league
        need = interview.interviewers_per_team
        short, gap = 0, []
        slots = {}
        for team_id in teams_of[league.pk]:
            rows = facts.assignments.get((interview.pk, team_id), ())
            if len(rows) < need:
                short += 1
            elif sum(1 for row in rows if not facts.left_out(row)) < need:
                gap.append(team_id)
            if (slot := facts.scheduled.get((interview.pk, team_id))) is not None:
                slots[team_id] = slot
        live = sorted(
            {slot.item_id for slot in slots.values() if slot.item_id in events},
            key=lambda pk: (events[pk].starts_at, pk),
        )
        after = ctx.rules.after(SCORE_MISSING, league)
        missing = [row for row in overdue[interview.pk] if row.ended_at + after <= ctx.now]
        out.setdefault(league.pk, []).append(
            LeagueInterview(
                interview=interview,
                has_rubric=interview.has_rubric,
                interviewers=len(holders.get(league.league_type, ())),
                short=short,
                gap=gap,
                no_time=[pk for pk in teams_of[league.pk] if pk not in slots] if slots else [],
                stale=[events[pk] for pk in live if pk in stale],
                overlaps=[(events[pk], warnings[pk]) for pk in live if pk in warnings],
                reopen=reopen[interview.pk],
                missing=missing,
                missing_due=missing[0].ended_at + after if missing else None,
            )
        )
    return out


def items(league: League, ctx: TodoContext) -> list[TodoItem]:
    found = ctx.data.get("interviews", {}).get(league.pk)
    if not found:
        return []
    slug = ctx.tournament.slug
    sport = f"?sport={league.league_type}"
    common = {
        "stage": None,
        "phase": PHASE_SETUP + 6,
        "cap": Cap.INTERVIEWS_CONFIGURE,
        "due": ctx.event_start,
        "done": False,
        "required": True,
    }
    out = []
    for data in found:
        out += _interview_items(ctx, league, data, len(found) > 1, common, slug, sport)
    out += ctx.data.get(_OWN, {}).get(league.pk, ())
    if not found[0].interviewers:
        # One item per sport, shared by its leagues.
        out.append(
            ctx.item(
                key=f"interviews:{league.league_type}:no_interviewers",
                league=None,
                cap_sport=league.league_type,
                title=f"No interviewers for {league.get_league_type_display().lower()}",
                hint="Give someone the Interviewer role under People.",
                url=reverse("interviews:hub", kwargs={"slug": slug}) + sport,
                step="interview_interviewers",
                **common,
            )
        )
    return out


def _s(n: int) -> str:
    return "" if n == 1 else "s"


def _interview_items(ctx, league, data, several, common, slug, sport) -> list[TodoItem]:
    label = f"{data.interview.name} ({league.abbrev})" if several else league.abbrev
    suffix = f":{data.interview.pk}" if several else ""
    need = data.interview.interviewers_per_team

    def url(name):
        return reverse(f"interviews:{name}", kwargs={"slug": slug}) + sport

    def item(name, **fields):
        return ctx.item(
            key=f"league:{league.pk}:{name}{suffix}", league=league, **{**common, **fields}
        )

    out = []
    if not data.has_rubric:
        out.append(
            item(
                "interview_rubric",
                title=f"The {label} interview has no rubric",
                hint="Interviewers need a rubric to score the teams.",
                url=reverse(
                    "interviews:interview_edit", kwargs={"slug": slug, "pk": data.interview.pk}
                ),
                step="interview_rubric",
            )
        )
    if data.interviewers and data.short:
        many = data.short != 1
        out.append(
            item(
                "interview_short",
                title=(
                    f"{data.short} {label} team{'s' if many else ''} "
                    f"{'have' if many else 'has'} fewer than {need} interviewer{_s(need)}"
                ),
                hint="Assign interviewers on the Interviewers tab.",
                url=url("assignments"),
                step="interview_assign",
            )
        )

    def per_team(name, teams):
        """One key per team, so a dismissal does not hide the next team with that problem."""
        return tuple(f"league:{league.pk}:{name}:{data.interview.pk}:{pk}" for pk in teams)

    if data.gap:
        n = len(data.gap)
        out.append(
            item(
                "interview_conflict_gap",
                title=(
                    f"{n} {label} team{_s(n)} "
                    f"{'has' if n == 1 else 'have'} fewer than {need} "
                    f"interviewer{_s(need)} because of a conflict"
                ),
                covers=per_team("interview_conflict_gap", data.gap),
                hint=(
                    "Assign another interviewer on the Interviewers tab, or confirm the "
                    "assignment there."
                ),
                url=url("assignments"),
                step="conflict_gap",
            )
        )
    if data.no_time:
        n = len(data.no_time)
        out.append(
            item(
                NO_TIME,
                title=(f"{n} {label} team{_s(n)} {'has' if n == 1 else 'have'} no interview time"),
                covers=per_team(NO_TIME, data.no_time),
                hint=f"Schedule them on the Schedule step. {BY_STEP}",
                url=url("schedule"),
                step="interview_no_time",
            )
        )
    if data.stale:
        n = len(data.stale)
        out.append(
            item(
                NAMES_STALE,
                title=(
                    f"{n} {label} interview{_s(n)} on the calendar "
                    f"name{'s' if n == 1 else ''} people who no longer interview the team"
                ),
                hint=(
                    f"Run the Schedule step again for them, or edit the calendar item. {BY_STEP}"
                ),
                url=url("schedule"),
                step="interview_names_stale",
                due=data.stale[0].starts_at,
                covers=tuple(
                    f"league:{league.pk}:{NAMES_STALE}:{event.pk}" for event in data.stale
                ),
            )
        )
    if data.overlaps:
        n = len(data.overlaps)
        lines = summarise([w for _, found in data.overlaps for w in found], _NAMED)
        out.append(
            item(
                OVERLAP,
                title=f"{n} {label} interview{_s(n)} overlap{'s' if n == 1 else ''} something else",
                hint=f"{'; '.join(lines)}. Move one of the two. {BY_STEP}",
                url=url("schedule"),
                step="interview_overlap",
                due=data.overlaps[0][0].starts_at,
                # One per overlap, so each is dismissed on its own and a new one comes back.
                covers=tuple(
                    dict.fromkeys(
                        f"league:{league.pk}:{OVERLAP}:{event.pk}:{w.kind}:"
                        f"{crc32(w.text.encode()):08x}"
                        for event, found in data.overlaps
                        for w in found
                    )
                ),
            )
        )
    if data.reopen:
        n = len({score.interviewer_id for score in data.reopen})
        # The time of the request: dismissing one does not hide the next.
        covers = tuple(
            f"league:{league.pk}:interview_reopen:{score.pk}:"
            f"{score.reopen_requested_at.astimezone(UTC):%Y%m%dT%H%M%S}"
            for score in data.reopen
        )
        out.append(
            item(
                "interview_reopen_asked",
                title=(
                    f"{n} interviewer{_s(n)} ask{'s' if n == 1 else ''} to change a "
                    f"submitted score in {label}"
                ),
                hint="Reopen it on the team's page of the Status tab; dismiss to say no.",
                url=url("status"),
                step="reopen_asked",
                required=False,
                due=None,
                since=oldest_open(
                    ctx, covers, [score.reopen_requested_at for score in data.reopen]
                ),
                covers=covers,
            )
        )
    if data.missing:
        n = len(data.missing)
        out.append(
            item(
                SCORE_MISSING,
                title=(
                    f"{n} interview score{_s(n)} in {label} "
                    f"{'is' if n == 1 else 'are'} missing after the interview"
                ),
                hint=f"See who has not submitted on the Status tab. {BY_STEP}",
                url=url("status"),
                step="interview_score_missing",
                due=data.missing_due,
                during_event=True,
                covers=tuple(_missing_cover(row) for row in data.missing),
            )
        )
    return out
