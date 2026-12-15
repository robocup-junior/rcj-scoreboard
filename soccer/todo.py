"""Soccer's to-do items (#386): the setup checklist, then each stage from teams to winners."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from itertools import pairwise
from urllib.parse import urlencode

from django.db.models import Count, Exists, OuterRef, Q
from django.urls import reverse
from django.utils import timezone

from core.models import League, PersonAvailability, Stage, StageEntry
from core.roles import Cap
from core.setup import wizard
from core.setup.todo import (
    PHASE_SETUP,
    PHASE_STAGE_STEP,
    PHASE_STAGES,
    TodoContext,
    TodoItem,
    TodoSport,
)
from core.stage_summary import FixtureSummary, fixture_summaries
from inspection.models import LeagueInspection, Robot
from inspection.service import robots_per_team
from inspection.sports import hooks_for
from soccer.models import (
    KNOCKOUT_SINGLE_ROUND,
    STAGE_TYPE_SWISS,
    Match,
    Referee,
    ScheduleTemplate,
)
from soccer.publish.todo import publish_changes_item
from soccer.referees.conflict_alerts import open_conflicts
from soccer.results.team_notes import pending_reviews
from soccer.schedule import warnings as registry
from soccer.schedule.clash_notices import clash_notices
from soccer.schedule.problems import outside_hours
from soccer.schedule.rest_prediction import predicted_rest_problems
from soccer.services.advance import advance_state
from soccer.stages import series
from soccer.stages.withdrawals import open_matches_of


@dataclass
class SoccerData:
    summaries: dict[int, FixtureSummary]
    entry_counts: dict[int, int]
    #: ``{stage id: groups}``: the group numbers a stage's entries carry (a group phase).
    entered_groups: dict[int, int]
    referees_ready: bool
    referees_per_match: int
    inspection_leagues: frozenset[int]
    #: ``{league_id: ([ids of robots above robots per team], robots per team)}``, only leagues
    #: with some.
    surplus_robots: dict = field(default_factory=dict)
    #: The shared clash notices: a team in two places at once (red, M-C4b) or dangerously
    #: close to its other schedule items (amber, SSC-024).
    clash_notices: list = field(default_factory=list)
    #: ``(match, notice)``: a match still to play in its table's closed hours (red, SSC-038).
    closed_hours: list = field(default_factory=list)
    #: ``{league_id: NextRound}``: the next upcoming round with matches still internal (D-W-34).
    next_rounds: dict = field(default_factory=dict)
    #: ``{league_id: published}`` of the final ranking (D-V4-14).
    final_ranking_state: dict = field(default_factory=dict)
    note_reviews: list = field(default_factory=list)
    #: Referee conflicts of interest standing after a change (D-V1-14).
    referee_conflicts: list = field(default_factory=list)
    #: ``(stage entry, [open matches])`` of each withdrawn team that still has open matches.
    withdrawn_open: list = field(default_factory=list)
    #: Played matches without a time: taken off the calendar, they wait in its tray.
    played_untimed: list = field(default_factory=list)
    #: Matches placed on a day outside the tournament dates (a confirmed warning allows it).
    outside_dates: list = field(default_factory=list)
    #: Matches without a time that only fit by breaking a team's rest (REQ-SSC-027).
    rest_predictions: list = field(default_factory=list)


def _outside_dates(tournament, stages, tz) -> list:
    """The matches of ``stages`` whose start falls outside the tournament's days."""
    first = timezone.make_aware(datetime.combine(tournament.start_date, datetime.min.time()), tz)
    after = timezone.make_aware(datetime.combine(tournament.end_date, datetime.min.time()), tz)
    after += timedelta(days=1)
    return list(
        Match.objects.filter(stage__in=stages, is_bye=False, scheduled_start__isnull=False)
        .exclude(status__in=[Match.Status.CANCELLED, Match.Status.WITHDRAWN_FORFEIT])
        .exclude(scheduled_start__gte=first, scheduled_start__lt=after)
        .select_related("stage__league")
        .order_by("scheduled_start", "pk")
    )


def _withdrawn_with_open_matches(stages) -> list:
    out = []
    entries = StageEntry.objects.filter(stage__in=stages, status=StageEntry.Status.WITHDRAWN)
    for entry in entries.select_related("team", "stage"):
        matches = open_matches_of(entry.team_id, entry.stage)
        if matches:
            out.append((entry, matches))
    return out


@dataclass
class NextRound:
    stage: Stage
    title: str
    internal: int
    total: int
    first_start: datetime | None


