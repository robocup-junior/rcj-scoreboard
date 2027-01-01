"""Voting in tests: voters' keys are small fixed numbers, and Python signs where a browser would.

``key(n)`` is the public key of voter ``n``. A test enters it on the roll with ``enter`` and
makes that voter's ballot with ``ballot``.
"""

import json

from django.contrib.auth import get_user_model

from regional import electorate
from regional.ballot import lsag, service
from regional.models import BylawsVersion, Election, Option
from regional.tests.factories import (
    ElectionFactory,
    InstitutionFactory,
    MemberFactory,
    RegionFactory,
    SeatFactory,
    StandInTeamFactory,
)


def secret(number: int) -> int:
    return 1000 + number


def key(number: int) -> str:
    return lsag.public_key(secret(number)).hex()


def league_election(teams: int, *, keys: int | None = None) -> tuple[Election, Option, Option]:
    """A league election being voted on by ``teams`` teams with two candidates. The first
    ``keys`` teams (all of them unless told) entered their key before voting opened: team
    ``n`` key ``n``."""
    election = ElectionFactory()
    institution = InstitutionFactory(region=election.region)
    StandInTeamFactory.create_batch(teams, institution=institution)
    first, second = (
        service.stand(election, MemberFactory(region=election.region), "") for _ in range(2)
    )
    for number, slot in enumerate(electorate.slots(election)[:keys]):
        enter(election, slot, number)
    service.open_voting(election)
    return election, first, second


def open_motion(voters: int, **settings) -> tuple[Election, list]:
    """A motion being voted on in the open by a board of ``voters`` members, the first of
    them a chair; returns it with the members' accounts. The region's bylaws in force say
    that motions are decided by open vote, plus ``settings``."""
    region = RegionFactory()
    BylawsVersion.objects.create(
        region=region,
        number=1,
        settings={"ballot_motion": Election.Mode.OPEN, **settings},
        text="",
        state=BylawsVersion.State.ADOPTED,
        proposed_by=region.created_by,
    )
    seats = [SeatFactory(member=MemberFactory(region=region)) for _ in range(voters)]
    seats[0].role = seats[0].Role.CHAIR
    seats[0].save()
    motion = service.call_motion(region, title="Budget", text="", user=region.created_by)
    service.open_voting(motion)
    return motion, [seat.member.user for seat in seats]


def enter(election: Election, slot, number: int, *, replace: bool = False):
    user = get_user_model().objects.get(pk=slot.user_id)
    return service.enter_key(election, user, slot.key, key(number), replace=replace)


def ballot(election: Election, number: int, option: Option) -> bytes:
    """What voter ``number``'s browser posts for ``option`` at the roll's newest position."""
    entries = list(election.roll.all())
    head = entries[-1].seq
    ring = service.ring_at(entries, head)
    uid = str(election.uid)
    signature = lsag.sign(
        ring,
        lsag.ballot_message(uid, option.pk, head),
        lsag.election_base(uid),
        secret(number),
        ring.index(lsag.public_key(secret(number))),
    )
    return json.dumps(
        {"election": uid, "option": option.pk, "roll": head, **signature.as_hex()}
    ).encode()


def vote(election: Election, number: int, option: Option) -> None:
    service.cast(election, ballot(election, number, option))


def changed(body: bytes, **changes) -> bytes:
    return json.dumps({**json.loads(body), **changes}).encode()
