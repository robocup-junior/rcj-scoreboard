"""Running an election: calling it, fixing its voters, the roll of keys, taking ballots, and
closing it.

Votes are called one at a time or several at once; votes called together share an
announcement and are otherwise separate. The bylaws in force when a vote is called say whether
it is secret or open. The voters are fixed when voting opens (``regional.models.Voter``): from
then on nobody works out again who has a vote. An open vote is cast in
``regional.ballot.open_vote``; it has no keys and no ballot box.

The rules that keep a secret ballot secret and the count checkable:

* A voter's browser makes a key pair per election and enters the public key on the roll. The
  roll is append-only; each entry has a position.
* A ballot names an option and the roll position it was made at, and carries a ring signature:
  proof that one of the keys on the roll at that position signed it, without showing which.
  The signature's tag is the same for every ballot of one key, so a second ballot is refused.
* A ballot is only taken at the roll's newest position, so every ballot's ring is as large as
  it can be at that moment. A browser that signed at an older position signs again.
* Nothing is stored with a ballot that says who sent it or when (``regional.models.Ballot``).
* A lost key is replaced by a new entry; the old one stops counting from that position on, and
  the roll shows it. Whether that may have changed the result is ``regional.ballot.tally``.
* A key entered after voting opened is taken and marked as late: the ballots cast before it
  cannot be its own, so its ballot is easier to trace, and the voter is told before voting.
"""

import hashlib
import json
import uuid
from collections import Counter

from auditlog.models import LogEntry
from django.db import transaction
from django.utils import timezone

from core.activity.audit import audit_context, created_changes, log_bulk
from regional import board, electorate, leagues
from regional.ballot import lsag, tally
from regional.bylaws import template as bylaws_template
from regional.models import (
    Ballot,
    BylawsVersion,
    Election,
    KeyCopy,
    Member,
    Option,
    RollEntry,
    Seat,
    Voter,
)

#: A ballot is only taken once this many keys are on the roll (or every voter's, if fewer).
MIN_RING = 3
#: Below this many voters the page says that a small vote hides little.
SMALL_ELECTION = 5
#: Largest body a ballot can reasonably have: 64 hex digits per key on the roll, plus the rest.
MAX_BALLOT_BYTES = 200_000

YES, NO, ABSTAIN = "Yes", "No", "Abstain"


class Refused(Exception):
    """What was asked cannot be done. ``code`` is for scripts, the message for people."""

    def __init__(self, message: str, *, code: str = "refused", status: int = 409, **extra):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status
        self.extra = extra


# ---- calling ------------------------------------------------------------------------------


def ballot_mode(settings: dict, kind: str) -> str:
    """Secret or open, as the bylaws ``settings`` say for votes of this kind."""
    return settings.get("ballot_" + kind, Election.Mode.SECRET)


def call_election(
    region,
    *,
    kind: str,
    user,
    branch: str = "",
    league: str = "",
    announcement: uuid.UUID | None = None,
) -> Election:
    """Announce the election of a league's representative or of a branch's chair."""
    if not region.may_hold_elections:
        raise Refused("A region that was declined holds no elections.")
    settings, _version = bylaws_template.in_force(region)
    if kind == Election.Kind.LEAGUE_REP:
        if league not in region.leagues or leagues.branch_of(league) != leagues.JUNIOR:
            raise Refused(
                "Teams elect the representatives of the region's Junior leagues. "
                "Major league representatives are entered by hand."
            )
        branch = leagues.JUNIOR
        title = f"{leagues.league_name(league)} representative"
        years = settings["rep_term_years"]
    elif kind == Election.Kind.CHAIR:
        if branch not in board.branches(region):
            raise Refused("The region has no league in that branch.")
        league = ""
        title = f"{leagues.BRANCH_NAMES[branch]} chair"
        if not any(seat.branch == branch for seat in board.current_seats(region)):
            raise Refused(
                f"The {title} is elected by the {leagues.BRANCH_NAMES[branch]} board members, "
                "and there are none yet. Call this vote once they are on the board."
            )
        years = settings["chair_term_years"]
    else:
        raise Refused("Motions are called with a title and a text.")
    running = Election.objects.filter(region=region, kind=kind, branch=branch, league=league)
    if running.exclude(state=Election.State.CLOSED).exists():
        raise Refused(f"An election for {title} is already under way.")
    return Election.objects.create(
        region=region,
        kind=kind,
        branch=branch,
        league=league,
        title=title,
        term_years=years,
        ballot=ballot_mode(settings, kind),
        announcement=announcement or uuid.uuid4(),
        created_by=user,
    )


