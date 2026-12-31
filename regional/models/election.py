"""Elections and motions of a region: candidates and their endorsements, the voters fixed at
opening, the roll of their keys and the secret ballots, and the votes cast in the open."""

import uuid

from django.conf import settings
from django.db import models

from regional import leagues
from regional.models.institution import StandInTeam
from regional.models.people import Member
from regional.models.region import Region

USER = settings.AUTH_USER_MODEL


class Election(models.Model):
    """One vote: a league's teams electing their representative, a branch's board members
    electing their chair, or the whole board deciding a motion."""

    class Kind(models.TextChoices):
        LEAGUE_REP = "league_rep", "League representative"
        CHAIR = "chair", "Chair"
        MOTION = "motion", "Motion"

    class State(models.TextChoices):
        ANNOUNCED = "announced", "Announced"
        VOTING = "voting", "Voting"
        CLOSED = "closed", "Closed"

    class Mode(models.TextChoices):
        SECRET = "secret", "Secret ballot"
        OPEN = "open", "Open vote"

    #: The election's public name: it goes into every signature, and the pages a ballot is
    #: sent to and checked on are addressed by it, never by the region or the row's number.
    uid = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    #: Shared by the votes that were called together; the region's page lists them as one group.
    announcement = models.UUIDField(default=uuid.uuid4, editable=False, db_index=True)
    region = models.ForeignKey(Region, on_delete=models.CASCADE, related_name="elections")
    kind = models.CharField(max_length=10, choices=Kind.choices)
    branch = models.CharField(max_length=6, choices=leagues.BRANCH_CHOICES, blank=True, default="")
    league = models.CharField(max_length=40, blank=True, default="")
    title = models.CharField(max_length=200)
    text = models.TextField(blank=True, default="")
    #: Secret or open, fixed from the bylaws in force when the vote is called.
    ballot = models.CharField(max_length=6, choices=Mode.choices, default=Mode.SECRET)
    #: Length of the term the winner serves, fixed from the bylaws when the election is called.
    term_years = models.PositiveSmallIntegerField(default=1)
    bylaws = models.OneToOneField(
        "regional.BylawsVersion",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="motion",
    )
    state = models.CharField(max_length=10, choices=State.choices, default=State.ANNOUNCED)
    created_by = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    opened_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    #: The count and what follows from it, written once at closing (regional.ballot.tally).
    outcome = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return self.title

    @property
    def is_open(self) -> bool:
        return self.state == self.State.VOTING

    @property
    def is_closed(self) -> bool:
        return self.state == self.State.CLOSED

    @property
    def is_secret(self) -> bool:
        return self.ballot == self.Mode.SECRET


class Option(models.Model):
    """What a ballot can name: a candidate, or Yes, No and Abstain on a motion."""

    election = models.ForeignKey(Election, on_delete=models.CASCADE, related_name="options")
    label = models.CharField(max_length=160)
    member = models.ForeignKey(
        Member, on_delete=models.CASCADE, null=True, blank=True, related_name="candidacies"
    )
    statement = models.TextField(blank=True, default="", max_length=1200)
    position = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["position", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["election", "member"],
                condition=models.Q(member__isnull=False),
                name="regional_option_member_once",
            ),
        ]

    def __str__(self):
        return self.label


