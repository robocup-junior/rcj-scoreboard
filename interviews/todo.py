"""The to-do items of a league's interview: no rubric, no interviewers for the sport, teams
with fewer interviewers than the interview asks for. ``core.todo`` calls this beside the sport's
own provider, as it does for documents.
"""

from __future__ import annotations

from dataclasses import dataclass

from django.db.models import Count, Exists, OuterRef
from django.urls import reverse

from core.models import League, StaffGrant, Team
from core.roles import Cap
from core.todo import PHASE_SETUP, TodoContext, TodoItem
from interviews.models import Interview, InterviewBlock


@dataclass
class LeagueInterview:
    interview: Interview
    has_rubric: bool
    #: Holders of the sport's interviewer or committee role (who "Assign" spreads).
    interviewers: int
    #: Teams with fewer assignments than ``interviewers_per_team``.
    short: int


def load(ctx: TodoContext) -> dict[int, LeagueInterview]:
    """``{league_id: LeagueInterview}`` for the context's leagues that have an interview."""
    league_ids = [league.pk for league in ctx.leagues]
    interviews = list(
        Interview.objects.filter(league_id__in=league_ids).annotate(
            has_rubric=Exists(InterviewBlock.objects.filter(interview=OuterRef("pk")))
        )
    )
    if not interviews:
        return {}
    holders: dict[str, set[int]] = {}
    for role, user_id in StaffGrant.objects.filter(
        tournament=ctx.tournament,
        role__in=[
            f"{sport}.{kind}"
            for sport in League.Type.values
            for kind in ("interviewer", "committee")
        ],
    ).values_list("role", "user_id"):
        holders.setdefault(role.split(".")[0], set()).add(user_id)
    teams = list(
        Team.objects.filter(league_id__in=league_ids)
        .annotate(n=Count("interview_assignments"))
        .values_list("league_id", "n")
    )
    out = {}
    for interview in interviews:
        league = next(league for league in ctx.leagues if league.pk == interview.league_id)
        out[league.pk] = LeagueInterview(
            interview=interview,
            has_rubric=interview.has_rubric,
            interviewers=len(holders.get(league.league_type, ())),
            short=sum(
                1
                for league_id, n in teams
                if league_id == league.pk and n < interview.interviewers_per_team
            ),
        )
    return out


def items(league: League, ctx: TodoContext) -> list[TodoItem]:
    data = ctx.data.get("interviews", {}).get(league.pk)
    if data is None:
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
    if not data.has_rubric:
        out.append(
            ctx.item(
                key=f"league:{league.pk}:interview_rubric",
                league=league,
                title=f"The {league.abbrev} interview has no rubric",
                hint="Interviewers need a rubric to score the teams.",
                url=reverse(
                    "interviews:interview_edit", kwargs={"slug": slug, "pk": data.interview.pk}
                ),
                step="interview_rubric",
                **common,
            )
        )
    if not data.interviewers:
        # One item per sport, shared by its leagues.
        out.append(
            ctx.item(
                key=f"interviews:{league.league_type}:no_interviewers",
                league=None,
                title=f"No interviewers for {league.get_league_type_display().lower()}",
                hint="Give someone the Interviewer role under Volunteer Accounts.",
                url=reverse("interviews:hub", kwargs={"slug": slug}) + sport,
                step="interview_interviewers",
                **common,
            )
        )
    elif data.short:
        many = data.short != 1
        need = data.interview.interviewers_per_team
        out.append(
            ctx.item(
                key=f"league:{league.pk}:interview_short",
                league=league,
                title=(
                    f"{data.short} {league.abbrev} team{'s' if many else ''} "
                    f"{'have' if many else 'has'} fewer than {need} interviewer"
                    f"{'s' if need != 1 else ''}"
                ),
                hint="Assign interviewers on the Interviewers tab.",
                url=reverse("interviews:assignments", kwargs={"slug": slug}) + sport,
                step="interview_assign",
                **common,
            )
        )
    return out