@transaction.atomic
def call_motion(
    region,
    *,
    title: str,
    text: str,
    user,
    bylaws: BylawsVersion | None = None,
    announcement: uuid.UUID | None = None,
) -> Election:
    """Put a motion to the board: Yes, No or Abstain."""
    if not region.may_hold_elections:
        raise Refused("The board of a region that was declined does not vote.")
    settings, _version = bylaws_template.in_force(region)
    election = Election.objects.create(
        region=region,
        kind=Election.Kind.MOTION,
        title=title,
        text=text,
        bylaws=bylaws,
        ballot=ballot_mode(settings, Election.Kind.MOTION),
        announcement=announcement or uuid.uuid4(),
        created_by=user,
    )
    options = Option.objects.bulk_create(
        Option(election=election, label=label, position=position)
        for position, label in enumerate((YES, NO, ABSTAIN))
    )
    log_bulk(options, action=LogEntry.Action.CREATE, changes_for=created_changes)
    return election


@transaction.atomic
def call_votes(region, *, user, elections: list[dict], motion: dict | None = None) -> list:
    """Announce several votes at once, or none of them if one is refused.

    ``elections`` are the ``kind`` with ``league`` or ``branch`` of each seat to fill, ``motion``
    the ``title`` and ``text`` of a motion. Each becomes a vote of its own, with its own
    candidates, voters and count; all they share is the announcement.
    """
    announcement = uuid.uuid4()
    called = [
        call_election(region, user=user, announcement=announcement, **values)
        for values in elections
    ]
    if motion:
        called.append(call_motion(region, user=user, announcement=announcement, **motion))
    if not called:
        raise Refused("Tick what is to be voted on.")
    return called


@transaction.atomic
def stand(election: Election, member: Member, statement: str) -> Option:
    """Enter ``member`` as a candidate, or change the statement of one who already stands."""
    election = lock(election.pk)
    bar = electorate.standing_bar(election, member)
    if bar:
        raise Refused(bar)
    option, _created = Option.objects.update_or_create(
        election=election,
        member=member,
        defaults={"label": member.name, "statement": statement},
        create_defaults={
            "label": member.name,
            "statement": statement,
            "position": election.options.count(),
        },
    )
    return option


@transaction.atomic
def withdraw(election: Election, member: Member) -> None:
    # Read under the lock: removing a candidate removes the ballots cast for them, so a
    # request that saw the election before voting opened must not act on what it saw.
    election = lock(election.pk)
    if election.state != Election.State.ANNOUNCED:
        raise Refused("A candidate can only withdraw before voting opens.")
    Option.objects.filter(election=election, member=member).delete()


@transaction.atomic
def open_voting(election: Election) -> None:
    """Open the vote and fix its voters: one ``Voter`` for every vote there is right now.

    Keys entered while the vote was announced are tied to their voter. A key of somebody who
    has no vote now is marked so that it never counts.
    """
    election = lock(election.pk)
    if election.state != Election.State.ANNOUNCED:
        raise Refused("Voting can only be opened once.")
    if election.kind != Election.Kind.MOTION and not election.options.exists():
        raise Refused("Nobody stands yet. Voting opens once there is a candidate.")
    found = electorate.slots(election)
    if not found:
        raise Refused("Nobody has a vote in this election yet.")
    voters = Voter.objects.bulk_create(
        Voter(
            election=election, user_id=slot.user_id, team=slot.team, name=slot.name, slot=slot.key
        )
        for slot in found
    )
    log_bulk(voters, action=LogEntry.Action.CREATE, changes_for=created_changes)
    places = {(voter.user_id, voter.team_id): voter for voter in voters}
    for entry in election.roll.all():
        entry.voter = places.get((entry.user_id, entry.team_id))
        if entry.voter is None and entry.revoked_seq is None:
            entry.revoked_seq = entry.seq
            KeyCopy.objects.filter(entry=entry).delete()
        entry.save(update_fields=["voter", "revoked_seq"])
    election.state = Election.State.VOTING
    election.opened_at = timezone.now()
    # The entry of the opening names the voters it fixed (``regional.log``).
    with audit_context(additional_data={"voters": [voter.name for voter in voters]}):
        election.save(update_fields=["state", "opened_at", "updated_at"])