class Endorsement(models.Model):
    """One person's public support for one candidate. The order they are listed in is
    ``regional.endorsements``."""

    option = models.ForeignKey(Option, on_delete=models.CASCADE, related_name="endorsements")
    user = models.ForeignKey(USER, on_delete=models.CASCADE, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        constraints = [
            models.UniqueConstraint(fields=["option", "user"], name="regional_endorsement_once"),
        ]

    def __str__(self):
        return f"{self.user_id} for {self.option}"


class Voter(models.Model):
    """One vote in an election, written when voting opens and never changed after.

    From then on these rows are the electorate: a team confirmed later has no vote, and a board
    member whose seat ends during the vote keeps theirs. A row answers as the slot it was
    written from (``regional.electorate.Slot``): ``key``, ``name``, ``user_id`` and ``team``.
    """

    election = models.ForeignKey(Election, on_delete=models.CASCADE, related_name="voters")
    user = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="+")
    #: Set when this is a team's vote (league elections); the user is then its mentor.
    team = models.ForeignKey(
        StandInTeam, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    name = models.CharField(max_length=200)
    #: ``team-<id>`` for a team's vote, ``me`` for a board member's own.
    slot = models.CharField(max_length=40)

    class Meta:
        ordering = ["id"]
        constraints = [
            models.UniqueConstraint(
                fields=["election", "user", "slot"], name="regional_voter_slot_once"
            ),
        ]

    def __str__(self):
        return self.name

    @property
    def key(self) -> str:
        return self.slot


class RollEntry(models.Model):
    """One public key on an election's roll, and the voter it was entered for.

    The roll is append-only and public: who holds a key is no secret, which key signed a ballot
    is. A voter who lost a key gets a new entry (``reissued``) and the old one is marked with
    the position it stopped counting at (``revoked_seq``), so everybody can see who was issued
    a second key and when. A key entered before voting opened for somebody who then had no vote
    is marked as revoked at its own position: it never counts.
    """

    election = models.ForeignKey(Election, on_delete=models.CASCADE, related_name="roll")
    seq = models.PositiveIntegerField()
    user = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="+")
    #: Set when the key is a team's vote (league elections); the user is then its mentor.
    team = models.ForeignKey(
        StandInTeam, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    #: The fixed voter this key belongs to; empty until voting opens.
    voter = models.ForeignKey(
        Voter, on_delete=models.CASCADE, null=True, blank=True, related_name="keys"
    )
    voter_name = models.CharField(max_length=200)
    public_key = models.CharField(max_length=64)
    reissued = models.BooleanField(default=False)
    #: Entered after voting opened. Ballots cast before it cannot be this key's, which makes
    #: its own ballot easier to trace; the voter is warned.
    late = models.BooleanField(default=False)
    revoked_seq = models.PositiveIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["seq"]
        constraints = [
            models.UniqueConstraint(fields=["election", "seq"], name="regional_roll_seq_once"),
            models.UniqueConstraint(
                fields=["election", "public_key"], name="regional_roll_key_once"
            ),
            models.UniqueConstraint(
                fields=["election", "user"],
                condition=models.Q(team__isnull=True, revoked_seq__isnull=True),
                name="regional_roll_one_key_per_person",
            ),
            models.UniqueConstraint(
                fields=["election", "team"],
                condition=models.Q(team__isnull=False, revoked_seq__isnull=True),
                name="regional_roll_one_key_per_team",
            ),
        ]

    def __str__(self):
        return f"{self.election_id}/{self.seq}"

    @property
    def slot(self) -> str:
        """The name the browser files this voter's key under."""
        return f"team-{self.team_id}" if self.team_id else "me"

    @property
    def never_counted(self) -> bool:
        """Entered for somebody who had no vote when voting opened."""
        return self.revoked_seq == self.seq


class KeyCopy(models.Model):
    """A voter's key, locked with a passphrase in the browser, kept so another device can vote.

    The server cannot open it. It is deleted when the election closes and when the key is
    replaced.
    """

    entry = models.OneToOneField(RollEntry, on_delete=models.CASCADE, related_name="copy")
    locked = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"copy of {self.entry}"


class Ballot(models.Model):
    """A cast ballot. It names an option and proves that one key on the roll signed it.

    Deliberately without a voter, a time or an address, and never entered in the audit log:
    nothing stored may tie a ballot to a person. ``key_image`` is the same for every ballot one
    key signs in this election, which is how a second ballot is refused; it is also the default
    order, so that the order of casting is not the order of reading.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    election = models.ForeignKey(Election, on_delete=models.CASCADE, related_name="ballots")
    option = models.ForeignKey(Option, on_delete=models.CASCADE, related_name="ballots")
    #: The roll position the ring was taken at.
    roll_seq = models.PositiveIntegerField()
    key_image = models.CharField(max_length=64)
    c0 = models.CharField(max_length=64)
    responses = models.JSONField()

    class Meta:
        ordering = ["key_image"]
        constraints = [
            models.UniqueConstraint(
                fields=["election", "key_image"], name="regional_ballot_one_per_key"
            ),
        ]

    def __str__(self):
        return self.key_image[:12]


class OpenVote(models.Model):
    """A vote cast in the open: who voted, for what and when, for everybody to read.

    Only elections whose ``ballot`` is open have these; a secret one has ``Ballot`` rows, which
    name nobody.
    """

    election = models.ForeignKey(Election, on_delete=models.CASCADE, related_name="open_votes")
    voter = models.OneToOneField(Voter, on_delete=models.CASCADE, related_name="open_vote")
    option = models.ForeignKey(Option, on_delete=models.CASCADE, related_name="open_votes")
    cast_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["cast_at", "id"]

    def __str__(self):
        return f"{self.voter}: {self.option}"
