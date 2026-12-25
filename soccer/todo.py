"""Soccer's to-do items: the setup checklist, then each stage from teams to winners."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime
from itertools import pairwise
from urllib.parse import urlencode

from django.db.models import Count, Exists, OuterRef, Q
from django.utils import timezone

from core.calendar.hours import tournament_span
from core.models import League, PersonAvailability, Stage, StageEntry
from core.roles import Cap
from core.setup import wizard
from core.setup.todo import TodoContext, TodoItem
from core.setup.todo_items import LeagueItems
from inspection.models import LeagueInspection, Robot
from inspection.sports import hooks_for
from inspection.team_notes import notes_to_review
from soccer.inspection_gate import KIND
from soccer.models import (
    KNOCKOUT_SINGLE_ROUND,
    STAGE_TYPE_SWISS,
    Match,
    Referee,
    ScheduleTemplate,
)
from soccer.referees.conflict_alerts import open_conflicts
from soccer.results import place_overrides
from soccer.results.overall import final_ranking_published
from soccer.results.stage_ranking import final_ranking
from soccer.schedule import warnings as registry
from soccer.schedule.clash_notices import clash_notices
from soccer.schedule.problems import outside_hours
from soccer.schedule.rest_prediction import predicted_rest_problems
from soccer.services.advance import advance_state
from soccer.stages import series
from soccer.stages.sections import sections
from soccer.stages.summary import FixtureSummary, fixture_summaries
from soccer.stages.withdrawals import with_open_matches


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
    #: The shared clash notices: a team in two places at once (red) or dangerously
    #: close to its other schedule items (amber).
    clash_notices: list = field(default_factory=list)
    #: ``(match, notice)``: a match still to play in its table's closed hours (red).
    closed_hours: list = field(default_factory=list)
    #: ``{league_id: NextRound}``: the next upcoming round with matches still internal.
    next_rounds: dict = field(default_factory=dict)
    #: ``{league_id: published}`` of the final ranking.
    final_ranking_state: dict = field(default_factory=dict)
    note_reviews: list = field(default_factory=list)
    #: Referee conflicts of interest standing after a change.
    referee_conflicts: list = field(default_factory=list)
    #: ``(stage entry, [open matches])`` of each withdrawn team that still has open matches.
    withdrawn_open: list = field(default_factory=list)
    #: Played matches without a time: taken off the calendar, they wait in its tray.
    played_untimed: list = field(default_factory=list)
    #: Matches placed on a day outside the tournament dates (a confirmed warning allows it).
    outside_dates: list = field(default_factory=list)
    #: Matches without a time that only fit by breaking a team's rest.
    rest_predictions: list = field(default_factory=list)


def _outside_dates(tournament, stages) -> list:
    """The matches of ``stages`` whose start falls outside the tournament's days."""
    first, after = tournament_span(tournament)
    return list(
        Match.objects.filter(stage__in=stages, is_bye=False, scheduled_start__isnull=False)
        .holding_a_slot()
        .exclude(scheduled_start__gte=first, scheduled_start__lt=after)
        .select_related("stage__league")
        .order_by("scheduled_start", "pk")
    )