# ---- the voters ---------------------------------------------------------------------------


def slots(election: Election) -> list:
    """Every vote there is in this election: the list fixed at opening once there is one,
    and until then worked out from the region as it is today."""
    fixed = list(election.voters.select_related("team"))
    if fixed or election.state != Election.State.ANNOUNCED:
        return fixed
    return electorate.slots(election)


def slots_of(election: Election, user) -> list:
    """The votes ``user`` casts in this election; empty for someone with none."""
    if not user.is_authenticated:
        return []
    return [slot for slot in slots(election) if slot.user_id == user.pk]


def ballot_order(election: Election, slot, options: list[Option]) -> list[Option]:
    """The candidates in the order one voter's ballot lists them: random, different from voter
    to voter, and the same every time this voter opens the page. A motion keeps Yes, No,
    Abstain."""
    if election.kind == Election.Kind.MOTION:
        return options
    seed = f"{election.uid}/{slot.user_id}/{slot.key}"
    return sorted(options, key=lambda option: _shuffled(seed, option.pk))


def _shuffled(seed: str, option_id: int) -> bytes:
    return hashlib.sha256(f"{seed}/{option_id}".encode()).digest()


# ---- the roll -----------------------------------------------------------------------------


def lock(pk: int) -> Election:
    """The election, held until the transaction ends: roll and ballots change one at a time."""
    return Election.objects.select_for_update().get(pk=pk)


def roll_head(election: Election) -> int:
    last = election.roll.order_by("-seq").values_list("seq", flat=True).first()
    return last or 0


def ring_at(entries: list[RollEntry], seq: int) -> list[bytes]:
    """The keys that count at roll position ``seq``, in roll order."""
    return [
        bytes.fromhex(entry.public_key)
        for entry in entries
        if entry.seq <= seq and (entry.revoked_seq is None or entry.revoked_seq > seq)
    ]


def min_ring(election: Election) -> int:
    return min(MIN_RING, len(slots(election)))


def entry_of(election: Election, slot) -> RollEntry | None:
    """The key that counts for this vote right now."""
    entries = election.roll.filter(revoked_seq__isnull=True, user_id=slot.user_id)
    if slot.team is None:
        return entries.filter(team__isnull=True).first()
    return entries.filter(team=slot.team).first()


def find_slot(election: Election, user, slot_key: str):
    for slot in slots_of(election, user):
        if slot.key == slot_key:
            return slot
    raise Refused("You have no such vote in this election.", code="no_vote", status=404)


@transaction.atomic
def enter_key(
    election: Election, user, slot_key: str, public_key: str, *, replace: bool = False
) -> RollEntry:
    """Put a voter's public key on the roll.

    The first key of a vote is entered as it is. With ``replace`` the vote's current key stops
    counting and the new one is marked as a replacement, for everybody to see. A key entered
    while voting is open is marked as late.
    """
    election = lock(election.pk)
    if election.is_closed:
        raise Refused("The election is closed.", code="closed")
    slot = find_slot(election, user, slot_key)
    try:
        lsag.parse_public_key(public_key)
    except ValueError:
        raise Refused("That is not a key.", code="bad_key", status=400) from None
    current = entry_of(election, slot)
    if current and not replace:
        if current.public_key == public_key:
            # The same browser asking twice (two tabs, a lost answer): nothing to do.
            return current
        raise Refused(
            "This vote already has a key on the roll.",
            code="has_key",
            key=current.public_key,
            seq=current.seq,
        )
    if election.roll.filter(public_key=public_key).exists():
        raise Refused("That key is on the roll already.", code="key_taken")
    if replace and not current:
        raise Refused("This vote has no key to replace.", code="no_key")
    seq = roll_head(election) + 1
    if current:
        current.revoked_seq = seq
        current.save(update_fields=["revoked_seq"])
        KeyCopy.objects.filter(entry=current).delete()
    return RollEntry.objects.create(
        election=election,
        seq=seq,
        user=user,
        team=slot.team,
        voter=slot if isinstance(slot, Voter) else None,
        voter_name=slot.name,
        public_key=public_key,
        reissued=bool(current),
        late=election.is_open,
    )


def cast_before(election: Election, entry: RollEntry) -> int:
    """How many ballots were in the box before ``entry`` was on the roll. None of them can be
    this key's, which is what a voter with a late key is warned about."""
    return election.ballots.filter(roll_seq__lt=entry.seq).count()


