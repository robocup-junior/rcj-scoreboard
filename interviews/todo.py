"""The to-do items of a league's interview: no rubric, no interviewers for the sport, teams
with fewer interviewers than the interview asks for. ``core.setup.todo`` calls this beside the sport's
own provider, as it does for documents.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

from django.db.models import Exists, OuterRef
from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from core.models import League, Team
from core.people.service import held_permissions
from core.roles import INTERVIEWER_ROLE_KEYS, Cap
from core.setup.todo import PHASE_SETUP, TodoContext, TodoItem
from interviews.models import Interview, InterviewAssignment, InterviewBlock


@dataclass
class LeagueInterview:
    interview: Interview
    has_rubric: bool
    #: Holders of the sport's interviewer role (who "Assign" spreads).
    interviewers: int
    #: Teams with fewer assignments than ``interviewers_per_team``.
    short: int


def load(ctx: TodoContext) -> dict[int, list[LeagueInterview]]:
    """``{league_id: [LeagueInterview, ...]}`` for the context's leagues that have interviews."""
    league_ids = [league.pk for league in ctx.leagues]
    interviews = list(
        Interview.objects.filter(league_id__in=league_ids)
        .annotate(has_rubric=Exists(InterviewBlock.objects.filter(interview=OuterRef("pk"))))
        .order_by("pk")
    )
    if not interviews:
        return {}
    holders: dict[str, set[int]] = {}
    for role, user_id in held_permissions(
        person__tournament=ctx.tournament,
        role__permission__in=INTERVIEWER_ROLE_KEYS,
    ).values_list("role__permission", "person__user_id"):
        holders.setdefault(role.split(".")[0], set()).add(user_id)
    team_leagues = dict(
        Team.objects.filter(league_id__in=league_ids).values_list("pk", "league_id")
    )
    given = Counter(
        InterviewAssignment.objects.filter(interview__in=interviews).values_list(
            "interview_id", "team_id"
        )
    )
    leagues = {league.pk: league for league in ctx.leagues}
    out: dict[int, list[LeagueInterview]] = {}
    for interview in interviews:
        league = leagues[interview.league_id]
        out.setdefault(league.pk, []).append(
            LeagueInterview(
                interview=interview,
                has_rubric=interview.has_rubric,
                interviewers=len(holders.get(league.league_type, ())),
                short=sum(
                    1
                    for team_id, league_id in team_leagues.items()
                    if league_id == league.pk
                    and given[(interview.pk, team_id)] < interview.interviewers_per_team
                ),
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
    if not found[0].interviewers:
        # One item per sport, shared by its leagues.
        out.append(
            ctx.item(
                key=f"interviews:{league.league_type}:no_interviewers",
                league=None,
                cap_sport=league.league_type,
                title=_("No interviewers for rescue")
                if league.league_type == League.Type.RESCUE
                else _("No interviewers for soccer"),
                hint=_("Give someone the Interviewer role under People."),
                url=reverse("interviews:hub", kwargs={"slug": slug}) + sport,
                step="interview_interviewers",
                **common,
            )
        )
    return out


def _short_title(count: int, need: int) -> str:
    """How many teams have fewer than ``need`` interviewers: a plural for each number."""
    if need == 1:
        return ngettext(
            "%(count)s %(interview)s team has fewer than %(need)s interviewer",
            "%(count)s %(interview)s teams have fewer than %(need)s interviewer",
            count,
        )
    return ngettext(
        "%(count)s %(interview)s team has fewer than %(need)s interviewers",
        "%(count)s %(interview)s teams have fewer than %(need)s interviewers",
        count,
    )


def _interview_items(ctx, league, data, several, common, slug, sport) -> list[TodoItem]:
    label = f"{data.interview.name} ({league.abbrev})" if several else league.abbrev
    suffix = f":{data.interview.pk}" if several else ""
    out = []
    if not data.has_rubric:
        out.append(
            ctx.item(
                key=f"league:{league.pk}:interview_rubric{suffix}",
                league=league,
                title=_("The %(interview)s interview has no rubric") % {"interview": label},
                hint=_("Interviewers need a rubric to score the teams."),
                url=reverse(
                    "interviews:interview_edit", kwargs={"slug": slug, "pk": data.interview.pk}
                ),
                step="interview_rubric",
                **common,
            )
        )
    if data.interviewers and data.short:
        need = data.interview.interviewers_per_team
        out.append(
            ctx.item(
                key=f"league:{league.pk}:interview_short{suffix}",
                league=league,
                title=_short_title(data.short, need)
                % {"count": data.short, "interview": label, "need": need},
                hint=_("Assign interviewers on the Interviewers tab."),
                url=reverse("interviews:assignments", kwargs={"slug": slug}) + sport,
                step="interview_assign",
                **common,
            )
        )
    return out
