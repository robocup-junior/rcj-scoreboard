"""The to-dos about teams, publishing and backups that every tournament has, whatever its sports.

For each league, of every sport: it has no teams, a team has no contact, and (soccer) a team that
came late has no match. For the tournament: it starts soon and is still private or has no go-live
date, and calendar items start soon that nobody outside the organizers sees as they are now.

Whether each shows, and how long before, is the tournament's setting (``core.setup.todo_rules``).
The list leaves out what is off; it is asked here only where that saves the queries.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from urllib.parse import urlencode

from django.db.models import Exists, OuterRef, Q
from django.urls import reverse

from core.models import League, Stage, StageEntry, StageRound, Team, TeamContact, Tournament
from core.publish import state as publish_state
from core.publish.bar import publishable_events
from core.roles import Cap
from core.setup.todo_rules import FIXTURES, SCHEDULE, TEAMS, TodoKind

PHASE_TEAMS = 2
PHASE_CONTACTS = 3
#: After the steps that fill and generate the first stage, before its results.
PHASE_LATE_TEAMS = 104
_DAY = 24 * 60

KINDS = (
    TodoKind("teams", "Add the teams of a league", TEAMS, due="the first day"),
    TodoKind(
        "team_no_contact",
        "A team has no contact with an e-mail address",
        TEAMS,
        due="the first day",
    ),
    TodoKind(
        "team_no_match",
        "A soccer team has no match although matches are planned",
        FIXTURES,
        due="the league's next match",
        sports=("soccer",),
    ),
    TodoKind(
        "still_private",
        "The tournament is still private",
        SCHEDULE,
        before=7 * _DAY,
        lowest=60,
        due="the first day",
        whole=True,
    ),
    TodoKind(
        "items_unpublished",
        "Calendar items or their changes are not published",
        SCHEDULE,
        before=_DAY,
        lowest=15,
        highest=14 * _DAY,
        due="the item",
        whole=True,
        help="Matches and runs have to-dos of their own.",
    ),
    TodoKind(
        "no_go_live",
        "No go-live date, so there is only one backup a day",
        SCHEDULE,
        before=14 * _DAY,
        lowest=60,
        due="the first day",
        whole=True,
    ),
)


@dataclass
class LeagueData:
    """By league id."""

    no_contact: dict[int, list[Team]] = field(default_factory=dict)
    no_match: dict[int, LateTeams] = field(default_factory=dict)


@dataclass
class LateTeams:
    teams: list[Team]
    stage: Stage  # the league's first stage with matches: where a late team is added
    next_start: datetime | None


def load(ctx) -> LeagueData:
    """What the league items read, with the same few queries for any number of leagues."""
    if ctx.tournament.is_archived or ctx.now.astimezone(ctx.tz).date() > ctx.tournament.end_date:
        return LeagueData()
    return LeagueData(no_contact=_teams_without_contact(ctx), no_match=_teams_without_match(ctx))


def _playing(leagues):
    """The teams of ``leagues`` that take part: not withdrawn from every stage they were in."""
    entries = StageEntry.objects.filter(team=OuterRef("pk"))
    return (
        Team.objects.filter(league__in=leagues)
        .filter(~Exists(entries) | Exists(entries.exclude(status=StageEntry.Status.WITHDRAWN)))
        .order_by("name", "pk")
    )


def _by_league(teams) -> dict[int, list[Team]]:
    out = defaultdict(list)
    for team in teams:
        out[team.league_id].append(team)
    return dict(out)


def _teams_without_contact(ctx) -> dict[int, list[Team]]:
    leagues = [lg for lg in ctx.leagues if ctx.rules.on("team_no_contact", lg)]
    contacts = TeamContact.objects.filter(team=OuterRef("pk")).exclude(email="")
    return _by_league(_playing(leagues).filter(~Exists(contacts))) if leagues else {}


def _teams_without_match(ctx) -> dict[int, LateTeams]:
    """Soccer leagues that have matches with teams and matches still to play, and the teams in
    none of them. Left out: a team in a Swiss stage with rounds still to pair, which joins the next
    round by itself, and one in a stage whose matches are not made yet."""
    from soccer.models import STAGE_TYPE_SWISS, Match

    leagues = [
        lg
        for lg in ctx.leagues
        if lg.league_type == League.Type.SOCCER and ctx.rules.on("team_no_match", lg)
    ]
    if not leagues:
        return {}
    first_stage: dict[int, int] = {}
    to_play: dict[int, list] = defaultdict(list)
    seated: set[int] = set()
    with_matches: set[int] = set()
    for league_id, stage_id, status, start, home, away in (
        Match.objects.filter(stage__league__in=leagues)
        .exclude(status=Match.Status.CANCELLED)
        .order_by("stage__order", "pk")
        .values_list(
            "stage__league_id",
            "stage_id",
            "status",
            "scheduled_start",
            "home_team_id",
            "away_team_id",
        )
    ):
        seated |= {home, away}
        with_matches.add(stage_id)
        if home or away:
            first_stage.setdefault(league_id, stage_id)
        if status == Match.Status.SCHEDULED:
            to_play[league_id].append(start)
    open_leagues = [pk for pk in first_stage if pk in to_play]
    late = _by_league(_playing(open_leagues).exclude(pk__in=seated - {None}))
    if not late:
        return {}
    stages = {stage.pk: stage for lg in leagues for stage in ctx.stages_by_league.get(lg.pk, ())}
    paired = defaultdict(int)
    swiss = [s for s in stages.values() if s.stage_type == STAGE_TYPE_SWISS]
    for stage_id in StageRound.objects.filter(stage__in=swiss, paired_at__isnull=False).values_list(
        "stage_id", flat=True
    ):
        paired[stage_id] += 1
    # A Swiss stage takes them into its next round; in a stage without matches yet, making the
    # fixtures is a to-do of its own.
    waiting = [
        s
        for s in stages.values()
        if s.pk not in with_matches or (s in swiss and paired[s.pk] < _rounds(s))
    ]
    joining = set(
        StageEntry.objects.filter(stage__in=waiting, status=StageEntry.Status.ACTIVE).values_list(
            "team_id", flat=True
        )
    )
    out = {}
    for league_id, teams in late.items():
        teams = [team for team in teams if team.pk not in joining]
        if teams:
            starts = [start for start in to_play[league_id] if start and start >= ctx.now]
            out[league_id] = LateTeams(
                teams, stages[first_stage[league_id]], min(starts, default=None)
            )
    return out


def _rounds(stage) -> int:
    config = getattr(stage, "soccer_config", None)
    return (config and config.swiss_rounds) or 0


def _names(teams) -> str:
    """ "Ants, Bees, Cats and 4 more"."""
    names = [team.name for team in teams[:5]]
    rest = len(teams) - len(names)
    return ", ".join(names) + (f" and {rest} more" if rest else "")


def league_items(league: League, ctx) -> list:
    """The items of one league, the same for every sport."""
    data: LeagueData = ctx.data["teams"]
    kw = {"slug": ctx.tournament.slug, "abbrev": league.abbrev}
    team_list = reverse("tournament:team_list", kwargs=kw)
    out = []
    count = ctx.team_counts.get(league.pk, 0)
    out.append(
        ctx.item(
            key=f"league:{league.pk}:teams",
            league=league,
            stage=None,
            phase=PHASE_TEAMS,
            step="teams",
            title="Add the teams",
            hint=f"{count} team{'s' if count != 1 else ''} so far.",
            url=team_list,
            cap=Cap.LEAGUE_CONFIGURE,
            required=True,
            due=ctx.event_start,
            done=count > 0,
        )
    )
    if teams := data.no_contact.get(league.pk):
        n = len(teams)
        out.append(
            ctx.item(
                key=f"league:{league.pk}:team_no_contact",
                covers=tuple(f"team:{team.pk}:no_contact" for team in teams),
                league=league,
                stage=None,
                phase=PHASE_CONTACTS,
                step="team_no_contact",
                title=(
                    f"{n} teams have no contact with an e-mail address"
                    if n != 1
                    else f"{teams[0].name} has no contact with an e-mail address"
                ),
                hint=(
                    f"They get no reminders and no news about the schedule: {_names(teams)}."
                    if n != 1
                    else "It gets no reminders and no news about the schedule."
                ),
                url=(
                    team_list
                    if n != 1
                    else reverse("tournament:team_edit", kwargs={**kw, "pk": teams[0].pk})
                ),
                cap=Cap.LEAGUE_CONFIGURE,
                required=False,
                due=ctx.event_start,
                done=False,
            )
        )
    if late := data.no_match.get(league.pk):
        n = len(late.teams)
        out.append(
            ctx.item(
                key=f"league:{league.pk}:team_no_match",
                covers=tuple(f"team:{team.pk}:no_match" for team in late.teams),
                league=league,
                stage=late.stage,
                phase=PHASE_LATE_TEAMS,
                step="team_no_match",
                title=(
                    f"{n} teams have no match" if n != 1 else f"{late.teams[0].name} has no match"
                ),
                hint=(
                    (f"{_names(late.teams)}. " if n != 1 else "")
                    + f"The matches of {late.stage.name} are planned without "
                    + ("them" if n != 1 else "this team")
                    + ". Add the team to the stage and give it matches, or withdraw it."
                ),
                url=reverse("tournament:entry_list", kwargs={**kw, "pk": late.stage.pk}),
                cap=Cap.SCHEDULE_EDIT,
                required=True,
                during_event=True,
                due=late.next_start,
                done=False,
            )
        )
    return out


def tournament_items(ctx) -> list:
    """The items of the whole tournament."""
    tournament = ctx.tournament
    today = ctx.now.astimezone(ctx.tz).date()
    if tournament.is_archived or today > tournament.end_date:
        return []
    items = []

    # Nobody else can change what they ask for, so a committee does not see them.
    host = ctx.staff is None or Cap.TOURNAMENT_SETTINGS in ctx.staff.caps()

    def before_start(step) -> bool:
        return host and ctx.now >= ctx.event_start - ctx.rules.before(step)

    def add(step, **kwargs):
        items.append(
            ctx.item(
                key=f"tournament:{step}",
                league=None,
                stage=None,
                phase=0,
                step=step,
                cap=Cap.TOURNAMENT_SETTINGS,
                required=False,
                due=ctx.event_start,
                done=False,
                **kwargs,
            )
        )

    slug = {"slug": tournament.slug}
    if not tournament.is_public and before_start("still_private"):
        add(
            "still_private",
            title="The tournament is still private",
            hint=(
                "Visitors cannot see its schedule and results. Make it public, or dismiss this if "
                "it stays private."
            ),
            url=reverse("tournament:dashboard", kwargs=slug) + "#tournament-facts",
        )
    if (
        tournament.goes_live_on is None
        and before_start("no_go_live")
        and not _backed_up_by_another(tournament)
    ):
        add(
            "no_go_live",
            title="Set the go-live date",
            hint=(
                "Without it the site is backed up only once a day during the tournament. With it, "
                "a backup every few minutes is requested; the server has to have them switched on."
            ),
            url=reverse("tournament:edit", kwargs=slug) + "#id_goes_live_on",
        )
    if item := _unpublished_items(ctx):
        items.append(item)
    return items


def _backed_up_by_another(tournament) -> bool:
    """The go-live date of another tournament switches the frequent backups on for the whole site
    (``backup_nightly``): whether one covers every day of ``tournament``."""
    day = timedelta(days=1)
    return (
        Tournament.objects.filter(is_archived=False)
        .exclude(pk=tournament.pk)
        .filter(
            Q(goes_live_on__lte=tournament.start_date + day),
            Q(end_date__gte=tournament.end_date - day),
        )
        .exists()
    )


def _starts(event, now) -> datetime:
    """The next time ``event`` starts, for the organizers or as published."""
    times = [event.starts_at]
    if event.published_snapshot and event.published_snapshot.get("start"):
        times.append(datetime.fromisoformat(event.published_snapshot["start"]))
    return min((t for t in times if t >= now), default=event.starts_at)


def _unpublished_items(ctx):
    """One item for the calendar items the viewer may publish that start soon and are not
    published, or whose changes are not."""
    if ctx.user is None or ctx.staff is None or not ctx.rules.on("items_unpublished"):
        return None
    if Cap.SCHEDULE_EDIT not in ctx.staff.caps():
        return None
    leagues = [lg.pk for lg in ctx.leagues if Cap.SCHEDULE_EDIT in ctx.staff.caps(lg)]
    until = ctx.now + ctx.rules.before("items_unpublished")
    found = publishable_events(
        ctx.tournament,
        leagues,
        host=Cap.TOURNAMENT_SETTINGS in ctx.staff.caps(),
        between=(ctx.now, until),
    )
    if not found:
        return None
    found.sort(key=lambda pair: (_starts(pair[0].event, ctx.now), pair[0].event.pk))
    waiting = [row for row, _drawn in found]
    first, n = waiting[0].event, len(waiting)
    query = {"review": 1}
    # An item for named people is on no calendar: it counts, but the link cannot show it.
    if on_calendar := [row.event for row, drawn in found if drawn is None or drawn]:
        query["focus"] = f"event:{on_calendar[0].pk}"
    drafts = sum(row.state == publish_state.DRAFT for row in waiting)
    parts = []
    if drafts:
        parts.append(f"{drafts} not published")
    if n - drafts:
        parts.append(
            f"{n - drafts} changed since it was published"
            if n - drafts == 1
            else f"{n - drafts} changed since they were published"
        )
    calendar = reverse("tournament:calendar", kwargs={"slug": ctx.tournament.slug})
    return ctx.item(
        key="tournament:items_unpublished",
        league=None,
        stage=None,
        phase=0,
        step="items_unpublished",
        title=(
            f"Publish {n} calendar items that start soon"
            if n != 1
            else (f"Publish {first.name}" if drafts else f"Publish the changes of {first.name}")
        ),
        hint=(
            "Teams and visitors do not see "
            + ("them as they are now" if n != 1 else "it as it is now")
            + (f": {', '.join(parts)}. The first is {first.name}." if n != 1 else ".")
        ),
        url=f"{calendar}?{urlencode(query)}",
        cap=None,
        required=True,
        during_event=True,
        due=_starts(first, ctx.now),
        done=False,
        # With the last save: a dismissed item comes back when it is changed again.
        covers=tuple(
            f"items:u{ctx.user.pk}:{row.event.pk}:{row.event.updated_at.timestamp():.0f}"
            for row in waiting
        ),
        own_dismissal=True,
    )
