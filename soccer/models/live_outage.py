"""How well live scores arrived: each silence during a match."""

from django.db import models

from soccer.models.live import CONTROLLER_KEY, LiveState


class LiveOutage(models.Model):
    """One silence of a phone or controller while a match was played, written when the next
    update came (``soccer.services.live_outages``). Also gaps too short to count as an outage:
    the page shows them only in the enlarged view of a match."""

    match = models.ForeignKey("soccer.Match", on_delete=models.CASCADE, related_name="live_outages")
    #: Where it was played then; the match may move later.
    field = models.ForeignKey(
        "core.Field", on_delete=models.SET_NULL, null=True, related_name="live_outages"
    )
    source = models.CharField(max_length=10, choices=LiveState.Source.choices)
    #: Who went silent, as in ``LiveEvent.key``.
    key = models.CharField(max_length=43)
    began_at = models.DateTimeField()
    ended_at = models.DateTimeField()
    #: Whose update ended it; empty when none came before the result.
    next_key = models.CharField(max_length=43, blank=True)

    class Meta:
        ordering = ["began_at", "pk"]

    def __str__(self):
        return f"{self.match.code}: silent for {self.length.total_seconds():.0f} s"

    @property
    def length(self):
        return self.ended_at - self.began_at

    @property
    def ending(self) -> str:
        if not self.next_key:
            return "A result was entered; no update came any more"
        if self.next_key == self.key:
            return f"The same {self.source} came back"
        if self.next_key.startswith(CONTROLLER_KEY):
            return "Another controller took over"
        return "Another phone took over" if self.source == "phone" else "A phone took over"
