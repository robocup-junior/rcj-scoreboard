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
from django.utils.formats import date_format
from django.utils.text import capfirst
from django.utils.translation import gettext as _
from django.utils.translation import ngettext, pgettext

from core.calendar.hours import day_label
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
from soccer.referees.conflict_alerts import open_conflicts
from soccer.results.team_notes import pending_reviews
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
    soccer_stages = {
        league.pk: [s for s in ctx.stages_by_league.get(league.pk, []) if s.league_app == "soccer"]
        for league in leagues
    }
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
    from soccer.results.overall import final_ranking_published
    from soccer.results.place_overrides import leagues_with_unpublished_change

    changed_places = leagues_with_unpublished_change(
        {
            league: group[-1].pk
            for league, group in ((lg, soccer_stages[lg.pk]) for lg in leagues)
            if group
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
        entry_counts={stage_id: n for stage_id, n, _groups in counts},
        entered_groups={stage_id: groups for stage_id, _n, groups in counts if groups},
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
        kwargs.setdefault("league", league)
        kwargs.setdefault("stage", None)
        kwargs.setdefault("cap", Cap.LEAGUE_CONFIGURE)
        kwargs.setdefault("due", ctx.event_start)
        kwargs.setdefault("required", True)
        out.append(ctx.item(**kwargs))

    add(
        key="tournament:referees",
        league=None,
        phase=PHASE_SETUP + 1,
        title=_("Referees with availability"),
        hint=(
            _("Referees per match is 0, so none are needed.")
            if data.referees_per_match == 0
            else _("Add referees and when they can referee, or set Referees per match to 0.")
        ),
        url=reverse("tournament:referee_list", kwargs={"slug": slug}),
        cap=Cap.REFEREES_MANAGE,
        cap_sport="soccer",
        done=data.referees_per_match == 0 or data.referees_ready,
        step="referees",
    )
    team_count = ctx.team_counts.get(league.pk, 0)
    add(
        key=f"league:{league.pk}:teams",
        phase=PHASE_SETUP + 2,
        title=_("Add the teams"),
        hint=ngettext("%(count)s team so far.", "%(count)s teams so far.", team_count)
        % {"count": team_count},
        url=reverse("tournament:team_list", kwargs=league_kw),
        done=team_count > 0,
        step="teams",
    )
    add(
        key=f"league:{league.pk}:inspection",
        phase=PHASE_SETUP + 3,
        title=_("Inspection points"),
        hint=_("Only if robots are inspected."),
        url=reverse("inspection:setup", kwargs={"slug": slug})
        + f"?sport={league.league_type}#insp-{league.abbrev}",
        required=False,
        done=league.pk in data.inspection_leagues,
        step="inspection",
    )
    if surplus := data.surplus_robots.get(league.pk):
        robot_ids, rpt = surplus
        n = len(robot_ids)
        add(
            key=f"league:{league.pk}:surplus_robots:{_surplus_key(robot_ids)}",
            phase=PHASE_SETUP + 3,
            title=ngettext(
                "%(count)s robot is above the robots per team. Remove it…",
                "%(count)s robots are above the robots per team. Remove them…",
                n,
            )
            % {"count": n},
            hint=_(
                "Robots per team is %(limit)s; some teams still have robots %(first)s or more. "
                "Open the list to remove them, or dismiss this if they are meant to be there."
            )
            % {"limit": rpt, "first": rpt + 1},
            url=hooks_for(league.league_type).surplus_robots_url(league),
            required=False,
            done=False,
            step="surplus_robots",
        )
    # The plan is the setup Stages step's job (ST-001): done once the last stage has the tick
    # "This is the last round" (F04).
    add(
        key=f"league:{league.pk}:plan",
        phase=PHASE_SETUP + 4,
        title=_("Plan the stages"),
        hint=(
            _('Add the remaining stages, then tick "This is the last round" on the last one.')
            if stages
            else _("Swiss rounds, groups, knockout: add every stage the league plays.")
        ),
        url=reverse("tournament:stage_series", kwargs={"slug": slug}) + f"#series-{league.abbrev}",
        done=series.plan_complete(stages, wizard.series_meta(ctx.tournament), data.entered_groups),
        step="plan",
    )
    return out


def _with_stages(out, league, ctx, data, stages) -> list[TodoItem]:
    follower = dict(pairwise(stages))
    for index, stage in enumerate(stages):
        out.extend(_stage_items(league, stage, index, follower.get(stage), stages, ctx, data))

    stage_index = {stage.pk: index for index, stage in enumerate(stages)}
    slug = ctx.tournament.slug

    def match_url(match, name="soccer:match_schedule"):
        return reverse(name, kwargs={"slug": slug, "number": match.number})

    def emit(
        stage_id,
        offset,
        *,
        key,
        step,
        title,
        hint="",
        url,
        cap=Cap.SCHEDULE_EDIT,
        required=True,
        due=None,
        **extra,
    ):
        idx = stage_index.get(stage_id)
        if idx is None:
            return
        out.append(
            ctx.item(
                key=key,
                league=league,
                stage=stages[idx],
                phase=PHASE_STAGES + idx * PHASE_STAGE_STEP + offset,
                step=step,
                title=title,
                hint=hint,
                url=url,
                cap=cap,
                required=required,
                due=due,
                done=False,
                **extra,
            )
        )

    for notice in data.clash_notices:
        emit(
            notice.stage.pk,
            8,
            key=notice.key,
            covers=notice.pair_keys,
            step=notice.kind,
            title=notice.todo_title,
            url=notice.url,
            due=notice.due,
            notice=notice,
        )

    outside_dates = {m.pk for m in data.outside_dates}
    for match, notice in data.closed_hours:
        if match.pk not in outside_dates:
            emit(
                match.stage_id,
                8,
                key=f"league:{league.pk}:outside_hours:{match.pk}",
                step="outside_hours",
                title=_("%(match)s is outside its field's hours") % {"match": match.code},
                hint=f"{notice} {_("Move it into the field's hours.")}",
                url=match_url(match),
                due=match.scheduled_start,
            )

    if data.rest_predictions:
        template = ctx.tournament.schedule_template
        minutes = template.rest_threshold_minutes
        autoplace = template.autoplace_enabled
        for prediction in data.rest_predictions:
            match = prediction.match
            if match.stage_id not in stage_index:
                continue
            url = (
                reverse(
                    "soccer:stage_rest_clashes",
                    kwargs={"slug": slug, "abbrev": league.abbrev, "pk": match.stage_id},
                )
                if autoplace
                else match_url(match)
            )
            how = (
                _("Pick one of the suggested slots, or move the matches around it.")
                if autoplace
                else _("Give it a time by hand, or move the matches around it.")
            )
            emit(
                match.stage_id,
                8,
                key=f"league:{league.pk}:rest_prediction:{match.pk}",
                step="rest_prediction",
                title=_("%(match)s only fits if a team is dangerously close to its other match")
                % {"match": match.code},
                hint=_(
                    "Not scheduled yet. Between %(after)s and %(before)s there is room for the "
                    "match, but not for %(minutes)s minutes of rest before and after it."
                )
                % {
                    "after": date_format(prediction.after.astimezone(ctx.tz), "D H:i"),
                    "before": date_format(prediction.before.astimezone(ctx.tz), "D H:i T"),
                    "minutes": minutes,
                }
                + f" {how}",
                url=url,
                required=False,
            )

    out.extend(_publish_next_round_items(league, stages, ctx, data))
    out.extend(_overall_results_items(league, stages, ctx, data))

    for match in data.note_reviews:
        if match.stage.league_id == league.pk:
            out.append(
                ctx.item(
                    key=f"league:{league.pk}:match_note:{match.pk}",
                    league=league,
                    stage=match.stage,
                    phase=PHASE_STAGES,
                    step="match_note",
                    title=_("Review the note on match %(match)s") % {"match": match.code},
                    hint=_("%(home)s vs %(away)s. Decide what the next referees should see.")
                    % {"home": match.home_label, "away": match.away_label},
                    url=match_url(match, "soccer:match_note_review"),
                    cap=Cap.RESULTS_CORRECT,
                    required=True,
                    requires_confirmation=True,
                    during_event=True,
                    due=match.next_kickoff,
                    done=False,
                )
            )

    for conflict in data.referee_conflicts:
        match = conflict.match
        emit(
            match.stage_id,
            9,
            key=f"league:{league.pk}:referee_conflict:{match.pk}:{conflict.row.referee_id}",
            step="referee_conflict",
            title=_("%(referee)s has a conflict in %(match)s")
            % {"referee": conflict.referee, "match": match.code},
            hint=f"{capfirst(conflict.label)}. {_('Swap the referee for someone without one.')}",
            url=match_url(match, "soccer:match_edit"),
            cap=Cap.REFEREES_MANAGE,
            due=match.scheduled_start,
        )

    now = timezone.now()
    for entry, matches in data.withdrawn_open:
        count = len(matches)
        starts = [m.scheduled_start for m in matches if m.scheduled_start]
        emit(
            entry.stage_id,
            9,
            key=f"league:{league.pk}:withdrawn:{entry.pk}",
            step="withdrawn_matches",
            title=ngettext(
                "%(team)s withdrew: %(count)s open match need a decision",
                "%(team)s withdrew: %(count)s open matches need a decision",
                count,
            )
            % {"team": entry.team.name, "count": count},
            hint=_("Forfeit each match if the team might come back; reschedule the rounds if not."),
            url=reverse(
                "tournament:entry_list",
                kwargs={"slug": slug, "abbrev": league.abbrev, "pk": entry.stage_id},
            ),
            due=min([now, *starts]),
        )

    for match in data.played_untimed:
        emit(
            match.stage_id,
            9,
            key=f"league:{league.pk}:played_untimed:{match.pk}",
            step="played_untimed",
            title=_("%(match)s was played but has no time") % {"match": match.code},
            hint=_(
                "It waits under Played matches without a time or field on the calendar. Drag it "
                "onto the calendar, or dismiss this if the time does not matter."
            ),
            url=match_url(match),
            required=False,
        )

    for match in data.outside_dates:
        day = match.scheduled_start.astimezone(ctx.tz)
        emit(
            match.stage_id,
            8,
            key=f"league:{league.pk}:outside_dates:{match.pk}",
            step="outside_dates",
            title=_("%(match)s is outside the tournament dates") % {"match": match.code},
            hint=_(
                "It is placed on %(day)s, which is not a tournament day. "
                "Move it onto a tournament day on the calendar."
            )
            % {"day": day_label(day)},
            url=match_url(match),
            due=match.scheduled_start,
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
                title=_("No upcoming round is waiting to be published"),
                hint=_(
                    "Every upcoming round is published. A new round shows up here once it exists."
                ),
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
            title=_("Publish the next round (%(round)s)") % {"round": nxt.title},
            hint=(
                ngettext(
                    "%(internal)s of %(total)s match in %(stage)s is internal.",
                    "%(internal)s of %(total)s matches in %(stage)s is internal.",
                    nxt.total,
                )
                if nxt.internal == 1
                else _("%(internal)s of %(total)s matches in %(stage)s are internal.")
            )
            % {"internal": nxt.internal, "total": nxt.total, "stage": nxt.stage.name}
            + " "
            + _(
                "You can publish before everything is known: a match without a time reads "
                "“to be scheduled”."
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
    kw = {"slug": ctx.tournament.slug, "abbrev": league.abbrev}
    published = data.final_ranking_state.get(league.pk, False)
    return [
        ctx.item(
            key=f"league:{league.pk}:publish_final_ranking",
            league=league,
            stage=last,
            phase=PHASE_STAGES + (len(stages) - 1) * PHASE_STAGE_STEP + 8,
            step="publish_final_ranking",
            title=_("Publish the final ranking"),
            hint=(
                _("Published: everyone sees it as the final ranking.")
                if published
                else _(
                    "Review it on the standings page, fix results if needed, then publish. "
                    "Until then others see only the live points tables; "
                    "knockout rankings stay hidden."
                )
                if complete
                else _("Ready once the last stage is complete.")
            ),
            url=reverse("soccer:stage_standings", kwargs={**kw, "pk": last.pk}),
            cap=Cap.SCHEDULE_EDIT,
            required=True,
            due=None,
            done=published,
            ready=complete,
            waits_for=pgettext("held back until", "%(stage)s is over") % {"stage": last.name},
        ),
    ]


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
        kwargs.setdefault("cap", Cap.SCHEDULE_EDIT)
        kwargs.setdefault("required", True)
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
                title=_("Add teams to %(stage)s") % {"stage": stage.name},
                hint=ngettext("%(count)s team entered.", "%(count)s teams entered.", entries)
                % {"count": entries},
                url=reverse("tournament:entry_list", kwargs=kw),
                cap=Cap.LEAGUE_CONFIGURE,
                due=early_due,
                done=bool(entries or summary),
            )
        add(
            "generate_fixtures",
            2,
            title=_("Generate fixtures for %(stage)s") % {"stage": stage.name},
            hint="" if (entries or summary) else _("Add teams first."),
            url=reverse("tournament:stage_generate_fixtures_confirm", kwargs=kw),
            due=early_due,
            done=summary is not None,
            ready=bool(entries or summary),
            waits_for=pgettext("held back until", "teams are added to %(stage)s")
            % {"stage": stage.name},
        )
        add(
            "autoplace",
            3,
            title=_("Schedule %(stage)s on the calendar") % {"stage": stage.name},
            hint=(
                _without_time(summary.unscheduled_count)
                if summary and summary.unscheduled_count
                else ("" if summary else _("Generate fixtures first."))
            ),
            url=reverse("tournament:stage_autoplace_confirm", kwargs=kw),
            due=early_due,
            done=summary is not None and not summary.unscheduled_count,
            ready=summary is not None,
            waits_for=pgettext("held back until", "fixtures are generated for %(stage)s")
            % {"stage": stage.name},
        )
        unpublished = summary.unpublished_count if summary else 0
        add(
            "publish",
            3,
            title=(
                ngettext(
                    "The schedule of %(count)s match in %(stage)s is not published yet",
                    "The schedule of %(count)s matches in %(stage)s are not published yet",
                    unpublished,
                )
                % {"count": unpublished, "stage": stage.name}
                if unpublished
                else _("All matches in %(stage)s are published") % {"stage": stage.name}
            ),
            hint=_(
                "Teams and the public cannot see the times and fields of internal matches. "
                "Results and standings are public already. Optional: publish when ready."
            ),
            url=reverse("soccer:stage_publish", kwargs=kw),
            required=False,
            due=early_due,
            done=summary is None or not unpublished,
            ready=summary is not None,
        )
        if changed := (summary.changed_count if summary else 0):
            add(
                "publish_changes",
                3,
                title=ngettext(
                    "Publish %(count)s change in %(league)s · %(stage)s",
                    "Publish %(count)s changes in %(league)s · %(stage)s",
                    changed,
                )
                % {"count": changed, "league": league.abbrev, "stage": stage.name},
                hint=_(
                    "Teams and the public still see the published values in %(stage)s; "
                    "nobody is notified until you publish the changes."
                )
                % {"stage": stage.name},
                url=reverse("tournament:calendar", kwargs={"slug": ctx.tournament.slug})
                + "?"
                + urlencode({"stage": stage.pk}),
                required=False,
                due=early_due,
                done=False,
                ready=True,
            )
        outstanding = summary.outstanding_count if summary else 0
        add(
            "enter_results",
            4,
            title=_("Enter results for %(stage)s") % {"stage": stage.name},
            hint=(
                ngettext(
                    "%(count)s match(es) still to score.",
                    "%(count)s match(es) still to score.",
                    outstanding,
                )
                % {"count": outstanding}
                if outstanding
                else ("" if summary else _("Generate fixtures first."))
            ),
            # Open on this league's unscored matches, not the whole tournament (W-23).
            url=(
                reverse("soccer:results_entry", kwargs={"slug": ctx.tournament.slug})
                + "?"
                + urlencode({"league": league.abbrev, "unscored": "1"})
            ),
            cap=Cap.RESULTS_ENTER,
            due=summary.oldest_unscored_start if summary else None,
            done=summary is not None and not outstanding,
            ready=summary is not None,
            waits_for=pgettext("held back until", "fixtures are generated for %(stage)s")
            % {"stage": stage.name},
            during_event=True,
        )
        if stage.stage_type == STAGE_TYPE_SWISS and summary and not summary.round_plan_unknown:
            if config is not None and config.auto_pair_next_round and summary.current_round > 1:
                # Rounds from 2 on are paired by the host's setting; placing and publishing
                # their matches stays manual. Done once the paired round has times.
                add(
                    "swiss_round_ready",
                    5,
                    title=_("Round %(round)s is paired: schedule and publish its matches")
                    % {"round": summary.current_round},
                    hint=(
                        _without_time(summary.unscheduled_count)
                        if summary.unscheduled_count
                        else ""
                    ),
                    url=reverse("tournament:stage_autoplace_confirm", kwargs=kw),
                    due=None,
                    done=not summary.unscheduled_count,
                )
            reported = not summary.outstanding_count
            add(
                "swiss_round",
                5,
                title=(
                    _("Generate round %(round)s of %(total)s")
                    % {"round": summary.current_round + 1, "total": summary.round_count}
                    if summary.rounds_left
                    else _("Generate all %(total)s rounds") % {"total": summary.round_count}
                ),
                hint=""
                if (not summary.rounds_left or reported)
                else _("Once round results are in."),
                url=reverse("tournament:stage_next_round_confirm", kwargs=kw),
                due=ctx.now if (summary.rounds_left and reported) else None,
                done=not summary.rounds_left,
                ready=reported if summary.rounds_left else True,
                **(
                    {
                        "waits_for": pgettext(
                            "held back until", "the results of round %(round)s of %(stage)s are in"
                        )
                        % {"round": summary.current_round, "stage": stage.name}
                    }
                    if summary.rounds_left
                    else {}
                ),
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
                title=_("Advance to %(stage)s") % {"stage": following.name},
                hint=(
                    ""
                    if done or not state.under_supply
                    else _("Fewer qualifiers than places: pick replacements on the Advance page.")
                ),
                url=reverse("soccer:advance_preview", kwargs={**kw, "pk": following.pk}),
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
                title=_("%(teams)s share place %(place)s: set the places by hand")
                % {"teams": _join_names(names), "place": place},
                hint=_("%(stage)s could not tell them apart: they were level in the stage before.")
                % {"stage": stage.name},
                url=reverse("soccer:stage_standings", kwargs=kw),
                due=None,
                done=False,
            )

    return out


def _without_time(count) -> str:
    return ngettext(
        "%(count)s match(es) without a time.", "%(count)s match(es) without a time.", count
    ) % {"count": count}


def _join_names(names) -> str:
    return _("%(list)s and %(last)s") % {"list": ", ".join(names[:-1]), "last": names[-1]}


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
