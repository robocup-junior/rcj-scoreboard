"""The board of Lantern Coast and its votes, with the invented voters' ballots.

Two elections are closed: one whose result stands, and one whose result does not because a key
was replaced while ballots came in. Three votes were then called together and share one
announcement: the Rescue representative (announced, with candidates and endorsements), the
Junior chair (a secret ballot being voted on, where your own key will come late) and a motion
(an open vote being voted on).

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
from core.people import profile as volunteer_profiles
from regional import electorate, endorsements, leagues, log
from regional.ballot import lsag, open_vote, ristretto, service
from regional.demo import COAST, YOU, Demo, user
from regional.models import Election, Seat


def issued_keys(election: Election, slot) -> int:
    return election.roll.filter(user_id=slot.user_id, team=slot.team).count()


def demo_secret(election: Election, slot, number: int) -> int:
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
    with log.acting(user):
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
    _announcement(demo)


def _board(demo: Demo) -> None:
    """The board members entered by hand: two of the Major branch, three of the Junior one."""
    today = timezone.localdate()
    with log.acting(user(YOU)):
        for email, role, branch, league in (
            ("hana@example.org", Seat.Role.LEAGUE_REP, leagues.MAJOR, "major-soccer-ssl"),
            ("omar@example.org", Seat.Role.MEMBER, leagues.MAJOR, ""),
            (YOU, Seat.Role.MEMBER, leagues.JUNIOR, ""),
            ("cleo@example.org", Seat.Role.MEMBER, leagues.JUNIOR, ""),
            ("dara@example.org", Seat.Role.MEMBER, leagues.JUNIOR, ""),
        ):
            Seat.objects.create(
                region=demo.coast,
                member=demo.members[email],
                role=role,
                branch=branch,
                league=league,
                starts_on=today - datetime.timedelta(days=20),
                ends_on=today + datetime.timedelta(days=710),
                by_hand=True,
            )
        # One term that was ended early.
        seat = Seat.objects.create(
            region=demo.coast,
            member=demo.members["lena@example.org"],
            role=Seat.Role.MEMBER,
            branch=leagues.MAJOR,
            starts_on=today - datetime.timedelta(days=20),
            ends_on=today + datetime.timedelta(days=710),
            by_hand=True,
        )
        seat.left_on = today - datetime.timedelta(days=1)
        seat.save(update_fields=["left_on"])


def _stand(demo: Demo, election: Election, candidates) -> list:
    options = []
    for email, statement in candidates:
        member = demo.members[email]
        with log.acting(member.user):
            options.append(service.stand(election, member, statement))
    return options


def _election(demo: Demo, league, candidates):
    region = demo.coast
    with log.acting(region.created_by):
        election = service.call_election(
            region, kind=Election.Kind.LEAGUE_REP, user=region.created_by, league=league
        )
    options = _stand(demo, election, candidates)
    with log.acting(region.created_by):
        service.open_voting(election)
    return election, options


def _close(election: Election) -> None:
    with log.acting(election.region.created_by):
        service.close(election)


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
    slots = service.slots(election)
    first = [_enter(election, slot) for slot in slots]
    secrets = [_enter(election, slots[0], replace=True), *first[1:4]]
    for secret, option in zip(secrets, (ben, ben, dara, ben), strict=True):
        _cast(election, secret, option)
    _close(election)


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
    slots = service.slots(election)
    secrets = [_enter(election, slot) for slot in slots]
    _cast(election, secrets[0], ilse)
    _cast(election, secrets[1], tomas)
    _cast(election, _enter(election, slots[2], replace=True), ilse)
    _close(election)


def _announcement(demo: Demo) -> None:
    """Three votes called at once: they share the announcement and nothing else."""
    region = demo.coast
    with log.acting(region.created_by):
        rescue, chair, motion = service.call_votes(
            region,
            user=region.created_by,
            elections=[
                {"kind": Election.Kind.LEAGUE_REP, "league": "junior-rescue"},
                {"kind": Election.Kind.CHAIR, "branch": leagues.JUNIOR},
            ],
            motion={
                "title": "Hold the regional open in Malmö in 2027",
                "text": "The Regional Committee holds its first regional open in Malmö in spring "
                "2027, in the sports hall that Lantern Coast Technical School offers.",
            },
        )
    _rescue(demo, rescue)
    demo.open_election = _chair(demo, chair)
    _motion(demo, motion)


def _rescue(demo: Demo, election: Election) -> None:
    """Announced: two candidates with their endorsements, and one of the three keys entered.
    You open the voting; the team that is not confirmed by then does not vote."""
    ilse, tomas = _stand(
        demo,
        election,
        (
            ("ilse@example.org", "Line and Maze fields that schools can borrow."),
            ("tomas@example.org", "A training day for new mentors every autumn."),
        ),
    )
    # Vera is known to the scoreboard as a volunteer, so she is listed before the others.
    vera = user("vera@example.org")
    volunteer_profiles.save_profile(volunteer_profiles.lock_account(vera), {})
    for option, email in (
        (ilse, "omar@example.org"),
        (ilse, "gus@example.org"),
        (tomas, "hana@example.org"),
        (tomas, "vera@example.org"),
    ):
        endorser = user(email)
        with log.acting(endorser):
            endorsements.endorse(option, endorser)
    you = User.objects.get(email=YOU)
    others = [slot for slot in service.slots(election) if slot.user_id != you.pk]
    _enter(election, others[0])


def _chair(demo: Demo, election: Election) -> Election:
    """A secret ballot being voted on by the four Junior board members. The three invented
    ones have their keys on the roll and two of them have voted, so the key your browser
    makes comes late and you are warned before you cast your ballot."""
    cleo, ben = _stand(
        demo,
        election,
        (
            ("cleo@example.org", "One calendar for all three Junior leagues."),
            ("ben@example.org", "A referee course before every season."),
        ),
    )
    you = User.objects.get(email=YOU)
    invented = [slot for slot in service.slots(election) if slot.user_id != you.pk]
    secrets = [_enter(election, slot) for slot in invented]
    with log.acting(demo.coast.created_by):
        service.open_voting(election)
    _cast(election, secrets[0], cleo)
    _cast(election, secrets[1], ben)
    return election


def _motion(demo: Demo, election: Election) -> None:
    """An open vote of the whole board, with two of the votes cast. It is open whatever the
    bylaws in force say about motions, so that there is always one to try."""
    with log.acting(demo.coast.created_by):
        election.ballot = Election.Mode.OPEN
        election.save(update_fields=["ballot"])
        service.open_voting(election)
    for email, label in (("hana@example.org", service.YES), ("omar@example.org", service.NO)):
        option = election.options.get(label=label)
        voter = user(email)
        with log.acting(voter):
            open_vote.cast(election, voter, electorate.OWN_SLOT, option)


def _vote_in_secret(election: Election, write) -> int:
    options = list(election.options.all())
    base = lsag.election_base(str(election.uid))
    # Every key goes on the roll before the first ballot, as a ballot needs company.
    voters = []
    for number, slot in enumerate(service.slots(election)):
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
    cast = 0
    for number, slot, secret in voters:
        if service.is_counted(election, lsag.key_tag(secret, base).hex()):
            continue
        try:
            _cast(election, secret, _choice(election, options, number))
        except service.Refused as refusal:
            write(f"{election.title}: {slot.name}: {refusal.message}")
        else:
            cast += 1
    return cast


def _vote_in_open(election: Election) -> int:
    options = list(election.options.all())
    cast = 0
    for number, voter in enumerate(open_vote.votes(election)):
        if voter.vote or voter.user.email == YOU:
            continue
        with log.acting(voter.user):
            open_vote.cast(election, voter.user, voter.slot, _choice(election, options, number))
        cast += 1
    return cast


def _choice(election: Election, options: list, number: int):
    if election.kind == Election.Kind.MOTION:
        return options[number % 3 == 2]  # two in three say Yes, the third No
    return options[number % len(options)]


def vote(write) -> None:
    """Every invented voter without a ballot or vote casts one in each vote of Lantern Coast
    that is open; ``write`` prints a line."""
    elections = Election.objects.filter(region__slug=COAST, state=Election.State.VOTING)
    cast = 0
    for election in elections:
        if election.is_secret:
            cast += _vote_in_secret(election, write)
        else:
            cast += _vote_in_open(election)
    write(f"{cast} ballots and votes cast by invented voters.")