@transaction.atomic
def keep_copy(election: Election, user, slot_key: str, public_key: str, locked: str) -> bool:
    """Store the locked copy of a vote's key, or delete it when ``locked`` is empty.

    ``public_key`` is the key the browser holds for the vote. A browser that still has a key
    which was replaced since is refused, so it cannot overwrite the copy of the key that counts.
    Held under the election's lock, so no copy is written once closing has deleted them.
    """
    election = lock(election.pk)
    entry = entry_of(election, find_slot(election, user, slot_key))
    if entry is None:
        raise Refused("This vote has no key on the roll.", code="no_key")
    if election.is_closed:
        raise Refused("The election is closed.", code="closed")
    if entry.public_key != public_key:
        raise Refused(
            "This vote has another key on the roll now. Reload the page.", code="stale_key"
        )
    if not locked:
        KeyCopy.objects.filter(entry=entry).delete()
        return False
    KeyCopy.objects.update_or_create(entry=entry, defaults={"locked": locked})
    return True


def roll_payload(election: Election) -> dict:
    """What a browser needs to sign or to check: keys and positions, never names."""
    entries = list(election.roll.all())
    return {
        "election": str(election.uid),
        "state": election.state,
        "head": entries[-1].seq if entries else 0,
        "min_ring": min_ring(election),
        "roll": [
            {"seq": entry.seq, "key": entry.public_key, "revoked": entry.revoked_seq}
            for entry in entries
        ],
        "options": [{"id": option.pk, "label": option.label} for option in election.options.all()],
    }


# ---- ballots ------------------------------------------------------------------------------


def _parse_ballot(body: bytes) -> tuple[str, int, int, lsag.Signature]:
    if len(body) > MAX_BALLOT_BYTES:
        raise ValueError("too large")
    data = json.loads(body)
    if not isinstance(data, dict):
        raise ValueError("not an object")
    option, roll = data.get("option"), data.get("roll")
    if (
        type(option) is not int
        or type(roll) is not int
        or not isinstance(data.get("election"), str)
    ):
        raise ValueError("wrong types")
    signature = lsag.Signature.from_hex(data.get("tag"), data.get("c0"), data.get("s"))
    return data["election"], option, roll, signature


@transaction.atomic
def cast(election: Election, body: bytes) -> None:
    """Take one ballot, or say why not. Knows nothing about who sent it."""
    try:
        uid, option_id, roll_seq, signature = _parse_ballot(body)
    except ValueError:
        raise Refused("The ballot could not be read.", code="malformed", status=400) from None
    if uid != str(election.uid):
        raise Refused("The ballot is for another election.", code="malformed", status=400)
    election = lock(election.pk)
    if not election.is_open:
        raise Refused("Voting is not open.", code="not_open")
    entries = list(election.roll.all())
    head = entries[-1].seq if entries else 0
    if roll_seq != head:
        raise Refused("The roll has changed. Sign again.", code="stale_roll", head=head)
    ring = ring_at(entries, head)
    if len(ring) < min_ring(election):
        raise Refused(
            "Too few voters have a key on the roll yet for a ballot to stay secret.",
            code="ring_too_small",
        )
    if not election.options.filter(pk=option_id).exists():
        raise Refused("There is no such choice.", code="malformed", status=400)
    tag = signature.tag.hex()
    if election.ballots.filter(key_image=tag).exists():
        raise Refused("This key has already voted.", code="already_cast")
    message = lsag.ballot_message(uid, option_id, head)
    if not lsag.verify(ring, message, lsag.election_base(uid), signature):
        raise Refused("The signature does not fit the roll.", code="bad_signature", status=400)
    signed = signature.as_hex()
    Ballot.objects.create(
        election=election,
        option_id=option_id,
        roll_seq=head,
        key_image=tag,
        c0=signed["c0"],
        responses=signed["s"],
    )


def is_counted(election: Election, tag: str) -> bool:
    return election.ballots.filter(key_image=tag).exists()


def ballots_payload(election: Election) -> dict:
    """Every ballot of a closed election, for anyone to count and check again."""
    return {
        "election": str(election.uid),
        "outcome": election.outcome,
        "ballots": [
            {
                "option": ballot.option_id,
                "roll": ballot.roll_seq,
                "tag": ballot.key_image,
                "c0": ballot.c0,
                "s": ballot.responses,
            }
            for ballot in election.ballots.all()
        ],
    }


