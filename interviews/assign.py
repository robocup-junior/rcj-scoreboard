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
from documents.auto_assign import Candidate, plan
from documents.conflicts import conflicts_of_users
from interviews.models import InterviewAssignment, InterviewScore
from interviews.scoring import assignments_qs


def _declared_conflicts(interview) -> dict[int, set[int]]:
    """``{user pk: {team pk}}``: the conflicts interviewers declared and an organizer has not
    cleared."""
    declared: dict[int, set[int]] = {}
    for user_pk, team_pk in InterviewScore.objects.filter(
        interview=interview, conflict_declared_at__isnull=False
    ).values_list("interviewer_id", "team_id"):
        declared.setdefault(user_pk, set()).add(team_pk)
    return declared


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


def eligible_interviewers(interview, *, by_hand=False) -> dict:
    """``{user: {team pk}}``: every interviewer of the sport (with ``by_hand`` also its
    committee) and the teams of the league they may interview (no conflict of interest found,
    none declared)."""
    league = interview.league
    teams = list(league.teams.all())
    declared = _declared_conflicts(interview)
    users = interviewer_users(league, by_hand=by_hand)
    conflicts = conflicts_of_users(users, league.tournament, teams)
    eligible = {}
    for user in users:
        conflicted = set(conflicts[user.pk]) | declared.get(user.pk, set())
        eligible[user] = {team.pk for team in teams if team.pk not in conflicted}
    return eligible


@dataclass
class Proposal:
    pairs: list  # (team, user) the proposal adds
    short: list  # teams still below interviewers_per_team


def build_proposal(interview) -> Proposal:
    """The assignments that give each team ``interviewers_per_team`` different interviewers,
    counting those already assigned (an assignment with an unconfirmed conflict or a declared
    one does not count)."""
    teams = list(interview.league.teams.order_by("name", "pk"))
    eligible = eligible_interviewers(interview)
    allowed_of = {user.pk: allowed for user, allowed in eligible.items()}
    existing: dict[int, set[int]] = {team.pk: set() for team in teams}
    assigned = list(
        assignments_qs([interview]).filter(conflict_declared=False).select_related("interviewer")
    )
    # Assigned by hand without the role: conflicts still apply.
    by_hand = {row.interviewer for row in assigned if row.interviewer_id not in allowed_of}
    for user_pk, reasons in conflicts_of_users(by_hand, interview.league.tournament, teams).items():
        allowed_of[user_pk] = {team.pk for team in teams if team.pk not in reasons}
    for row in assigned:
        if row.team_id in existing and (
            row.team_id in allowed_of[row.interviewer_id] or row.conflict_confirmed
        ):
            existing[row.team_id].add(row.interviewer_id)
    # No offered amount: an interviewer may take every team of the league.
    candidates = [
        Candidate(key=user.pk, name=user.get_full_name() or user.email, cap=len(teams))
        for user in eligible
    ]
    by_team = {
        team.pk: {user.pk for user, allowed in eligible.items() if team.pk in allowed}
        for team in teams
    }
    target = interview.interviewers_per_team
    result = plan([t.pk for t in teams], candidates, by_team, existing, target=target)
    team_by_pk = {t.pk: t for t in teams}
    user_by_pk = {u.pk: u for u in eligible}
    return Proposal(
        pairs=[(team_by_pk[t], user_by_pk[u]) for t, u in result.assignments],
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
