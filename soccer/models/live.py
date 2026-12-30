"""What the referee app reports while a match is played: the event log and the current state."""

from django.db import models


class LiveReading(models.Model):
    """The clock and score at one moment of one ``run`` (one start of the match on one phone)."""

    class GameStage(models.TextChoices):
        FIRST_HALF = "first_half", "First half"
        HALF_TIME = "half_time", "Half-time"
        SECOND_HALF = "second_half", "Second half"
        FULL_TIME = "full_time", "Full time"

    #: The phone's Ed25519 public key, base64url without padding.
    key = models.CharField(max_length=43)
    run = models.UUIDField()
    game_stage = models.CharField(max_length=16, choices=GameStage.choices)
    #: Time played across both halves; half-time does not count.
    game_ms = models.PositiveIntegerField()
    #: Time left in the current half or break.
    remaining_ms = models.PositiveIntegerField()
    running = models.BooleanField()
    home = models.PositiveSmallIntegerField()
    away = models.PositiveSmallIntegerField()

    class Meta:
        abstract = True


class LiveEvent(LiveReading):
    """One signed event, kept as sent. The reading is the state after the event."""

    match = models.ForeignKey("soccer.Match", on_delete=models.CASCADE, related_name="live_events")
    event_id = models.UUIDField()
    #: Counts per key and run, from 1 without gaps.
    seq = models.PositiveIntegerField()
    type = models.CharField(max_length=16)
    #: The phone's wall time of the event.
    at = models.DateTimeField()
    #: The server's clock minus the phone's when the phone sent it.
    lag = models.DurationField()
    data = models.JSONField()
    received_at = models.DateTimeField()
    #: The exact signed text and its signature, so the event can be checked again later.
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
    def server_at(self):
        """The server's time of the event, so that events of two phones compare."""
        return min(self.at + self.lag, self.received_at)


class LiveState(LiveReading):
    """The latest known reading of a match: display only, never a result.

    It follows the run that began last. The heartbeat's clock is not signed, so it moves this row
    and never the event log.
    """

    match = models.OneToOneField(
        "soccer.Match", on_delete=models.CASCADE, related_name="live_state"
    )
    #: When the run began, on the server's clock.
    began_at = models.DateTimeField()
    #: Who played when it began: the score is theirs, also if the match gets other teams.
    home_team = models.ForeignKey(
        "core.Team", on_delete=models.SET_NULL, null=True, related_name="+"
    )
    away_team = models.ForeignKey(
        "core.Team", on_delete=models.SET_NULL, null=True, related_name="+"
    )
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