def next_rounds_to_publish(stages_by_league) -> dict[int, NextRound]:
    """For each league the first round (stage order, then round order) that still has an
    internal match a host could publish and is not completely played yet. Whether times,
    tables or opponents are known does not matter: the host decides (D-W-34)."""
    from soccer.stages.sections import sections

    stages = [s for group in stages_by_league.values() for s in group]
    if not stages:
        return {}
    by_stage: dict[int, list] = {}
    for match in (
        Match.objects.filter(stage__in=stages, is_bye=False)
        .select_related("stage_round")
        .order_by("sequence", "id")
    ):
        by_stage.setdefault(match.stage_id, []).append(match)
    out: dict[int, NextRound] = {}
    for league_id, group in stages_by_league.items():
        for stage in group:
            for title, matches in sections(stage, by_stage.get(stage.pk, [])):
                live = [m for m in matches if m.status != Match.Status.CANCELLED]
                internal = [m for m in live if not m.is_published]
                if not internal or all(m.status in Match.REPORTED_STATUSES for m in live):
                    continue
                starts = [m.scheduled_start for m in live if m.scheduled_start]
                out[league_id] = NextRound(
                    stage, title, len(internal), len(live), min(starts) if starts else None
                )
                break
            if league_id in out:
                break
    return out


def _surplus_robots(profiles) -> dict:
    """``{league_id: (robot ids above robots per team, robots per team)}`` for the leagues of
    ``profiles`` (their ``LeagueInspection`` rows) that have such robots; one query."""
    limits = {profile.league_id: robots_per_team(profile) for profile in profiles}
    if not limits:
        return {}
    above = Q()
    for league_id, limit in limits.items():
        above |= Q(team__league_id=league_id, number__gt=limit)
    out: dict[int, tuple[list[int], int]] = {}
    for league_id, pk in (
        Robot.objects.filter(above).order_by("pk").values_list("team__league_id", "pk")
    ):
        out.setdefault(league_id, ([], limits[league_id]))[0].append(pk)
    return out


def _surplus_key(robot_ids) -> str:
    """A short name for exactly these robots: other robots, more or fewer give another one."""
    return hashlib.sha256(",".join(map(str, sorted(robot_ids))).encode()).hexdigest()[:12]


def load(ctx: TodoContext) -> SoccerData:
    leagues = [league for league in ctx.leagues if league.league_type == League.Type.SOCCER]
    stages = [
        stage
        for league in leagues
        for stage in ctx.stages_by_league.get(league.pk, [])
        if stage.league_app == "soccer"
    ]
    counts = list(
        StageEntry.objects.filter(stage__in=stages)
        .values_list("stage_id")
        .annotate(n=Count("pk"), groups=Count("group", distinct=True))
        .order_by()
    )
    setup = ctx.setup
    referee_flags = (
        []
        if not setup
        else list(
            Referee.objects.filter(tournament=ctx.tournament, active=True)
            .annotate(
                has_availability=Exists(
                    PersonAvailability.objects.filter(person=OuterRef("person"))
                )
            )
            .values_list("has_availability", flat=True)
        )
    )
    per_match = (
        None
        if not setup
        else ScheduleTemplate.objects.filter(tournament=ctx.tournament)
        .values_list("referees_per_match", flat=True)
        .first()
    )
    from soccer.results.overall import final_ranking_published
    from soccer.results.place_overrides import leagues_with_unpublished_change

    soccer_stages = {
        league.pk: [s for s in ctx.stages_by_league.get(league.pk, []) if s.league_app == "soccer"]
        for league in leagues
    }
    changed_places = leagues_with_unpublished_change(
        {
            league: stages[-1].pk
            for league, stages in ((lg, soccer_stages[lg.pk]) for lg in leagues)
            if stages
        }
    )
    profiles = list(LeagueInspection.objects.filter(league__in=leagues)) if setup else []
    return SoccerData(
        next_rounds=next_rounds_to_publish(soccer_stages),
        # Published, and no place changed by hand since (a change reopens the item).
        final_ranking_state={
            league.pk: final_ranking_published(league) and league.pk not in changed_places
            for league in leagues
        },
        note_reviews=(
            pending_reviews(ctx.tournament)
            if ctx.setup
            and not ctx.tournament.is_archived
            and (ctx.staff is None or Cap.RESULTS_CORRECT in ctx.staff.caps(sport="soccer"))
            else []
        ),
        clash_notices=clash_notices(ctx.tournament),
        closed_hours=outside_hours(ctx.tournament),
        # Optional items only: never a next step, so pages that only pick one skip it.
        rest_predictions=predicted_rest_problems(ctx.tournament, stages) if setup else [],
        referee_conflicts=open_conflicts(tournament_id=ctx.tournament.pk),
        withdrawn_open=_withdrawn_with_open_matches(stages),
        outside_dates=_outside_dates(ctx.tournament, stages, ctx.tz),
        played_untimed=list(
            Match.objects.filter(
                stage__in=stages,
                status=Match.Status.COMPLETED,
                scheduled_start__isnull=True,
                is_bye=False,
            ).order_by("stage_id", "sequence", "pk")
        )
        if setup
        else [],
        # Only people with a role read the unpublished-changes count (V8-20).
        summaries=fixture_summaries(stages, with_changes=ctx.staff is None or ctx.staff.has_role),
        entry_counts={stage_id: n for stage_id, n, _ in counts},
        entered_groups={stage_id: groups for stage_id, _, groups in counts if groups},
        referees_ready=any(referee_flags),
        referees_per_match=1 if per_match is None else per_match,
        inspection_leagues=frozenset(profile.league_id for profile in profiles),
        surplus_robots=_surplus_robots(profiles),
    )