def _withdrawn_with_open_matches(stages) -> list:
    entries = StageEntry.objects.filter(stage__in=stages, status=StageEntry.Status.WITHDRAWN)
    return with_open_matches(entries.select_related("team", "stage"))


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
    tables or opponents are known does not matter: the host decides."""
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
    limits = {profile.league_id: profile.robots_per_team for profile in profiles}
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


def _soccer_stages(league, ctx) -> list[Stage]:
    return [s for s in ctx.stages_by_league.get(league.pk, []) if s.league_app == "soccer"]


def load(ctx: TodoContext) -> SoccerData:
    leagues = [league for league in ctx.leagues if league.league_type == League.Type.SOCCER]
    soccer_stages = {league.pk: _soccer_stages(league, ctx) for league in leagues}
    stages = [stage for group in soccer_stages.values() for stage in group]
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
    changed_places = place_overrides.leagues_with_unpublished_change(
        {league: soccer_stages[league.pk][-1].pk for league in leagues if soccer_stages[league.pk]}
    )
    profiles = list(LeagueInspection.objects.filter(league__in=leagues)) if setup else []
    return SoccerData(
        next_rounds=next_rounds_to_publish(soccer_stages),
        # Published, and no place changed by hand since (a change reopens the item).
        final_ranking_state={
            league.pk: final_ranking_published(league) and league.pk not in changed_places
            for league in leagues
        },
        note_reviews=notes_to_review(ctx, KIND),
        clash_notices=clash_notices(ctx.tournament),
        closed_hours=outside_hours(ctx.tournament),
        # Optional items only: never a next step, so pages that only pick one skip it.
        rest_predictions=predicted_rest_problems(ctx.tournament, stages) if setup else [],
        referee_conflicts=open_conflicts(ctx.tournament),
        withdrawn_open=_withdrawn_with_open_matches(stages),
        outside_dates=_outside_dates(ctx.tournament, stages),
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
        # Only people with a role read the unpublished-changes count.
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
    stages = _soccer_stages(league, ctx)
    out = LeagueItems(league, stages, ctx)
    if ctx.setup:
        _setup_items(out, league, ctx, data, stages)
    following = dict(pairwise(stages))
    for stage in stages:
        _stage_items(out, stage, following.get(stage), ctx, data)
    _schedule_items(out, ctx, data)
    _publish_next_round_item(out, stages, data)
    if stages:
        _final_ranking_item(out, stages[-1], data)
    for match in data.note_reviews:
        out.note_review(
            match.stage_id,
            "match_note",
            row=match.pk,
            title=f"Review the note on match {match.code}",
            hint=f"{match.home_label} vs {match.away_label}. Decide what the next referees should see.",
            url=out.url("soccer:match_note_review", number=match.number),
            due=match.next_start,
        )
    _decision_items(out, ctx, data)
    return out


def _setup_items(out: LeagueItems, league, ctx, data, stages) -> None:
    out.setup(
        1,
        "referees",
        key="tournament:referees",
        league=None,
        title="Referees with availability",
        hint=(
            "Referees per match is 0, so none are needed."
            if data.referees_per_match == 0
            else "Add referees and when they can referee, or set Referees per match to 0."
        ),
        url=out.url("tournament:referee_list"),
        cap=Cap.REFEREES_MANAGE,
        done=data.referees_per_match == 0 or data.referees_ready,
    )
    out.teams()
    out.setup(
        3,
        "inspection",
        title="Inspection points",
        hint="Only if robots are inspected.",
        url=out.url("inspection:setup") + f"?sport={league.league_type}#insp-{league.abbrev}",
        required=False,
        done=league.pk in data.inspection_leagues,
    )
    surplus = data.surplus_robots.get(league.pk)
    if surplus:
        robot_ids, rpt = surplus
        n = len(robot_ids)
        out.setup(
            3,
            "surplus_robots",
            key=f"league:{league.pk}:surplus_robots:{_surplus_key(robot_ids)}",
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
            required=False,
        )
    # Done once the last stage has the tick "This is the last round".
    out.setup(
        4,
        "plan",
        title="Plan the stages",
        hint=(
            'Add the remaining stages, then tick "This is the last round" on the last one.'
            if stages
            else "Swiss rounds, groups, knockout: add every stage the league plays."
        ),
        url=out.url("tournament:stage_series") + f"#series-{league.abbrev}",
        done=series.plan_complete(stages, wizard.series_meta(ctx.tournament), data.entered_groups),
    )


def _calendar_url(out: LeagueItems, match) -> str:
    """The calendar with the match selected."""
    return out.url("tournament:calendar") + f"?select=match:{match.pk}"


def _schedule_items(out: LeagueItems, ctx, data) -> None:
    """What the stored schedule still has wrong. Each needed a confirmed warning to get there, so
    it stays on the list until the match is moved."""
    # A team in two places at once or dangerously close to its other schedule items. Dismissing
    # the notice covers these matches only.
    for notice in data.clash_notices:
        out.stage(
            notice.stage.pk,
            8,
            notice.kind,
            key=notice.key,
            covers=notice.pair_keys,
            title=notice.todo_title,
            url=notice.url,
            due=notice.due,
            notice=notice,
        )
    outside_dates = {match.pk for match in data.outside_dates}
    for match, notice in data.closed_hours:
        if match.pk not in outside_dates:  # those have their own item
            out.stage(
                match.stage_id,
                8,
                "outside_hours",
                row=match.pk,
                title=f"{match.code} is outside its field's hours",
                hint=f"{notice} Move it into the field's hours.",
                url=_calendar_url(out, match),
                due=match.scheduled_start,
            )
    for match, after, before in data.rest_predictions:
        template = match.stage.league.tournament.schedule_template
        if template.autoplace_enabled:
            url = out.league_url("soccer:stage_rest_clashes", pk=match.stage_id)
            how = "Pick one of the suggested slots, or move the matches around it."
        else:
            url = _calendar_url(out, match)
            how = "Give it a time by hand, or move the matches around it."
        out.stage(
            match.stage_id,
            8,
            "rest_prediction",
            row=match.pk,
            title=f"{match.code} {registry.get(registry.TEAM_REST).only_fits}",
            hint=(
                f"Not scheduled yet. Between {after.astimezone(ctx.tz):%a %H:%M} "
                f"and {before.astimezone(ctx.tz):%a %H:%M %Z} there is room for the "
                f"match, but not for {template.rest_threshold_minutes} minutes of rest before "
                f"and after it. {how}"
            ),
            url=url,
            required=False,
        )


def _publish_next_round_item(out: LeagueItems, stages, data) -> None:
    """The next upcoming round is always offered for publishing, also when its information is not
    complete (a match without a time reads "to be scheduled" to teams)."""
    key = f"league:{out.league.pk}:publish_next_round"
    nxt = data.next_rounds.get(out.league.pk)
    if nxt is not None:
        out.stage(
            nxt.stage.pk,
            3,
            "publish_next_round",
            key=key,
            title=f"Publish the next round ({nxt.title})",
            hint=(
                f"{nxt.internal} of {nxt.total} match{'es' if nxt.total != 1 else ''} in "
                f"{nxt.stage.name} {'is' if nxt.internal == 1 else 'are'} internal. You can "
                "publish before everything is known: a match without a time reads "
                "\u201cto be scheduled\u201d."
            ),
            url=out.league_url("soccer:stage_publish", pk=nxt.stage.pk),
            required=False,
            due=nxt.first_start,
        )
    elif any(data.summaries.get(stage.pk) for stage in stages):
        out.stage(
            None,
            0,
            "publish_next_round",
            key=key,
            title="No upcoming round is waiting to be published",
            hint="Every upcoming round is published. A new round shows up here once it exists.",
            url=out.league_url("soccer:stage_publish", pk=stages[-1].pk),
            required=False,
            done=True,
        )


def _final_ranking_item(out: LeagueItems, last: Stage, data) -> None:
    """The final ranking stays internal until a host publishes it."""
    summary = data.summaries.get(last.pk)
    complete = summary is not None and summary.is_complete
    published = data.final_ranking_state.get(out.league.pk, False)
    if published:
        hint = "Published: everyone sees it as the final ranking."
    elif complete:
        hint = (
            "Review it on the standings page, fix results if needed, then publish. "
            "Until then others see only the live points tables; knockout rankings stay hidden."
        )
    else:
        hint = "Ready once the last stage is complete."
    out.stage(
        last.pk,
        8,
        "publish_final_ranking",
        key=f"league:{out.league.pk}:publish_final_ranking",
        title="Publish the final ranking",
        hint=hint,
        url=out.league_url("soccer:stage_standings", pk=last.pk),
        done=published,
        ready=complete,
        waits_for=f"{last.name} is over",
    )


def _decision_items(out: LeagueItems, ctx, data) -> None:
    """Rows of a match, a referee or a team that somebody has to decide on."""
    # Open while the assignment stands: until the referee is swapped, the conflict is removed or
    # a host confirms it by assigning.
    for conflict in data.referee_conflicts:
        match = conflict.match
        out.stage(
            match.stage_id,
            9,
            "referee_conflict",
            row=f"{match.pk}:{conflict.row.referee_id}",
            title=f"{conflict.referee} has a conflict in {match.code}",
            hint=f"{conflict.label.capitalize()}. Swap the referee for someone without one.",
            url=out.url("soccer:match_edit", number=match.number),
            cap=Cap.REFEREES_MANAGE,
            due=match.scheduled_start,
        )
    # Open until none of the team's matches is scheduled: forfeited, cancelled or replaced. Due
    # now (or at the first open match, if that is earlier), so it sits with the overdue items.
    now = timezone.now()
    for entry, matches in data.withdrawn_open:
        count = len(matches)
        out.stage(
            entry.stage_id,
            9,
            "withdrawn_matches",
            key=f"league:{out.league.pk}:withdrawn:{entry.pk}",
            title=(
                f"{entry.team.name} withdrew: {count} open match{'es' if count != 1 else ''} "
                "need a decision"
            ),
            hint="Forfeit each match if the team might come back; reschedule the rounds if not.",
            url=out.league_url("tournament:entry_list", pk=entry.stage_id),
            due=min([now, *(m.scheduled_start for m in matches if m.scheduled_start)]),
        )
    for match in data.played_untimed:
        out.stage(
            match.stage_id,
            9,
            "played_untimed",
            row=match.pk,
            title=f"{match.code} was played but has no time",
            hint=(
                "It waits under Played matches without a time or field on the calendar. Drag it "
                "onto the calendar, or dismiss this if the time does not matter."
            ),
            url=_calendar_url(out, match),
            required=False,
        )
    for match in data.outside_dates:
        day = match.scheduled_start.astimezone(ctx.tz)
        out.stage(
            match.stage_id,
            8,
            "outside_dates",
            row=match.pk,
            title=f"{match.code} is outside the tournament dates",
            hint=(
                f"It is placed on {day:%a} {day.day} {day:%b}, which is not a tournament day. "
                "Move it onto a tournament day on the calendar."
            ),
            url=_calendar_url(out, match),
            due=match.scheduled_start,
        )


def _stage_items(out: LeagueItems, stage, following, ctx, data) -> None:
    summary = data.summaries.get(stage.pk)
    config = getattr(stage, "soccer_config", None)
    seeded = config is not None and config.seed_source_stage_id is not None

    def add(number, step, route, *, pk=stage.pk, **item):
        out.stage(stage.pk, number, step, url=out.league_url(route, pk=pk), **item)

    if not seeded or summary:
        # A seeded stage is filled and generated by Advance on the stage before it.
        early_due = (summary.first_start if summary else None) or ctx.event_start
        entries = data.entry_counts.get(stage.pk, 0)
        needs_fixtures = {
            "ready": summary is not None,
            "waits_for": f"fixtures are generated for {stage.name}",
        }
        if not seeded:
            add(
                1,
                "add_teams",
                "tournament:entry_list",
                title=f"Add teams to {stage.name}",
                hint=f"{entries} team{'s' if entries != 1 else ''} entered.",
                cap=Cap.LEAGUE_CONFIGURE,
                due=early_due,
                done=bool(entries or summary),
            )
        add(
            2,
            "generate_fixtures",
            "tournament:stage_generate_fixtures_confirm",
            title=f"Generate fixtures for {stage.name}",
            hint="" if (entries or summary) else "Add teams first.",
            due=early_due,
            done=summary is not None,
            ready=bool(entries or summary),
            waits_for=f"teams are added to {stage.name}",
        )
        unscheduled = summary.unscheduled_count if summary else 0
        add(
            3,
            "autoplace",
            "tournament:stage_autoplace_confirm",
            title=f"Schedule {stage.name} on the calendar",
            hint=_left(summary, unscheduled, "without a time."),
            due=early_due,
            done=summary is not None and not unscheduled,
            **needs_fixtures,
        )
        unpublished = summary.unpublished_count if summary else 0
        add(
            3,
            "publish",
            "soccer:stage_publish",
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
            required=False,
            due=early_due,
            done=not unpublished,
            ready=summary is not None,
        )
        changed = summary.changed_count if summary else 0
        if changed:
            # On the calendar filtered to the stage, where Publish lives.
            out.stage(
                stage.pk,
                3,
                "publish_changes",
                title=(
                    f"Publish {changed} change{'s' if changed != 1 else ''} in "
                    f"{out.league.abbrev} · {stage.name}"
                ),
                hint=(
                    f"Teams and the public still see the published values in {stage.name}; "
                    "nobody is notified until you publish the changes."
                ),
                url=out.url("tournament:calendar") + "?" + urlencode({"stage": stage.pk}),
                required=False,
                due=early_due,
            )
        outstanding = summary.outstanding_count if summary else 0
        out.stage(
            stage.pk,
            4,
            "enter_results",
            title=f"Enter results for {stage.name}",
            hint=_left(summary, outstanding, "still to score."),
            url=(
                out.url("soccer:results_entry")
                + "?"
                + urlencode({"league": out.league.abbrev, "unscored": "1"})
            ),
            cap=Cap.RESULTS_ENTER,
            due=summary.oldest_unscored_start if summary else None,
            done=summary is not None and not outstanding,
            during_event=True,
            **needs_fixtures,
        )
        if stage.stage_type == STAGE_TYPE_SWISS and summary and not summary.round_plan_unknown:
            if config is not None and config.auto_pair_next_round and summary.current_round > 1:
                # Rounds from 2 on are paired by the host's setting; placing and publishing
                # their matches stays manual.
                add(
                    5,
                    "swiss_round_ready",
                    "tournament:stage_autoplace_confirm",
                    title=f"Round {summary.current_round} is paired: schedule and publish its matches",
                    hint=_left(summary, unscheduled, "without a time."),
                    done=not unscheduled,
                )
            reported = not outstanding
            add(
                5,
                "swiss_round",
                "tournament:stage_next_round_confirm",
                **(
                    {
                        "title": f"Generate round {summary.current_round + 1} of {summary.round_count}",
                        "hint": "" if reported else "Once round results are in.",
                        "due": ctx.now if reported else None,
                        "ready": reported,
                        "waits_for": f"the results of round {summary.current_round} of {stage.name} are in",
                    }
                    if summary.rounds_left
                    else {"title": f"Generate all {summary.round_count} rounds", "done": True}
                ),
            )

    if following is not None and _seeded_from(following, stage):
        done = following.pk in data.summaries
        # The Advance page's own readiness check, asked only when there is something to ask: the
        # source is complete and the target has no fixtures yet. Until Advance could run there is
        # no step.
        state = None
        if not done and summary is not None and summary.is_complete:
            state = advance_state(following)
        if done or (state is not None and state.is_eligible):
            add(
                6,
                "advance",
                "soccer:advance_preview",
                pk=following.pk,
                title=f"Advance to {following.name}",
                hint=(
                    ""
                    if done or not state.under_supply
                    else "Fewer qualifiers than places: pick replacements on the Advance page."
                ),
                due=None if done else ctx.now,
                done=done,
            )

    if (
        config is not None
        and config.knockout_format == KNOCKOUT_SINGLE_ROUND
        and summary is not None
        and summary.is_complete
    ):
        for place, names in _shared_places(stage):
            add(
                8,
                f"shared_place_{place}",
                "soccer:stage_standings",
                title=f"{_join_names(names)} share place {place}: set the places by hand",
                hint=f"{stage.name} could not tell them apart: they were level in the stage before.",
            )


def _left(summary, count: int, what: str) -> str:
    """The hint "3 match(es) without a time.", or what to do before there are matches."""
    if summary is None:
        return "Generate fixtures first."
    return f"{count} match(es) {what}" if count else ""


def _join_names(names) -> str:
    return " and ".join([", ".join(names[:-1]), names[-1]] if len(names) > 2 else names)


def _shared_places(stage) -> list[tuple[int, list[str]]]:
    """``[(place, [team names])]`` for each place several teams of a finished ranking hold, until
    an organizer has set the places by hand."""
    ranking = place_overrides.apply_to_ranking(
        final_ranking(stage), place_overrides.shown_for(stage, {Cap.SCHEDULE_EDIT})
    )
    by_place: dict[int, list] = {}
    for row in ranking.rows:
        if row.place is not None:
            by_place.setdefault(row.place, []).append(row)
    # ``shared`` is the computed tie: a place set by hand no longer has it.
    return [
        (place, [row.team.name for row in rows])
        for place, rows in sorted(by_place.items())
        if any(row.shared for row in rows)
    ]


def _seeded_from(target: Stage, source: Stage) -> bool:
    config = getattr(target, "soccer_config", None)
    return config is not None and config.seed_source_stage_id == source.pk
