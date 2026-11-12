"""Soccer's to-do items (#386): the setup checklist, then each stage from teams to winners."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from itertools import pairwise
from urllib.parse import urlencode

from django.db.models import Count, Exists, OuterRef
from django.urls import reverse
from django.utils import timezone

from core.models import League, Stage, StageEntry
from core.roles import Cap
from core.stage_summary import FixtureSummary, fixture_summaries
from core.todo import (
    PHASE_SETUP,
    PHASE_STAGE_STEP,
    PHASE_STAGES,
    TodoContext,
    TodoItem,
    TodoSport,
)
from soccer.conflict_alerts import open_conflicts
from soccer.models import (
    KNOCKOUT_SINGLE_ROUND,
    STAGE_TYPE_SWISS,
    LeagueInspectionProfile,
    Referee,
    RefereeAvailability,
    ScheduleTemplate,
)
from soccer.schedule_problems import team_overlaps
from soccer.services.advance import advance_state
from soccer.todo_publish import publish_changes_item
from soccer.withdrawals import open_matches_of


@dataclass
class SoccerData:
    summaries: dict[int, FixtureSummary]
    entry_counts: dict[int, int]
    referees_ready: bool
    referees_per_match: int
    inspection_leagues: frozenset[int]
    #: ``{league_id: HandInLinks}`` for leagues with a soccer material that is on
    hand_in_links: dict[int, HandInLinks]
    #: ``{league_id: [(item pk, item name)]}``: scored items that have no rubric yet (MAT-8 a)
    no_rubric: dict[int, list] = field(default_factory=dict)
    #: ``{league_id: number of items that are on and have no deadline}`` (MAT-C)
    no_deadline: dict[int, int] = field(default_factory=dict)
    #: ``(team id, earlier match, later match)``: a team in two places at once (red, M-C4b).
    double_booked: list = field(default_factory=list)
    #: ``{league_id: NextRound}``: the next upcoming round with matches still internal (D-W-34).
    next_rounds: dict = field(default_factory=dict)
    #: ``{league_id: published}`` of the final ranking (D-V4-14).
    final_ranking_state: dict = field(default_factory=dict)
    #: ``{league_id: disclosed}`` of the award ranking (D-V4-14).
    awards_published: dict = field(default_factory=dict)
    #: Referee conflicts of interest standing after a change (D-V1-14).
    referee_conflicts: list = field(default_factory=list)
    #: ``(stage entry, [open matches])`` of each withdrawn team that still has open matches.
    withdrawn_open: list = field(default_factory=list)


@dataclass
class HandInLinks:
    materials: int
    unsent: int
    required: bool
    earliest_deadline: datetime | None


def _withdrawn_with_open_matches(stages) -> list:
    out = []
    entries = StageEntry.objects.filter(stage__in=stages, status=StageEntry.Status.WITHDRAWN)
    for entry in entries.select_related("team", "stage"):
        matches = open_matches_of(entry.team_id, entry.stage)
        if matches:
            out.append((entry, matches))
    return out


def _item_rows(leagues) -> dict[int, list[tuple[str, datetime | None]]]:
    """``{league_id: [(requirement, deadline)]}`` of the items that are on in each soccer league:
    its own and, since an item with no league reaches every league of its sport (P-M3), the
    league-less ones for everyone and for all soccer teams. One query however many leagues there
    are (``leagues`` are the loaded rows); the hand-in links and the items without a deadline
    both read it."""
    from django.db.models import Q

    from rescue.documents import DocumentConfig

    leagues = list(leagues)
    if not leagues:
        return {}
    own: dict[int, list] = {}
    wide: dict[int, list] = {}
    for league_id, tournament_id, sport, requirement, deadline in (
        DocumentConfig.objects.filter(
            Q(league_id__in={lg.pk for lg in leagues})
            | Q(league__isnull=True, tournament_id__in={lg.tournament_id for lg in leagues}),
            enabled=True,
        )
        .exclude(kind=DocumentConfig.Kind.DOCUMENT)
        .exclude(requirement=DocumentConfig.Requirement.OFF)
        .values_list("league_id", "tournament_id", "sport", "requirement", "default_deadline")
    ):
        if league_id is not None:
            own.setdefault(league_id, []).append((requirement, deadline))
        else:
            wide.setdefault(tournament_id, []).append((sport, requirement, deadline))
    return {
        lg.pk: own.get(lg.pk, [])
        + [
            (requirement, deadline)
            for sport, requirement, deadline in wide.get(lg.tournament_id, [])
            if sport in ("", lg.league_type)
        ]
        for lg in leagues
    }


def _hand_in_links(league_ids, rows) -> dict[int, HandInLinks]:
    """Leagues with an item that is on, and how many of their teams have no hand-in link mail
    yet ("sent" is derived from the mails sent, ``OutboundEmail``, not from a stamp)."""
    from core.mail_models import OutboundEmail
    from core.models import Team
    from rescue.documents import DocumentConfig

    out: dict[int, HandInLinks] = {}
    pairs = [(league_id, req, dl) for league_id, items in rows.items() for req, dl in items]
    for league_id, requirement, deadline in pairs:
        info = out.setdefault(league_id, HandInLinks(0, 0, False, None))
        info.materials += 1
        info.required |= requirement == DocumentConfig.Requirement.REQUIRED
        if deadline and (info.earliest_deadline is None or deadline < info.earliest_deadline):
            info.earliest_deadline = deadline
    if out:
        teams = dict(
            Team.objects.filter(league_id__in=out)
            .values_list("league_id")
            .annotate(n=Count("pk"))
            .order_by()
        )
        sent = dict(
            OutboundEmail.objects.filter(
                kind=OutboundEmail.Kind.HANDIN_LINK,
                team__league_id__in=out,
                status__in=OutboundEmail.DELIVERED_STATUSES,
            )
            .values_list("team__league_id")
            .annotate(n=Count("team", distinct=True))
            .order_by()
        )
        for league_id, info in out.items():
            info.unsent = max(teams.get(league_id, 0) - sent.get(league_id, 0), 0)
    return out


def _items_without_rubric(league_ids) -> dict[int, list]:
    from rescue.documents import DocumentConfig

    out: dict[int, list] = {}
    configs = (
        DocumentConfig.objects.filter(
            league_id__in=league_ids, enabled=True, counts_toward_ranking=True
        )
        .exclude(kind=DocumentConfig.Kind.DOCUMENT)
        .exclude(requirement=DocumentConfig.Requirement.OFF)
        .filter(review_blocks__isnull=True)
        .order_by("order", "id")
    )
    for config in configs:
        if not config.is_unscored:
            out.setdefault(config.league_id, []).append((config.pk, config.name))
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
    from soccer.models import Match
    from soccer.stage_sections import sections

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


def _items_without_deadline(rows) -> dict[int, int]:
    """``{league_id: number of items that are on and have no deadline}`` (MAT-C), the league-less
    items counted in each league they reach."""
    out = {}
    for league_id, items in rows.items():
        missing = sum(1 for _req, deadline in items if deadline is None)
        if missing:
            out[league_id] = missing
    return out


def load(ctx: TodoContext) -> SoccerData:
    leagues = [league for league in ctx.leagues if league.league_type == League.Type.SOCCER]
    league_ids = {league.pk for league in leagues}
    item_rows = _item_rows(leagues)  # the items that are on, per league, wide ones included
    stages = [
        stage
        for league in leagues
        for stage in ctx.stages_by_league.get(league.pk, [])
        if stage.league_app == "soccer"
    ]
    entry_counts = dict(
        StageEntry.objects.filter(stage__in=stages)
        .values_list("stage_id")
        .annotate(n=Count("pk"))
        .order_by()
    )
    setup = ctx.setup
    referee_flags = (
        []
        if not setup
        else list(
            Referee.objects.filter(tournament=ctx.tournament, active=True)
            .annotate(
                has_availability=Exists(RefereeAvailability.objects.filter(referee=OuterRef("pk")))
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
    from soccer.overall_results import awards_published, final_ranking_published
    from soccer.place_overrides import leagues_with_unpublished_change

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
    return SoccerData(
        next_rounds=next_rounds_to_publish(soccer_stages),
        # Published, and no place changed by hand since (a change reopens the item).
        final_ranking_state={
            league.pk: final_ranking_published(league) and league.pk not in changed_places
            for league in leagues
        },
        awards_published={league.pk: awards_published(ctx.tournament) for league in leagues},
        double_booked=team_overlaps(ctx.tournament),
        referee_conflicts=open_conflicts(tournament_id=ctx.tournament.pk),
        withdrawn_open=_withdrawn_with_open_matches(stages),
        # Only people with a role read the unpublished-changes count (V8-20).
        summaries=fixture_summaries(stages, with_changes=ctx.staff is None or ctx.staff.has_role),
        entry_counts=entry_counts,
        referees_ready=any(referee_flags),
        referees_per_match=1 if per_match is None else per_match,
        hand_in_links=_hand_in_links(league_ids, item_rows),
        no_rubric=_items_without_rubric(league_ids),
        no_deadline=_items_without_deadline(item_rows),
        inspection_leagues=frozenset(
            LeagueInspectionProfile.objects.filter(league__in=leagues).values_list(
                "league_id", flat=True
            )
            if setup
            else ()
        ),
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
        url=reverse("tournament:setup_inspection", kwargs={"slug": slug})
        + f"#insp-{league.abbrev}",
        cap=Cap.LEAGUE_CONFIGURE,
        required=False,
        due=ctx.event_start,
        done=league.pk in data.inspection_leagues,
        step="inspection",
    )
    add(
        key=f"league:{league.pk}:plan",
        stage=None,
        phase=PHASE_SETUP + 4,
        title="Plan the stages",
        hint="Swiss rounds, groups, knockout: add every stage the league plays.",
        url=reverse("tournament:stage_create", kwargs=league_kw),
        cap=Cap.LEAGUE_CONFIGURE,
        required=True,
        due=ctx.event_start,
        done=bool(stages),
        step="plan",
    )

    links = data.hand_in_links.get(league.pk)
    if links is not None:
        add(
            key=f"league:{league.pk}:handin_links",
            stage=None,
            phase=PHASE_SETUP + 5,
            title="Send the document links to teams",
            hint=(
                "Each team has a private link to hand in its documents; send it with the "
                "document link message."
                if links.unsent
                else "The document links were sent."
            ),
            url=reverse("materials:hub", kwargs={"slug": slug}),
            cap=Cap.DOCS_CONFIGURE,
            required=links.required,
            due=links.earliest_deadline or ctx.event_start,
            done=links.unsent == 0,
            step="handin_links",
        )

    missing_deadlines = data.no_deadline.get(league.pk, 0)
    if missing_deadlines:
        add(
            key=f"league:{league.pk}:no_deadline",
            stage=None,
            phase=PHASE_SETUP + 5,
            title=(
                f"{missing_deadlines} item{'s' if missing_deadlines != 1 else ''} in "
                f"{league.abbrev} {'have' if missing_deadlines != 1 else 'has'} no deadline"
            ),
            hint="Tick them on the documents page and set one deadline from the bar on top.",
            url=reverse("materials:hub", kwargs={"slug": slug}),
            cap=Cap.DOCS_CONFIGURE,
            required=False,
            due=ctx.event_start,
            done=False,
            step="item_deadline",
        )

    for item_pk, item_name in data.no_rubric.get(league.pk, []):
        add(
            key=f"league:{league.pk}:rubric:{item_pk}",
            stage=None,
            phase=PHASE_SETUP + 5,
            title=f"{item_name} ({league.abbrev}) has no rubric yet",
            hint="Reviewers need a rubric to score it. Set one on the item's rubric page.",
            url=reverse(
                "materials:review_config",
                kwargs={**league_kw, "item": item_pk},
            ),
            cap=Cap.DOCS_CONFIGURE,
            required=True,
            due=ctx.event_start,
            done=False,
            step="item_rubric",
        )

    return out


def _with_stages(out, league, ctx, data, stages) -> list[TodoItem]:
    # --- Each stage ---------------------------------------------------------------------
    follower = dict(pairwise(stages))
    for index, stage in enumerate(stages):
        out.extend(_stage_items(league, stage, index, follower.get(stage), stages, ctx, data))
    out.extend(_double_booked_items(league, stages, ctx, data))
    out.extend(_publish_next_round_items(league, stages, ctx, data))
    out.extend(_overall_results_items(league, stages, ctx, data))
    out.extend(_referee_conflict_items(league, stages, ctx, data))
    out.extend(_withdrawn_items(league, stages, ctx, data))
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
    """D-V4-14: the final ranking and the awards stay internal until a host publishes them."""
    if not stages:
        return []
    last = stages[-1]
    summary = data.summaries.get(last.pk)
    complete = summary is not None and summary.is_complete
    index = len(stages) - 1
    kw = {"slug": ctx.tournament.slug, "abbrev": league.abbrev}
    published = data.final_ranking_state.get(league.pk, False)
    awards = data.awards_published.get(league.pk, False)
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
        ctx.item(
            key=f"league:{league.pk}:publish_awards",
            league=league,
            stage=last,
            phase=PHASE_STAGES + index * PHASE_STAGE_STEP + 9,
            step="publish_awards",
            title="Publish the awards",
            hint=(
                "Published: the award ranking is visible to everyone."
                if awards
                else "Review the award ranking and the entered scores, then publish. "
                "Internal until you do."
            ),
            url=reverse("soccer:award_ranking", kwargs=kw),
            cap=Cap.DOCS_CONFIGURE,
            required=True,
            due=None,
            done=awards,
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


def _double_booked_items(league, stages, ctx, data) -> list[TodoItem]:
    """ "Team X has two matches at the same time": open until the matches no longer overlap.

    Placing a team twice at once is allowed with the red confirmation (M-C4b); this keeps it
    on the list until someone moves one of the matches. The item disappears when resolved.
    """
    stage_index = {stage.pk: index for index, stage in enumerate(stages)}
    out = []
    for team_id, first, second in data.double_booked:
        if first.stage.league_id != league.pk or first.stage_id not in stage_index:
            continue
        team = first.home_team if first.home_team_id == team_id else first.away_team
        stage = next(s for s in stages if s.pk == first.stage_id)
        out.append(
            ctx.item(
                key=f"league:{league.pk}:team_overlap:{team_id}:{first.pk}:{second.pk}",
                league=league,
                stage=stage,
                phase=PHASE_STAGES + stage_index[stage.pk] * PHASE_STAGE_STEP + 8,
                step="team_overlap",
                title=f"{team.name} has two matches at the same time",
                hint=f"{first.code} and {second.code} overlap. Move one of them.",
                url=reverse(
                    "soccer:match_schedule",
                    kwargs={"slug": ctx.tournament.slug, "number": first.number},
                ),
                cap=Cap.SCHEDULE_EDIT,
                required=True,
                due=first.scheduled_start,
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
        # Published matches that were changed since (P-P2): soccer/todo_publish.py.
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
    from soccer.ranking import stage_ranking

    by_place: dict[int, list[str]] = {}
    for row in stage_ranking(stage):
        if row.shared and row.place is not None:
            by_place.setdefault(row.place, []).append(row.team.name)
    return [(place, names) for place, names in sorted(by_place.items()) if len(names) > 1]


def _seeded_from(target: Stage, source: Stage) -> bool:
    config = getattr(target, "soccer_config", None)
    return config is not None and config.seed_source_stage_id == source.pk


SPORT = TodoSport(load=load, items=items)
