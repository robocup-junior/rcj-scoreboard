"""Who votes in an election, and who may stand in it.

Both are asked of the election rules of the bylaws in force (``regional.rules``): each rule is
a graph that answers yes or no for one person. Until a board changes them, the rules say:

* A league's representative is elected by the league's teams in the region: one vote per team,
  cast by its mentor. A team counts once its institution has confirmed it and the institution
  itself is confirmed.
* A branch's chair is elected by the board members of that branch.
* A motion is decided by the whole board.

A voter's place is a *slot*: ``team-<id>`` for a team's vote, ``me`` for a person's own.
One person can hold several slots in one election (a mentor of two teams). Whether a rule
gives one vote each or one for each confirmed team is a setting of the rule's result.
"""

from dataclasses import dataclass

from regional.models import Election, Member, StandInTeam
from regional.rules import defaults, in_force
from regional.rules.evaluation import name_of
from regional.rules.facts import Book

OWN_SLOT = "me"


@dataclass(frozen=True)
class Slot:
    key: str
    #: The name the public roll shows next to the key.
    name: str
    user_id: int
    team: StandInTeam | None = None


def slots(election: Election) -> list[Slot]:
    """Every vote there is in this election."""
    book = Book(election.region)
    ruling = in_force.ruling(election, defaults.VOTE, book)
    found = []
    for user in book.people():
        answer = ruling.of(user)
        if not answer.yes:
            continue
        if answer.votes == "team":
            found += [
                Slot(f"team-{team.pk}", f"{team.name} ({team.institution.name})", user.pk, team)
                for team in book.teams_of(user.pk, {"league": "election"}, election)
            ]
        else:
            found.append(Slot(OWN_SLOT, name_of(user), user.pk))
    # Teams in the order of the region's list, whoever mentors them.
    teams = {team.pk: place for place, team in enumerate(book.teams)}
    return sorted(found, key=lambda slot: teams.get(slot.team.pk, 0) if slot.team else -1)


def slots_of(election: Election, user) -> list[Slot]:
    """The votes ``user`` casts in this election; empty for someone with none."""
    if not user.is_authenticated:
        return []
    return [slot for slot in slots(election) if slot.user_id == user.pk]


def standing_bar(election: Election, member: Member) -> str:
    """Why ``member`` may not stand in ``election``; empty when they may. ``member`` may be
    unsaved, for somebody without a part in the region: a person is all it needs."""
    if election.kind == Election.Kind.MOTION:
        return "Nobody stands in a motion."
    if election.state != Election.State.ANNOUNCED:
        return "Candidates can only come forward before voting opens."
    answer = in_force.ruling(election, defaults.STAND).of(member.user)
    if answer.yes:
        return ""
    return answer.reason or "The rules of this election do not let this person stand."
