"""Assigning interviewers to a league's teams: "Assign" spreads the sport's interviewers so that
every team gets ``interviewers_per_team`` different ones (``documents.auto_assign.plan``).

Who "Assign" spreads: holders of the sport's interviewer role in the tournament; the sport's
committee may also be added by hand. Nobody is assigned a team they have a conflict of interest
with (``documents.conflicts``, the tournament's switches shared with documents) or declared one on
its score.
"""

from dataclasses import dataclass

from django.db import transaction

from core.activity.audit import audit_context
from core.models import User
from core.people.service import held_permissions
from core.roles import interviewer_role
from documents.auto_assign import Candidate, covered, plan
from documents.conflicts import conflicts_of_users, declared_conflicts
from interviews.models import InterviewAssignment


def interviewer_users(league, *, by_hand=False):
    """The users holding the sport's interviewer role in the league's tournament, and with
    ``by_hand`` also its committee role."""
    roles = [interviewer_role(league.league_type)]
    if by_hand:
        roles.append(f"{league.league_type}.committee")
    return list(
        User.objects.filter(
            pk__in=held_permissions(
                person__tournament_id=league.tournament_id, role__permission__in=roles
            ).values("person__user_id")
        ).order_by("first_name", "last_name", "email")
    )


@dataclass
class Proposal:
    pairs: list  # (team, user) the proposal adds
    short: list  # teams still below interviewers_per_team


def build_proposal(interview) -> Proposal:
    """The assignments that give each team ``interviewers_per_team`` different interviewers,
    counting those already assigned (an assignment with an unconfirmed conflict or a declared
    one does not count)."""
    league = interview.league
    teams = list(league.teams.order_by("name", "pk"))
    users = {user.pk: user for user in interviewer_users(league)}
    assigned = list(interview.assignments.select_related("interviewer"))
    # Someone assigned by hand may lack the role: conflicts apply to them too.
    conflicts = conflicts_of_users(
        {*users.values(), *(row.interviewer for row in assigned)}, league.tournament, teams
    )
    declared = declared_conflicts(interview.scores, "interviewer_id", "team_id")
    existing = covered(
        teams,
        [(row.interviewer_id, row.team_id, row.conflict_confirmed) for row in assigned],
        conflicts,
        declared,
    )
    # No offered amount: an interviewer may take every team of the league.
    candidates = [
        Candidate(key=user.pk, name=user.get_full_name() or user.email, cap=len(teams))
        for user in users.values()
    ]
    eligible = {
        team.pk: {
            pk
            for pk in users
            if team.pk not in conflicts[pk] and team.pk not in declared.get(pk, ())
        }
        for team in teams
    }
    target = interview.interviewers_per_team
    result = plan([t.pk for t in teams], candidates, eligible, existing, target=target)
    team_by_pk = {t.pk: t for t in teams}
    return Proposal(
        pairs=[(team_by_pk[t], users[u]) for t, u in result.assignments],
        short=[team_by_pk[t] for t in result.short],
    )


@transaction.atomic
def apply_proposal(interview, proposal) -> int:
    """Save ``proposal``'s assignments one by one, so each reaches the activity log. Returns
    how many were new."""
    created = 0
    with audit_context(additional_data={"auto_assigned": True}):
        for team, user in proposal.pairs:
            _row, new = InterviewAssignment.objects.get_or_create(
                interview=interview, team=team, interviewer=user
            )
            created += new
    return created
