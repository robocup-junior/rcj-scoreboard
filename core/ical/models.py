"""iCal models (#411): the export links. Importing outside feeds is on the backlog (not built).

Imported by ``core.models`` (bottom import), which also registers them for the audit log.
"""

import secrets

from django.conf import settings
from django.db import models

#: ``secrets.token_urlsafe(32)`` is 43 characters.
TOKEN_LENGTH = 43


def new_token() -> str:
    return secrets.token_urlsafe(32)


class CalendarExportLink(models.Model):
    """A private, revocable URL that serves an iCal feed (``/ical/<token>.ics``).

    The token is a bearer secret: it is never written to the audit log (``exclude_fields``),
    never put in a mail, and rotating it invalidates the old URL at once. Exactly the target
    matching ``scope`` is set (a ``CheckConstraint``).
    """

    class Scope(models.TextChoices):
        EVENT = "event", "Whole tournament (staff)"  # not translated
        LEAGUE = "league", "League"  # not translated
        TEAM = "team", "Team"  # not translated
        REFEREE = "referee", "Referee"  # not translated

    tournament = models.ForeignKey(
        "core.Tournament", on_delete=models.CASCADE, related_name="calendar_export_links"
    )
    scope = models.CharField(max_length=10, choices=Scope.choices)
    league = models.ForeignKey(
        "core.League", null=True, blank=True, on_delete=models.CASCADE, related_name="+"
    )
    team = models.ForeignKey(
        "core.Team", null=True, blank=True, on_delete=models.CASCADE, related_name="+"
    )
    referee = models.ForeignKey(
        "soccer.Referee", null=True, blank=True, on_delete=models.CASCADE, related_name="+"
    )
    token = models.CharField(
        max_length=TOKEN_LENGTH, unique=True, default=new_token, editable=False
    )
    # What its entries are written in; empty: the tournament's main language.
    language = models.CharField(max_length=20, blank=True, default="", db_default="")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    rotated_at = models.DateTimeField(null=True, blank=True)
    # Bumped at most once an hour (``core.ical.views``), so a poll is not a write.
    last_used_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["scope", "id"]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(
                        scope="event", league__isnull=True, team__isnull=True, referee__isnull=True
                    )
                    | models.Q(
                        scope="league",
                        league__isnull=False,
                        team__isnull=True,
                        referee__isnull=True,
                    )
                    | models.Q(
                        scope="team", team__isnull=False, league__isnull=True, referee__isnull=True
                    )
                    | models.Q(
                        scope="referee",
                        referee__isnull=False,
                        league__isnull=True,
                        team__isnull=True,
                    )
                ),
                name="core_calendarexportlink_one_target",
            ),
            # One ACTIVE link per target; a revoked one stays as history.
            models.UniqueConstraint(
                fields=["tournament"],
                condition=models.Q(scope="event", revoked_at__isnull=True),
                name="core_calendarexportlink_one_event",
            ),
            models.UniqueConstraint(
                fields=["league"],
                condition=models.Q(scope="league", revoked_at__isnull=True),
                name="core_calendarexportlink_one_league",
            ),
            models.UniqueConstraint(
                fields=["team"],
                condition=models.Q(scope="team", revoked_at__isnull=True),
                name="core_calendarexportlink_one_team",
            ),
            models.UniqueConstraint(
                fields=["referee"],
                condition=models.Q(scope="referee", revoked_at__isnull=True),
                name="core_calendarexportlink_one_referee",
            ),
        ]

    def __str__(self):
        return f"{self.get_scope_display()} calendar link ({self.pk})"

    @property
    def active(self) -> bool:
        return self.revoked_at is None

    @property
    def target(self):
        return {"event": self.tournament, "league": self.league, "team": self.team}.get(
            self.scope
        ) or (self.referee if self.scope == "referee" else None)
