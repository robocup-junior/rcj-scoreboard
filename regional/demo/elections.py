"""The board of Lantern Coast and its three votes, with the invented voters' ballots.

The invented voters' ballots are signed here, in Python, so the count check in the browser
verifies signatures made by the other implementation. Their keys are derived from the
election's public name: fine for invented voters, and the reason the command refuses to run
with DEBUG off.
"""

import datetime
import hashlib
import json

from django.utils import timezone

from core.models import User
from regional import electorate, leagues
from regional.ballot import lsag, ristretto, service
from regional.demo import COAST, YOU, Demo
from regional.models import Election, Seat


def issued_keys(election: Election, slot: electorate.Slot) -> int:
    return election.roll.filter(user_id=slot.user_id, team=slot.team).count()


def demo_secret(election: Election, slot: electorate.Slot, number: int) -> int:
    """An invented voter's ``number``-th key for this election (counted from 0). Anyone can
    work it out; that is the point."""
    # A board member's slot is "me" for everyone, so the voter is part of the name too.
    name = f"demo/{election.uid}/{slot.user_id}/{slot.key}/{number}"
    digest = hashlib.sha512(name.encode()).digest()
    return 1 + int.from_bytes(digest, "little") % (ristretto.ORDER - 1)


def _enter(election, slot, *, replace=False) -> int:
    """Put an invented voter's key on the roll and return the secret half."""
    user = User.objects.get(pk=slot.user_id)
    secret = demo_secret(election, slot, issued_keys(election, slot))
    key = lsag.public_key(secret).hex()
    service.enter_key(election, user, slot.key, key, replace=replace)
    return secret


def _cast(election, secret, option) -> None:
    """Sign a ballot as the key ``secret`` and hand it in the way a browser would."""
    entries = list(election.roll.all())
    head = entries[-1].seq
    ring = service.ring_at(entries, head)
    uid = str(election.uid)
    signature = lsag.sign(
        ring,
        lsag.ballot_message(uid, option.pk, head),
        lsag.election_base(uid),
        secret,
        ring.index(lsag.public_key(secret)),
    )
    body = {"election": uid, "option": option.pk, "roll": head, **signature.as_hex()}
    service.cast(election, json.dumps(body).encode())


def build(demo: Demo) -> None:
    _board(demo)
    _soccer(demo)
    _onstage(demo)
    demo.open_election = _rescue(demo)


def _board(demo: Demo) -> None:
    today = timezone.localdate()
    for email, role, league in (
        ("hana@example.org", Seat.Role.LEAGUE_REP, "major-soccer-ssl"),
        ("omar@example.org", Seat.Role.MEMBER, ""),
    ):
        Seat.objects.create(
            region=demo.coast,
            member=demo.members[email],
            role=role,
            branch=leagues.MAJOR,
            league=league,
            starts_on=today - datetime.timedelta(days=20),
            ends_on=today + datetime.timedelta(days=710),
            by_hand=True,
        )


def _election(demo: Demo, league, candidates):
    region = demo.coast
    election = service.call_election(
        region, kind=Election.Kind.LEAGUE_REP, user=region.created_by, league=league
    )
    options = [
        service.stand(election, demo.members[email], statement) for email, statement in candidates
    ]
    service.open_voting(election)
    return election, options


def _soccer(demo: Demo) -> None:
    """Five teams, one key replaced before any ballot came in: the result stands."""
    election, (ben, dara) = _election(
        demo,
        "junior-soccer",
        (
            ("ben@example.org", "I want one tournament a year that every school can reach."),
            ("dara@example.org", "More referees from our own teams."),
        ),
    )
    slots = electorate.slots(election)
    first = [_enter(election, slot) for slot in slots]
    secrets = [_enter(election, slots[0], replace=True), *first[1:4]]
    for secret, option in zip(secrets, (ben, ben, dara, ben), strict=True):
        _cast(election, secret, option)
    service.close(election)


def _onstage(demo: Demo) -> None:
    """Three teams, one key replaced after ballots came in: the lead of one is not enough."""
    election, (ilse, tomas) = _election(
        demo,
        "junior-onstage",
        (
            ("ilse@example.org", "A stage day together with the Soccer and Rescue teams."),
            ("tomas@example.org", "Shared technical checks with the neighboring regions."),
        ),
    )
    slots = electorate.slots(election)
    secrets = [_enter(election, slot) for slot in slots]
    _cast(election, secrets[0], ilse)
    _cast(election, secrets[1], tomas)
    _cast(election, _enter(election, slots[2], replace=True), ilse)
    service.close(election)


def _rescue(demo: Demo) -> Election:
    """Being voted on: the two invented mentors have keys, yours is made in your browser."""
    election, _options = _election(
        demo,
        "junior-rescue",
        (
            ("ilse@example.org", "Line and Maze fields that schools can borrow."),
            ("tomas@example.org", "A training day for new mentors every autumn."),
        ),
    )
    you = User.objects.get(email=YOU)
    for slot in electorate.slots(election):
        if slot.user_id != you.pk:
            _enter(election, slot)
    return election


def vote(write) -> None:
    """Every invented voter without a ballot casts one in each open election of Lantern Coast;
    ``write`` prints a line."""
    elections = Election.objects.filter(region__slug=COAST, state=Election.State.VOTING)
    cast = 0
    for election in elections:
        options = list(election.options.all())
        base = lsag.election_base(str(election.uid))
        # Every key goes on the roll before the first ballot, as a ballot needs company.
        voters = []
        for number, slot in enumerate(electorate.slots(election)):
            if User.objects.get(pk=slot.user_id).email == YOU:
                continue
            entry = service.entry_of(election, slot)
            if entry is None:
                voters.append((number, slot, _enter(election, slot)))
            else:
                secret = demo_secret(election, slot, issued_keys(election, slot) - 1)
                if lsag.public_key(secret).hex() == entry.public_key:
                    voters.append((number, slot, secret))
                # else a key made in a browser: not ours to vote with
        for number, slot, secret in voters:
            if service.is_counted(election, lsag.key_tag(secret, base).hex()):
                continue
            if election.kind == Election.Kind.MOTION:
                option = options[number % 3 == 2]  # two in three say Yes, the third No
            else:
                option = options[number % len(options)]
            try:
                _cast(election, secret, option)
            except service.Refused as refusal:
                write(f"{election.title}: {slot.name}: {refusal.message}")
            else:
                cast += 1
    write(f"{cast} ballots cast by invented voters.")