def items(league: League, ctx: TodoContext) -> list[TodoItem]:
    data: SoccerData = ctx.data["soccer"]
    stages = [s for s in ctx.stages_by_league.get(league.pk, []) if s.league_app == "soccer"]
    out: list[TodoItem] = _setup_items(league, ctx, data, stages) if ctx.setup else []
    return _with_stages(out, league, ctx, data, stages)


def _setup_items(league, ctx, data, stages) -> list[TodoItem]:
    league_kw = {"slug": ctx.tournament.slug, "abbrev": league.abbrev}
    slug = ctx.tournament.slug
    out: list[TodoItem] = []

    def add(**kwargs):
        out.append(ctx.item(league=kwargs.pop("league", league), **kwargs))

    referees_done = data.referees_per_match == 0 or data.referees_ready
    add(
        key="tournament:referees",
        league=None,
        stage=None,
        phase=PHASE_SETUP + 1,
        title="Referees with availability",
        hint=(
            "Referees per match is 0, so none are needed."
            if data.referees_per_match == 0
            else "Add referees and when they can referee, or set Referees per match to 0."
        ),
        url=reverse("tournament:referee_list", kwargs={"slug": slug}),
        cap=Cap.REFEREES_MANAGE,
        required=True,
        due=ctx.event_start,
        done=referees_done,
        step="referees",
    )
    team_count = ctx.team_counts.get(league.pk, 0)
    add(
        key=f"league:{league.pk}:teams",
        stage=None,
        phase=PHASE_SETUP + 2,
        title="Add the teams",
        hint=f"{team_count} team{'s' if team_count != 1 else ''} so far.",
        url=reverse("tournament:team_list", kwargs=league_kw),
        cap=Cap.LEAGUE_CONFIGURE,
        required=True,
        due=ctx.event_start,
        done=team_count > 0,
        step="teams",
    )
    add(
        key=f"league:{league.pk}:inspection",
        stage=None,
        phase=PHASE_SETUP + 3,
        title="Inspection points",
        hint="Only if robots are inspected.",
        url=reverse("inspection:setup", kwargs={"slug": slug})
        + f"?sport={league.league_type}#insp-{league.abbrev}",
        cap=Cap.LEAGUE_CONFIGURE,
        required=False,
        due=ctx.event_start,
        done=league.pk in data.inspection_leagues,
        step="inspection",
    )
    surplus = data.surplus_robots.get(league.pk)
    if surplus:
        robot_ids, rpt = surplus
        n = len(robot_ids)
        add(
            key=f"league:{league.pk}:surplus_robots:{_surplus_key(robot_ids)}",
            stage=None,
            phase=PHASE_SETUP + 3,
            title=(
                f"{n} robots are above the robots per team. Remove them…"
                if n != 1
                else "1 robot is above the robots per team. Remove it…"
            ),
            hint=(
                f"Robots per team is {rpt}; some teams still have robots {rpt + 1} or more. "
                "Open the list to remove them, or dismiss this if they are meant to be there."
            ),
            url=hooks_for(league.league_type).surplus_robots_url(league),
            cap=Cap.LEAGUE_CONFIGURE,
            required=False,
            due=ctx.event_start,
            done=False,
            step="surplus_robots",
        )
    # The plan is the setup Stages step's job (ST-001): done once the last stage has the tick
    # "This is the last round" (F04).
    add(
        key=f"league:{league.pk}:plan",
        stage=None,
        phase=PHASE_SETUP + 4,
        title="Plan the stages",
        hint=(
            'Add the remaining stages, then tick "This is the last round" on the last one.'
            if stages
            else "Swiss rounds, groups, knockout: add every stage the league plays."
        ),
        url=reverse("tournament:stage_series", kwargs={"slug": slug}) + f"#series-{league.abbrev}",
        cap=Cap.LEAGUE_CONFIGURE,
        required=True,
        due=ctx.event_start,
        done=series.plan_complete(stages, wizard.series_meta(ctx.tournament), data.entered_groups),
        step="plan",
    )

    return out


