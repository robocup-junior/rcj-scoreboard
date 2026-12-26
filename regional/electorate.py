"""Who votes in an election, and who may stand in it.

* A league's representative is elected by the league's teams in the region: one vote per team,
  cast by its mentor. A team counts once its institution has confirmed it and the institution
  itself is confirmed.
* A branch's chair is elected by the board members of that branch.
* A motion is decided by the whole board.

A voter's place is a *slot*: ``team-<id>`` for a team's vote, ``me`` for a board member's own.
One person can hold several slots in one election (a mentor of two teams).
"""

from dataclasses import dataclass

from regional import board
from regional.models import Election, Member, StandInTeam

OWN_SLOT = "me"


@dataclass(frozen=True)
class Slot:
    key: str
    #: The name the public roll shows next to the key.
    name: str
    user_id: int
    team: StandInTeam | None = None


def _team_slots(election: Election) -> list[Slot]:
    teams = StandInTeam.objects.filter(
        region=election.region,
        league=election.league,
        confirmed_at__isnull=False,
        institution__confirmed_at__isnull=False,
    ).select_related("institution")
    return [
        Slot(f"team-{team.pk}", f"{team.name} ({team.institution.name})", team.mentor_id, team)
        for team in teams
    ]


def _board_slots(election: Election) -> list[Slot]:
    members = {}
    for seat in board.current_seats(election.region):
        if election.kind == Election.Kind.CHAIR and seat.branch != election.branch:
            continue
        members.setdefault(seat.member_id, seat.member)
    return [Slot(OWN_SLOT, member.name, member.user_id) for member in members.values()]


def slots(election: Election) -> list[Slot]:
    """Every vote there is in this election."""
    if election.kind == Election.Kind.LEAGUE_REP:
        return _team_slots(election)
    return _board_slots(election)


def slots_of(election: Election, user) -> list[Slot]:
    """The votes ``user`` casts in this election; empty for someone with none."""
    if not user.is_authenticated:
        return []
    return [slot for slot in slots(election) if slot.user_id == user.pk]


def standing_bar(election: Election, member: Member) -> str:
    """Why ``member`` may not stand in ``election``; empty when they may."""
    if election.kind == Election.Kind.MOTION:
        return "Nobody stands in a motion."
    if election.state != Election.State.ANNOUNCED:
        return "Candidates can only come forward before voting opens."
    if member.region_id != election.region_id:
        return "Only people with a profile in this region can stand."
    if election.kind == Election.Kind.CHAIR:
        return board.chair_bar(member, election.branch)
    return ""
