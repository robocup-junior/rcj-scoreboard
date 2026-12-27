"""Running an election: calling it, the roll of keys, taking ballots, and closing it.

The rules that keep a ballot secret and the count checkable:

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
"""

import json
from collections import Counter

from django.db import transaction
from django.utils import timezone

from regional import board, electorate, leagues
from regional.ballot import lsag, tally
from regional.bylaws import template as bylaws_template
from regional.models import Ballot, BylawsVersion, Election, KeyCopy, Member, Option, RollEntry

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


def call_election(region, *, kind: str, user, branch: str = "", league: str = "") -> Election:
    """Announce the election of a league's representative or of a branch's chair."""
    if not region.may_hold_elections:
        raise Refused("A site admin has to let the region in before it can hold elections.")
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
        created_by=user,
    )


@transaction.atomic
def call_motion(
    region, *, title: str, text: str, user, bylaws: BylawsVersion | None = None
) -> Election:
    """Put a motion to the board: Yes, No or Abstain."""
    if not region.may_hold_elections:
        raise Refused("A site admin has to let the region in before its board can vote.")
    election = Election.objects.create(
        region=region,
        kind=Election.Kind.MOTION,
        title=title,
        text=text,
        bylaws=bylaws,
        created_by=user,
    )
    Option.objects.bulk_create(
        Option(election=election, label=label, position=position)
        for position, label in enumerate((YES, NO, ABSTAIN))
    )
    return election


@transaction.atomic
def stand(election: Election, member: Member, statement: str) -> Option:
    """Enter ``member`` as a candidate, or change the statement of one who already stands."""
    election = _locked(election.pk)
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
    election = _locked(election.pk)
    if election.state != Election.State.ANNOUNCED:
        raise Refused("A candidate can only withdraw before voting opens.")
    Option.objects.filter(election=election, member=member).delete()


@transaction.atomic
def open_voting(election: Election) -> None:
    election = _locked(election.pk)
    if election.state != Election.State.ANNOUNCED:
        raise Refused("Voting can only be opened once.")
    if election.kind != Election.Kind.MOTION and not election.options.exists():
        raise Refused("Nobody stands yet. Voting opens once there is a candidate.")
    if not electorate.slots(election):
        raise Refused("Nobody has a vote in this election yet.")
    election.state = Election.State.VOTING
    election.opened_at = timezone.now()
    election.save(update_fields=["state", "opened_at", "updated_at"])


# ---- the roll -----------------------------------------------------------------------------


def _locked(pk: int) -> Election:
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
    return min(MIN_RING, len(electorate.slots(election)))


def entry_of(election: Election, slot: electorate.Slot) -> RollEntry | None:
    """The key that counts for this vote right now."""
    entries = election.roll.filter(revoked_seq__isnull=True, user_id=slot.user_id)
    if slot.team is None:
        return entries.filter(team__isnull=True).first()
    return entries.filter(team=slot.team).first()


def find_slot(election: Election, user, slot_key: str) -> electorate.Slot:
    for slot in electorate.slots_of(election, user):
        if slot.key == slot_key:
            return slot
    raise Refused("You have no such vote in this election.", code="no_vote", status=404)


@transaction.atomic
def enter_key(
    election: Election, user, slot_key: str, public_key: str, *, replace: bool = False
) -> RollEntry:
    """Put a voter's public key on the roll.

    The first key of a vote is entered as it is. With ``replace`` the vote's current key stops
    counting and the new one is marked as a replacement, for everybody to see.
    """
    election = _locked(election.pk)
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
        voter_name=slot.name,
        public_key=public_key,
        reissued=bool(current),
    )


@transaction.atomic
def keep_copy(election: Election, user, slot_key: str, public_key: str, locked: str) -> bool:
    """Store the locked copy of a vote's key, or delete it when ``locked`` is empty.

    ``public_key`` is the key the browser holds for the vote. A browser that still has a key
    which was replaced since is refused, so it cannot overwrite the copy of the key that counts.
    Held under the election's lock, so no copy is written once closing has deleted them.
    """
    election = _locked(election.pk)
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
    election = _locked(election.pk)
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


def count(election: Election) -> dict:
    """The outcome of the ballots cast so far (``Election.outcome``)."""
    options = list(election.options.all())
    entries = list(election.roll.all())
    positions = list(election.ballots.values_list("roll_seq", flat=True))
    cast_for = Counter(election.ballots.values_list("option_id", flat=True))
    counts = {option.pk: cast_for.get(option.pk, 0) for option in options}
    reissues = [(entry.seq, entry.revoked_seq) for entry in entries if entry.revoked_seq]
    contestable = tally.contestable_reissues(reissues, positions)
    if election.kind == Election.Kind.MOTION:
        by_label = {option.label: counts[option.pk] for option in options}
        majority = majority_needed(election)
        result = tally.motion(by_label[YES], by_label[NO], contestable, majority)
        result["majority"] = majority
    else:
        result = tally.plurality(counts, contestable)
    return {
        **result,
        "counts": {str(pk): number for pk, number in counts.items()},
        "ballots": len(positions),
        "electorate": len(electorate.slots(election)),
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
    election = _locked(election.pk)
    if not election.is_open:
        raise Refused("Only an election that is being voted on can be closed.")
    outcome = count(election)
    election.outcome = outcome
    election.state = Election.State.CLOSED
    election.closed_at = timezone.now()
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