def _with_stages(out, league, ctx, data, stages) -> list[TodoItem]:
    # --- Each stage ---------------------------------------------------------------------
    follower = dict(pairwise(stages))
    for index, stage in enumerate(stages):
        out.extend(_stage_items(league, stage, index, follower.get(stage), stages, ctx, data))
    out.extend(_clash_items(league, stages, ctx, data))
    out.extend(_closed_hours_items(league, stages, ctx, data))
    out.extend(_rest_prediction_items(league, stages, ctx, data))
    out.extend(_publish_next_round_items(league, stages, ctx, data))
    out.extend(_overall_results_items(league, stages, ctx, data))
    for match in data.note_reviews:
        if match.stage.league_id != league.pk:
            continue
        out.append(
            ctx.item(
                key=f"league:{league.pk}:match_note:{match.pk}",
                league=league,
                stage=match.stage,
                phase=PHASE_STAGES,
                step="match_note",
                title=f"Review the note on match {match.code}",
                hint=(
                    f"{match.home_label} vs {match.away_label}. "
                    "Decide what the next referees should see."
                ),
                url=reverse(
                    "soccer:match_note_review",
                    kwargs={"slug": ctx.tournament.slug, "number": match.number},
                ),
                cap=Cap.RESULTS_CORRECT,
                required=True,
                requires_confirmation=True,
                during_event=True,
                due=match.next_kickoff,
                done=False,
            )
        )
    out.extend(_referee_conflict_items(league, stages, ctx, data))
    out.extend(_withdrawn_items(league, stages, ctx, data))
    out.extend(_played_untimed_items(league, stages, ctx, data))
    out.extend(_outside_dates_items(league, stages, ctx, data))
    return out


def _outside_dates_items(league, stages, ctx, data) -> list[TodoItem]:
    """ "SO-12 is outside the tournament dates": open until the match is placed on a tournament day.

    The calendar shows the day it is on, marked, so it can be dragged back in. Saving it there
    took a confirmed warning, so it stays on the list instead of being refused.
    """
    stage_index = {stage.pk: index for index, stage in enumerate(stages)}
    out = []
    for match in data.outside_dates:
        if match.stage_id not in stage_index:
            continue
        day = match.scheduled_start.astimezone(ctx.tz)
        out.append(
            ctx.item(
                key=f"league:{league.pk}:outside_dates:{match.pk}",
                league=league,
                stage=stages[stage_index[match.stage_id]],
                phase=PHASE_STAGES + stage_index[match.stage_id] * PHASE_STAGE_STEP + 8,
                step="outside_dates",
                title=f"{match.code} is outside the tournament dates",
                hint=(
                    f"It is placed on {day:%a} {day.day} {day:%b}, which is not a tournament day. "
                    "Move it onto a tournament day on the calendar."
                ),
                url=reverse(
                    "soccer:match_schedule",
                    kwargs={"slug": ctx.tournament.slug, "number": match.number},
                ),
                cap=Cap.SCHEDULE_EDIT,
                required=True,
                due=match.scheduled_start,
                done=False,
            )
        )
    return out


def _played_untimed_items(league, stages, ctx, data) -> list[TodoItem]:
    """Optional: "SO-12 was played but has no time", one per played match off the calendar.

    Its result stays; the item only reminds that the calendar no longer shows when it was
    played. It goes away when the match gets a time again, or a host dismisses it.
    """
    stage_index = {stage.pk: index for index, stage in enumerate(stages)}
    out = []
    for match in data.played_untimed:
        if match.stage_id not in stage_index:
            continue
        out.append(
            ctx.item(
                key=f"league:{league.pk}:played_untimed:{match.pk}",
                league=league,
                stage=stages[stage_index[match.stage_id]],
                phase=PHASE_STAGES + stage_index[match.stage_id] * PHASE_STAGE_STEP + 9,
                step="played_untimed",
                title=f"{match.code} was played but has no time",
                hint=(
                    "It waits under Played matches without a time or field on the calendar. Drag it "
                    "onto the calendar, or dismiss this if the time does not matter."
                ),
                url=reverse(
                    "soccer:match_schedule",
                    kwargs={"slug": ctx.tournament.slug, "number": match.number},
                ),
                cap=Cap.SCHEDULE_EDIT,
                required=False,
                due=None,
                done=False,
            )
        )
    return out