# ---- closing ------------------------------------------------------------------------------


def majority_needed(election: Election) -> str:
    """The majority a motion needs: the one it was counted with once it is closed; before
    that a simple one, or for a change of the bylaws the one the bylaws in force ask for."""
    if election.is_closed and "majority" in election.outcome:
        return election.outcome["majority"]
    if not election.bylaws_id:
        return tally.SIMPLE
    settings, _version = bylaws_template.in_force(election.region)
    return settings["amendment_majority"]


def _casting_choice(election: Election) -> int | None:
    """The option the chair's casting vote names in an open vote of the board, or None.

    Only when the bylaws in force give the chair a casting vote. A region with two chairs has
    two such votes: they decide when both name the same option, and nothing when they differ.
    """
    settings, _version = bylaws_template.in_force(election.region)
    if election.kind == Election.Kind.LEAGUE_REP or not settings["casting_vote"]:
        return None
    chairs = [
        seat.member.user_id
        for seat in board.current_seats(election.region)
        if seat.role == Seat.Role.CHAIR
    ]
    named = set(
        election.open_votes.filter(voter__user_id__in=chairs).values_list("option_id", flat=True)
    )
    return named.pop() if len(named) == 1 else None


def count(election: Election) -> dict:
    """The outcome of the ballots or open votes cast so far (``Election.outcome``)."""
    options = list(election.options.all())
    entries = list(election.roll.all())
    if election.is_secret:
        cast = election.ballots
        positions = list(cast.values_list("roll_seq", flat=True))
        casting = None
    else:
        cast = election.open_votes
        positions = []
        casting = _casting_choice(election)
    cast_for = Counter(cast.values_list("option_id", flat=True))
    counts = {option.pk: cast_for.get(option.pk, 0) for option in options}
    reissues = [
        (entry.seq, entry.revoked_seq)
        for entry in entries
        if entry.revoked_seq and not entry.never_counted
    ]
    contestable = tally.contestable_reissues(reissues, positions)
    if election.kind == Election.Kind.MOTION:
        yes, no = (
            next(option.pk for option in options if option.label == label) for label in (YES, NO)
        )
        majority = majority_needed(election)
        result = tally.motion(counts[yes], counts[no], contestable, majority, casting == yes)
        result["majority"] = majority
    else:
        result = tally.plurality(counts, contestable, casting)
    return {
        **result,
        "counts": {str(pk): number for pk, number in counts.items()},
        "ballots": sum(counts.values()),
        "electorate": len(slots(election)),
        "keys": len(ring_at(entries, entries[-1].seq)) if entries else 0,
        "roll": entries[-1].seq if entries else 0,
        "reissues": len(reissues),
        "contestable": contestable,
    }


@transaction.atomic
def close(election: Election) -> Election:
    """Stop taking ballots, count, and do what the result says.

    A valid result seats the winner or adopts the bylaws. A result that is tied, or that the
    replaced keys could have changed, changes nothing: the vote is called again.
    """
    election = lock(election.pk)
    if not election.is_open:
        raise Refused("Only an election that is being voted on can be closed.")
    outcome = count(election)
    election.outcome = outcome
    election.state = Election.State.CLOSED
    election.closed_at = timezone.now()
    # The entry of the closing holds the count by the options' names, which the outcome
    # keeps by their numbers only.
    counted = [
        {
            "label": option.label,
            "votes": outcome["counts"][str(option.pk)],
            "won": option.pk == outcome["winner"],
        }
        for option in election.options.all()
    ]
    with audit_context(additional_data={"count": counted}):
        election.save(update_fields=["outcome", "state", "closed_at", "updated_at"])
    KeyCopy.objects.filter(entry__election=election).delete()
    stands = outcome["decided"] and outcome["valid"]
    if election.kind == Election.Kind.MOTION:
        if election.bylaws_id:
            version = election.bylaws
            if stands and outcome["passed"]:
                version.state = BylawsVersion.State.ADOPTED
                version.adopted_on = timezone.localdate()
            else:
                version.state = BylawsVersion.State.REJECTED
            version.save(update_fields=["state", "adopted_on"])
    elif stands:
        winner = election.options.select_related("member").get(pk=outcome["winner"])
        board.seat_winner(election, winner.member)
    return election
