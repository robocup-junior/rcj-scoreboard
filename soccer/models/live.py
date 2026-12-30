"""What the referee app reports while a match is played: the event log and the current state."""

from django.db import models

#: A game controller's ``key`` is this and the pk of its token.
CONTROLLER_KEY = "gc:"


class LiveReading(models.Model):
    """The clock and score at one moment of a match."""

    class Stage(models.TextChoices):
        PRE = "pre", "Before the start"
        FIRST_HALF = "first_half", "First half"
        HALF_TIME = "half_time", "Half-time"
        SECOND_HALF = "second_half", "Second half"
        EXTRA_TIME = "extra_time", "Extra time"
        SHOOTOUT = "shootout", "Penalty shoot-out"
        FULL_TIME = "full_time", "Full time"

    game_stage = models.CharField(max_length=16, choices=Stage.choices)
    #: Time played across both halves; half-time does not count.
    game_ms = models.PositiveIntegerField()
    #: Time left in the current half or break; None when the source does not know (MSL).
    remaining_ms = models.PositiveIntegerField(null=True, blank=True)
    running = models.BooleanField()
    home = models.PositiveSmallIntegerField()
    away = models.PositiveSmallIntegerField()

    class Meta:
        abstract = True


class LiveEvent(LiveReading):
    """One event: signed by a phone and kept as sent, or worked out from what a game controller
    reports (``soccer.services.live_feed``). The reading is the state after the event."""

    #: The phone's Ed25519 public key, base64url without padding; for a controller, see
    #: ``CONTROLLER_KEY``.
    key = models.CharField(max_length=43)
    #: One start of the match on one phone, or one session of a controller.
    run = models.UUIDField()
    match = models.ForeignKey("soccer.Match", on_delete=models.CASCADE, related_name="live_events")
    event_id = models.UUIDField()
    #: Counts per match, key and run, from 1 without gaps.
    seq = models.PositiveIntegerField()
    type = models.CharField(max_length=16)
    #: The sender's wall time of the event.
    at = models.DateTimeField()
    #: The server's clock minus the phone's when the phone sent it.
    lag = models.DurationField()
    data = models.JSONField()
    received_at = models.DateTimeField()
    #: The exact signed text and its signature, so the event can be checked again later; empty
    #: for a controller, whose token vouches for it.
    payload = models.TextField()
    signature = models.CharField(max_length=86)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["match", "event_id"], name="soccer_liveevent_match_event_uniq"
            )
        ]
        indexes = [
            models.Index(fields=["match", "key", "run", "seq"], name="soccer_liveevent_run_seq")
        ]

    def __str__(self):
        return f"{self.type.replace('_', ' ')} in {self.match.code}: {self.home}:{self.away}"

    @property
    def from_controller(self) -> bool:
        return self.key.startswith(CONTROLLER_KEY)

    @property
    def server_at(self):
        """The server's time of the event, so that events of two senders compare."""
        return min(self.at + self.lag, self.received_at)


class LiveState(LiveReading):
    """The latest known reading of a match: display only, never a result.

    It follows the run that began last. The heartbeat's clock is not signed, so it moves this row
    and never the event log. A game controller (``soccer.services.live_feed``)
    writes it only while no phone does; a phone that starts takes the row over.
    """

    class Source(models.TextChoices):
        PHONE = "phone"
        CONTROLLER = "controller"

    source = models.CharField(max_length=10, choices=Source.choices, default=Source.PHONE)
    #: Whose events the row follows, as in ``LiveEvent``.
    key = models.CharField(max_length=43)
    run = models.UUIDField()
    match = models.OneToOneField(
        "soccer.Match", on_delete=models.CASCADE, related_name="live_state"
    )
    #: When the run began, on the server's clock.
    began_at = models.DateTimeField()
    #: Who plays: whose goals ``home`` and ``away`` are. Usually the planned teams, else what the
    #: controller or an organizer said last (``soccer.services.live_teams``).
    home_team = models.ForeignKey(
        "core.Team", on_delete=models.SET_NULL, null=True, related_name="+"
    )
    away_team = models.ForeignKey(
        "core.Team", on_delete=models.SET_NULL, null=True, related_name="+"
    )
    #: The controller's home side is ``away_team``.
    turned = models.BooleanField(default=False)
    #: An organizer changed the planned teams and said that they play, from the next Publish on.
    follows_plan = models.BooleanField(default=False)
    #: The newest event the row includes.
    seq = models.PositiveIntegerField()
    #: The server time the reading belongs to; a running clock is advanced from here.
    as_of = models.DateTimeField()
    #: The server's clock minus the sender's (``live_events.set_clock``).
    lag = models.DurationField(null=True)
    #: The last time the phone was heard, a heartbeat included.
    last_seen = models.DateTimeField()
    #: The phone's own send time of the newest batch, to ignore one that arrives out of order.
    sent_at = models.DateTimeField()

    def __str__(self):
        return f"live state of match {self.match_id}"

    @property
    def teams(self) -> tuple[int | None, int | None]:
        return self.home_team_id, self.away_team_id