def _referee_conflict_items(league, stages, ctx, data) -> list[TodoItem]:
    """ "Referee X has a conflict in match Y": open while the assignment stands (D-V1-14).

    Only for the people who can change referee assignments (``REFEREES_MANAGE``). It goes
    when the referee is swapped, the conflict is removed or a host confirms it by assigning.
    """
    stage_index = {stage.pk: index for index, stage in enumerate(stages)}
    out = []
    for conflict in data.referee_conflicts:
        match = conflict.match
        if match.stage.league_id != league.pk or match.stage_id not in stage_index:
            continue
        out.append(
            ctx.item(
                key=f"league:{league.pk}:referee_conflict:{match.pk}:{conflict.row.referee_id}",
                league=league,
                stage=match.stage,
                phase=PHASE_STAGES + stage_index[match.stage_id] * PHASE_STAGE_STEP + 9,
                step="referee_conflict",
                title=f"{conflict.referee} has a conflict in {match.code}",
                hint=f"{conflict.label.capitalize()}. Swap the referee for someone without one.",
                url=reverse(
                    "soccer:match_edit",
                    kwargs={"slug": ctx.tournament.slug, "number": match.number},
                ),
                cap=Cap.REFEREES_MANAGE,
                required=True,
                due=match.scheduled_start,
                done=False,
            )
        )
    return out


def _publish_next_round_items(league, stages, ctx, data) -> list[TodoItem]:
    """D-W-34: always a to-do to publish the next upcoming round, even when its information is
    not complete (a match without a time reads "to be scheduled" to teams)."""
    if not stages:
        return []
    nxt = data.next_rounds.get(league.pk)
    kw = {"slug": ctx.tournament.slug, "abbrev": league.abbrev}
    if nxt is None:
        if not any(data.summaries.get(s.pk) for s in stages):
            return []
        return [
            ctx.item(
                key=f"league:{league.pk}:publish_next_round",
                league=league,
                stage=None,
                phase=PHASE_STAGES + len(stages) * PHASE_STAGE_STEP,
                step="publish_next_round",
                title="No upcoming round is waiting to be published",
                hint="Every upcoming round is published. A new round shows up here once it exists.",
                url=reverse("soccer:stage_publish", kwargs={**kw, "pk": stages[-1].pk}),
                cap=Cap.SCHEDULE_EDIT,
                required=False,
                due=None,
                done=True,
            )
        ]
    index = stages.index(nxt.stage) if nxt.stage in stages else 0
    return [
        ctx.item(
            key=f"league:{league.pk}:publish_next_round",
            league=league,
            stage=nxt.stage,
            phase=PHASE_STAGES + index * PHASE_STAGE_STEP + 3,
            step="publish_next_round",
            title=f"Publish the next round ({nxt.title})",
            hint=(
                f"{nxt.internal} of {nxt.total} match{'es' if nxt.total != 1 else ''} in "
                f"{nxt.stage.name} {'is' if nxt.internal == 1 else 'are'} internal. You can "
                "publish before everything is known: a match without a time reads "
                "\u201cto be scheduled\u201d."
            ),
            url=reverse("soccer:stage_publish", kwargs={**kw, "pk": nxt.stage.pk}),
            cap=Cap.SCHEDULE_EDIT,
            required=False,
            due=nxt.first_start,
            done=False,
            ready=True,
        )
    ]


def _overall_results_items(league, stages, ctx, data) -> list[TodoItem]:
    """D-V4-14: the final ranking stays internal until a host publishes it."""
    if not stages:
        return []
    last = stages[-1]
    summary = data.summaries.get(last.pk)
    complete = summary is not None and summary.is_complete
    index = len(stages) - 1
    kw = {"slug": ctx.tournament.slug, "abbrev": league.abbrev}
    published = data.final_ranking_state.get(league.pk, False)
    return [
        ctx.item(
            key=f"league:{league.pk}:publish_final_ranking",
            league=league,
            stage=last,
            phase=PHASE_STAGES + index * PHASE_STAGE_STEP + 8,
            step="publish_final_ranking",
            title="Publish the final ranking",
            hint=(
                "Published: everyone sees it as the final ranking."
                if published
                else (
                    "Review it on the standings page, fix results if needed, then publish. "
                    "Until then the public sees the live standings only."
                    if complete
                    else "Ready once the last stage is complete."
                )
            ),
            url=reverse("soccer:stage_standings", kwargs={**kw, "pk": last.pk}),
            cap=Cap.SCHEDULE_EDIT,
            required=True,
            due=None,
            done=published,
            ready=complete,
            waits_for=f"{last.name} is over",
        ),
    ]


