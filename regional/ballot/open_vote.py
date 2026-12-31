"""A vote cast in the open: no keys, no ballot box, every vote with the voter's name.

Whether a vote is open is fixed from the bylaws when it is called (``Election.ballot``). The
voters are the ones fixed at opening, as for a secret ballot. A vote is cast once and cannot be
changed; who voted how is shown from the first vote on, and counted by
``regional.ballot.service.count`` at closing.
"""

from django.db import transaction

from regional.ballot import service
from regional.models import Election, OpenVote, Option


@transaction.atomic
def cast(election: Election, user, slot_key: str, option: Option) -> OpenVote:
    """Record the vote ``user`` casts for the slot ``slot_key`` (an option of this election),
    or say why not."""
    election = service.lock(election.pk)
    if election.is_secret:
        raise service.Refused("This vote is by secret ballot.", code="secret", status=404)
    if not election.is_open:
        raise service.Refused("Voting is not open.", code="not_open")
    voter = service.find_slot(election, user, slot_key)
    if OpenVote.objects.filter(voter=voter).exists():
        raise service.Refused("This vote is cast already. It cannot be changed.", code="cast")
    return OpenVote.objects.create(election=election, voter=voter, option=option)


def votes(election: Election) -> list:
    """The fixed voters of an open vote, each with ``vote`` (its ``OpenVote``, or None while
    it is not cast), in the order of the list."""
    voters = list(election.voters.select_related("user__regional_profile", "team"))
    cast_by = {vote.voter_id: vote for vote in election.open_votes.select_related("option")}
    for voter in voters:
        voter.vote = cast_by.get(voter.pk)
    return voters
