"""Endorsements of candidates: who may give one, and the order they are listed in.

Anybody with an account may endorse a candidate, and take the endorsement back, until the vote
closes. Nobody endorses their own candidacy. An endorsement is public and carries the name of
the account.
"""

from collections import defaultdict

from regional.ballot.service import Refused
from regional.models import Election, Endorsement, Member, Option

TRUSTEE, EXECUTIVE, LEAGUE_COMMITTEE, ANY_COMMITTEE, VOLUNTEER, OTHER = range(6)

#: What is written beside an endorser's name. Only the groups that ``group_of`` can return
#: today are named; "all others" have no word beside their name.
GROUP_NAMES = {VOLUNTEER: "volunteer"}


def group_of(user, election: Election) -> int:
    """The group ``user`` is listed in under a candidate of ``election``; lower comes first.

    0 RCF trustee, 1 RoboCupJunior executive, 2 committee member of the election's league,
    3 committee member of any league, 4 volunteer, 5 everybody else.

    The first four are offices the slot manager keeps and the scoreboard does not know. They
    will be read from the slot manager through an interface that is not built yet (Shape 82);
    ``election`` is here for group 2, which depends on the league. Until then nobody is in
    them, and this tells a volunteer (an account with a volunteer profile in the scoreboard,
    ``core.people.profile``) from everybody else.
    """
    return VOLUNTEER if hasattr(user, "volunteer_profile") else OTHER


def _open_for(option: Option, user) -> None:
    """Refuse unless ``user`` may endorse ``option`` or take an endorsement of it back now."""
    if option.member is None:
        raise Refused("Only a candidate can be endorsed.")
    if option.election.state != Election.State.ANNOUNCED:
        raise Refused("Voting has opened. Endorsements can no longer be given or taken back.")
    if option.member.user_id == user.pk:
        raise Refused("You cannot endorse your own candidacy.")


def endorse(option: Option, user) -> Endorsement:
    _open_for(option, user)
    endorsement, _created = Endorsement.objects.get_or_create(option=option, user=user)
    return endorsement


def take_back(option: Option, user) -> None:
    _open_for(option, user)
    Endorsement.objects.filter(option=option, user=user).delete()


def listed(election: Election) -> dict[int, list[Endorsement]]:
    """The endorsements of each candidate by option id, in the order the page lists them: by
    group, then by time. Each carries ``name`` and ``group_name`` (blank for a group without a
    word of its own)."""
    rows = Endorsement.objects.filter(option__election=election).select_related(
        "user__volunteer_profile", "user__regional_profile"
    )
    by_option = defaultdict(list)
    for row in rows:
        row.group = group_of(row.user, election)
        row.group_name = GROUP_NAMES.get(row.group, "")
        row.name = Member(user=row.user).name
        by_option[row.option_id].append(row)
    for found in by_option.values():
        found.sort(key=lambda row: (row.group, row.created_at, row.pk))
    return dict(by_option)