def _withdrawn_items(league, stages, ctx, data) -> list[TodoItem]:
    """Urgent: "RoboRats withdrew: 2 open matches need a decision" (ISS-7).

    Open until none of the team's matches is scheduled: forfeited, cancelled or replaced.
    Due now (or at the first open match, if that is earlier), so it sits with the overdue items.
    """
    stage_index = {stage.pk: index for index, stage in enumerate(stages)}
    now = timezone.now()
    out = []
    for entry, matches in data.withdrawn_open:
        if entry.stage.league_id != league.pk or entry.stage_id not in stage_index:
            continue
        count = len(matches)
        starts = [m.scheduled_start for m in matches if m.scheduled_start]
        out.append(
            ctx.item(
                key=f"league:{league.pk}:withdrawn:{entry.pk}",
                league=league,
                stage=entry.stage,
                phase=PHASE_STAGES + stage_index[entry.stage_id] * PHASE_STAGE_STEP + 9,
                step="withdrawn_matches",
                title=(
                    f"{entry.team.name} withdrew: {count} open match{'es' if count != 1 else ''} "
                    "need a decision"
                ),
                hint="Forfeit each match if the team might come back; reschedule the rounds if not.",
                url=reverse(
                    "tournament:entry_list",
                    kwargs={
                        "slug": ctx.tournament.slug,
                        "abbrev": league.abbrev,
                        "pk": entry.stage_id,
                    },
                ),
                cap=Cap.SCHEDULE_EDIT,
                required=True,
                due=min([now, *starts]),
                done=False,
            )
        )
    return out


def _clash_items(league, stages, ctx, data) -> list[TodoItem]:
    """The shared clash notice as a to-do (SSC-024, Q6-5): "Resolve 3 matches of SIR Swiss that
    are dangerously close to a team's other schedule items", and the same for a team in two
    places at once. Confirmed clashes stay in the schedule, so the item stays open until the
    matches are moved; dismissing it covers these matches only.
    """
    stage_index = {stage.pk: index for index, stage in enumerate(stages)}
    out = []
    for notice in data.clash_notices:
        stage = notice.stage
        if stage.league_id != league.pk or stage.pk not in stage_index:
            continue
        out.append(
            ctx.item(
                key=notice.key,
                covers=notice.pair_keys,
                league=league,
                stage=stage,
                phase=PHASE_STAGES + stage_index[stage.pk] * PHASE_STAGE_STEP + 8,
                step=notice.kind,
                title=notice.todo_title,
                hint="",
                url=notice.url,
                cap=Cap.SCHEDULE_EDIT,
                required=True,
                due=notice.due,
                done=False,
                notice=notice,
            )
        )
    return out


def _closed_hours_items(league, stages, ctx, data) -> list[TodoItem]:
    """ "M12 is outside its field's hours": open until the match is back inside them (SSC-038).

    A match left in hours that closed later (a ceremony cut them) or moved there with the red
    confirmation stays on the list until someone moves it, like a double booking. A match on a
    day outside the tournament dates gets that item instead (``_outside_dates_items``).
    """
    stage_index = {stage.pk: index for index, stage in enumerate(stages)}
    outside_dates = {match.pk for match in data.outside_dates}
    out = []
    for match, notice in data.closed_hours:
        if match.stage.league_id != league.pk or match.stage_id not in stage_index:
            continue
        if match.pk in outside_dates:
            continue
        stage = stages[stage_index[match.stage_id]]
        out.append(
            ctx.item(
                key=f"league:{league.pk}:outside_hours:{match.pk}",
                league=league,
                stage=stage,
                phase=PHASE_STAGES + stage_index[stage.pk] * PHASE_STAGE_STEP + 8,
                step="outside_hours",
                title=f"{match.code} is outside its field's hours",
                hint=f"{notice} Move it into the field's hours.",
                url=reverse(
                    "soccer:match_schedule",
                    kwargs={"slug": ctx.tournament.slug, "number": match.number},
                ),
                cap=Cap.SCHEDULE_EDIT,
                required=True,
                due=match.scheduled_start,
                done=False,
            )
        )
    return out


def _rest_prediction_items(league, stages, ctx, data) -> list[TodoItem]:
    """ "M7 only fits if a team is dangerously close to its other match" (REQ-SSC-027).

    A match without a time squeezed between matches that have one, predicted from the stored
    times (``soccer.schedule.rest_prediction``). Low priority: optional and undated. It goes
    when the match gets a time or the matches around it move.
    """
    stage_index = {stage.pk: index for index, stage in enumerate(stages)}
    out = []
    for prediction in data.rest_predictions:
        match = prediction.match
        if match.stage_id not in stage_index:
            continue
        index = stage_index[match.stage_id]
        stage = stages[index]
        minutes = match.stage.league.tournament.schedule_template.rest_threshold_minutes
        if match.stage.league.tournament.schedule_template.autoplace_enabled:
            url = reverse(
                "soccer:stage_rest_clashes",
                kwargs={"slug": ctx.tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
            )
            how = "Pick one of the suggested slots, or move the matches around it."
        else:
            url = reverse(
                "soccer:match_schedule",
                kwargs={"slug": ctx.tournament.slug, "number": match.number},
            )
            how = "Give it a time by hand, or move the matches around it."
        out.append(
            ctx.item(
                key=f"league:{league.pk}:rest_prediction:{match.pk}",
                league=league,
                stage=stage,
                phase=PHASE_STAGES + index * PHASE_STAGE_STEP + 8,
                step="rest_prediction",
                title=f"{match.code} {registry.get(registry.TEAM_REST).only_fits}",
                hint=(
                    f"Not scheduled yet. Between {prediction.after.astimezone(ctx.tz):%a %H:%M} "
                    f"and {prediction.before.astimezone(ctx.tz):%a %H:%M} there is room for the "
                    f"match, but not for {minutes} minutes of rest before and after it. {how}"
                ),
                url=url,
                cap=Cap.SCHEDULE_EDIT,
                required=False,
                due=None,
                done=False,
            )
        )
    return out


def _stage_items(league, stage, index, following, stages, ctx, data) -> list[TodoItem]:
    summary = data.summaries.get(stage.pk)
    config = getattr(stage, "soccer_config", None)
    seeded = config is not None and config.seed_source_stage_id is not None
    kw = {"slug": ctx.tournament.slug, "abbrev": league.abbrev, "pk": stage.pk}
    base = PHASE_STAGES + index * PHASE_STAGE_STEP
    early_due = (summary.first_start if summary else None) or ctx.event_start
    entries = data.entry_counts.get(stage.pk, 0)
    out: list[TodoItem] = []

    def add(step, number, **kwargs):
        out.append(
            ctx.item(
                key=f"league:{league.pk}:stage:{stage.pk}:{step}",
                league=league,
                stage=stage,
                phase=base + number,
                step=step,
                **kwargs,
            )
        )

    if not seeded or summary:
        # A seeded stage is filled and generated by Advance on the stage before it.
        if not seeded:
            add(
                "add_teams",
                1,
                title=f"Add teams to {stage.name}",
                hint=f"{entries} team{'s' if entries != 1 else ''} entered.",
                url=reverse("tournament:entry_list", kwargs=kw),
                cap=Cap.LEAGUE_CONFIGURE,
                required=True,
                due=early_due,
                done=bool(entries or summary),
            )
        add(
            "generate_fixtures",
            2,
            title=f"Generate fixtures for {stage.name}",
            hint="" if (entries or summary) else "Add teams first.",
            url=reverse("tournament:stage_generate_fixtures_confirm", kwargs=kw),
            cap=Cap.SCHEDULE_EDIT,
            required=True,
            due=early_due,
            done=summary is not None,
            ready=bool(entries or summary),
            waits_for=f"teams are added to {stage.name}",
        )
        add(
            "autoplace",
            3,
            title=f"Schedule {stage.name} on the calendar",
            hint=(
                f"{summary.unscheduled_count} match(es) without a time."
                if summary and summary.unscheduled_count
                else ("" if summary else "Generate fixtures first.")
            ),
            url=reverse("tournament:stage_autoplace_confirm", kwargs=kw),
            cap=Cap.SCHEDULE_EDIT,
            required=True,
            due=early_due,
            done=summary is not None and not summary.unscheduled_count,
            ready=summary is not None,
            waits_for=f"fixtures are generated for {stage.name}",
        )
        unpublished = summary.unpublished_count if summary else 0
        add(
            "publish",
            3,
            title=(
                f"The schedule of {unpublished} match{'es' if unpublished != 1 else ''} in {stage.name} "
                f"{'is' if unpublished == 1 else 'are'} not published yet"
                if unpublished
                else f"All matches in {stage.name} are published"
            ),
            hint=(
                "Teams and the public cannot see the times and fields of internal matches. "
                "Results and standings are public already. Optional: publish when ready."
            ),
            url=reverse("soccer:stage_publish", kwargs=kw),
            cap=Cap.SCHEDULE_EDIT,
            required=False,
            due=early_due,
            done=summary is None or not unpublished,
            ready=summary is not None,
        )
        # Published matches that were changed since (P-P2): soccer/publish/todo.py.
        publish_changes_item(add, ctx, league, stage, summary, kw=kw, due=early_due)
        outstanding = summary.outstanding_count if summary else 0
        add(
            "enter_results",
            4,
            title=f"Enter results for {stage.name}",
            hint=(
                f"{outstanding} match(es) still to score."
                if outstanding
                else ("" if summary else "Generate fixtures first.")
            ),
            # Open on this league's unscored matches, not the whole tournament (W-23).
            url=(
                reverse("soccer:results_entry", kwargs={"slug": ctx.tournament.slug})
                + "?"
                + urlencode({"league": league.abbrev, "unscored": "1"})
            ),
            cap=Cap.RESULTS_ENTER,
            required=True,
            due=summary.oldest_unscored_start if summary else None,
            done=summary is not None and not outstanding,
            ready=summary is not None,
            waits_for=f"fixtures are generated for {stage.name}",
            during_event=True,
        )
        if stage.stage_type == STAGE_TYPE_SWISS and summary and not summary.round_plan_unknown:
            config = getattr(stage, "soccer_config", None)
            if config is not None and config.auto_pair_next_round and summary.current_round > 1:
                # Rounds from 2 on are paired by the host's setting; placing and publishing
                # their matches stays manual. Done once the paired round has times.
                add(
                    "swiss_round_ready",
                    5,
                    title=f"Round {summary.current_round} is paired: schedule and publish its matches",
                    hint=(
                        f"{summary.unscheduled_count} match(es) without a time."
                        if summary.unscheduled_count
                        else ""
                    ),
                    url=reverse("tournament:stage_autoplace_confirm", kwargs=kw),
                    cap=Cap.SCHEDULE_EDIT,
                    required=True,
                    due=None,
                    done=not summary.unscheduled_count,
                )
            if summary.rounds_left:
                reported = not summary.outstanding_count
                add(
                    "swiss_round",
                    5,
                    title=f"Generate round {summary.current_round + 1} of {summary.round_count}",
                    hint="" if reported else "Once round results are in.",
                    url=reverse("tournament:stage_next_round_confirm", kwargs=kw),
                    cap=Cap.SCHEDULE_EDIT,
                    required=True,
                    due=ctx.now if reported else None,
                    done=False,
                    ready=reported,
                    waits_for=f"the results of round {summary.current_round} of {stage.name} are in",
                )
            else:
                add(
                    "swiss_round",
                    5,
                    title=f"Generate all {summary.round_count} rounds",
                    hint="",
                    url=reverse("tournament:stage_next_round_confirm", kwargs=kw),
                    cap=Cap.SCHEDULE_EDIT,
                    required=True,
                    due=None,
                    done=True,
                )

    if following is not None and _seeded_from(following, stage):
        target_summary = data.summaries.get(following.pk)
        done = target_summary is not None
        # The shared readiness check (the Advance page's own), asked only when there is
        # something to ask: the source is complete and the target has no fixtures yet.
        state = None
        if not done and summary is not None and summary.is_complete:
            state = advance_state(following)
        if done or (state is not None and state.is_eligible):
            add(
                "advance",
                6,
                title=f"Advance to {following.name}",
                hint=(
                    ""
                    if done or not state.under_supply
                    else "Fewer qualifiers than places: pick replacements on the Advance page."
                ),
                url=reverse("soccer:advance_preview", kwargs={**kw, "pk": following.pk}),
                cap=Cap.SCHEDULE_EDIT,
                required=True,
                due=None if done else ctx.now,
                done=done,
                ready=True,
            )
        # Otherwise there is no step yet: it is not offered until Advance could run.

    if (
        config is not None
        and config.knockout_format == KNOCKOUT_SINGLE_ROUND
        and summary is not None
        and summary.is_complete
    ):
        for place, names in _shared_places(stage):
            add(
                f"shared_place_{place}",
                8,
                title=f"{_join_names(names)} share place {place}: set the places by hand",
                hint=f"{stage.name} could not tell them apart: they were level in the stage before.",
                url=reverse("soccer:stage_standings", kwargs=kw),
                cap=Cap.SCHEDULE_EDIT,
                required=True,
                due=None,
                done=False,
            )

    return out


def _join_names(names) -> str:
    return " and ".join([", ".join(names[:-1]), names[-1]] if len(names) > 2 else names)


def _shared_places(stage) -> list[tuple[int, list[str]]]:
    """``[(place, [team names])]`` for each place several teams of a finished ranking hold."""
    from soccer.results.stage_ranking import stage_ranking

    by_place: dict[int, list[str]] = {}
    for row in stage_ranking(stage):
        if row.shared and row.place is not None:
            by_place.setdefault(row.place, []).append(row.team.name)
    return [(place, names) for place, names in sorted(by_place.items()) if len(names) > 1]


def _seeded_from(target: Stage, source: Stage) -> bool:
    config = getattr(target, "soccer_config", None)
    return config is not None and config.seed_source_stage_id == source.pk


SPORT = TodoSport(load=load, items=items)
