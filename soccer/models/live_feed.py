"""Live updates from game controllers (contract v1): feed tokens, team aliases, the raw updates.

A game controller posts the state of a match to ``/api/v1/live/events/`` with a feed token.
A controller's session keeps one ``ControllerUpdate`` row, replaced by each newer update; a
``final`` update also keeps its own row, which waits for a host. A matched update moves the
match's ``LiveState`` while no phone reports it.
"""

from __future__ import annotations

import hashlib
import json
import secrets

from django.conf import settings
from django.db import models
from django.db.models.functions import Lower
from django.utils import timezone

from core.concurrency import snapshot_token


class LiveFeedToken(models.Model):
    """Bearer credential ``<selector>.<secret>`` for one tournament; only the secret's hash is
    stored (the ``MatchCapabilityToken`` scheme). Optionally limited to one league and/or field.
    """

    SELECTOR_BYTES = 16
    SECRET_BYTES = 32

    tournament = models.ForeignKey(
        "core.Tournament", on_delete=models.CASCADE, related_name="live_feed_tokens"
    )
    league = models.ForeignKey(
        "core.League", null=True, blank=True, on_delete=models.CASCADE, related_name="+"
    )
    field = models.ForeignKey(
        "core.Field", null=True, blank=True, on_delete=models.CASCADE, related_name="+"
    )
    label = models.CharField(max_length=80)
    selector = models.CharField(max_length=64, unique=True, editable=False)
    verifier_hash = models.CharField(max_length=64, editable=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="live_feed_tokens"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)
    # Bumped at most once a minute (``soccer.api.live_feed``), so each post is not a token write.
    last_used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("-created_at", "-pk")

    def __str__(self):
        return f"feed token {self.label} (sel={self.selector[:6]}…)"

    @staticmethod
    def hash_secret(secret: str) -> str:
        return hashlib.sha256(secret.encode("utf-8")).hexdigest()

    @classmethod
    def mint(cls, *, tournament, created_by, label, ttl, league=None, field=None):
        """``(token, "selector.secret")``; the secret exists only in the returned string."""
        selector = secrets.token_urlsafe(cls.SELECTOR_BYTES)
        secret = secrets.token_urlsafe(cls.SECRET_BYTES)
        token = cls.objects.create(
            tournament=tournament,
            league=league,
            field=field,
            label=label,
            selector=selector,
            verifier_hash=cls.hash_secret(secret),
            created_by=created_by,
            expires_at=timezone.now() + ttl,
        )
        return token, f"{selector}.{secret}"

    def verify_secret(self, secret: str) -> bool:
        return secrets.compare_digest(self.verifier_hash, self.hash_secret(secret))

    def is_live(self) -> bool:
        return self.revoked_at is None and self.expires_at > timezone.now()


class TeamAlias(models.Model):
    """How a controller names a team in one league: its number and/or name -> the Team."""

    MAX_NUMBER = 2**31 - 1  # external_number, an int4

    league = models.ForeignKey("core.League", on_delete=models.CASCADE, related_name="+")
    team = models.ForeignKey("core.Team", on_delete=models.CASCADE, related_name="+")
    external_number = models.PositiveIntegerField(null=True, blank=True)
    external_name = models.CharField(max_length=120, blank=True)

    class Meta:
        ordering = ("league", "external_number", "external_name")
        constraints = [
            models.UniqueConstraint(
                fields=["league", "external_number"],
                condition=models.Q(external_number__isnull=False),
                name="soccer_teamalias_league_number_uniq",
            ),
            models.UniqueConstraint(
                "league",
                Lower("external_name"),
                condition=~models.Q(external_name=""),
                name="soccer_teamalias_league_name_uniq",
            ),
            models.CheckConstraint(
                condition=models.Q(external_number__isnull=False) | ~models.Q(external_name=""),
                name="soccer_teamalias_names_something",
            ),
        ]

    def __str__(self):
        return f"{self.said} -> {self.team_id}"

    @property
    def said(self) -> str:
        number = "" if self.external_number is None else str(self.external_number)
        return " / ".join(part for part in (number, self.external_name) if part)


class ControllerUpdate(models.Model):
    """A session's newest body (``is_final`` false, one per token and session) or a final body,
    stored as sent, with what the server made of it."""

    class Status(models.TextChoices):
        APPLIED = "applied", "Applied"
        UNMATCHED = "stored_unmatched", "Not matched"
        STALE = "stale", "Older than the last applied"

    class Final(models.TextChoices):
        NONE = "", "Not a final result"
        STAGED = "staged", "Waiting for a person"
        CONFIRMED = "confirmed", "Confirmed by a person"
        DISMISSED = "dismissed", "Dismissed by a person"

    tournament = models.ForeignKey("core.Tournament", on_delete=models.CASCADE, related_name="+")
    token = models.ForeignKey(LiveFeedToken, on_delete=models.CASCADE, related_name="updates")
    event_id = models.CharField(max_length=200)
    source = models.CharField(max_length=80)
    session = models.CharField(max_length=200)
    seq = models.PositiveBigIntegerField()
    sent_at = models.DateTimeField()
    received_at = models.DateTimeField(auto_now_add=True)
    payload = models.JSONField()
    match = models.ForeignKey(
        "soccer.Match", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    #: The controller's home side is the scoreboard's away team.
    swapped = models.BooleanField(default=False)
    status = models.CharField(max_length=20, choices=Status.choices)
    is_final = models.BooleanField(default=False)
    final_state = models.CharField(max_length=10, choices=Final.choices, blank=True)
    #: Why a final waits for a person, in words for the host page.
    final_note = models.CharField(max_length=200, blank=True)
    handled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    handled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("-received_at", "-pk")
        constraints = [
            models.UniqueConstraint(
                fields=["token", "event_id"],
                condition=models.Q(is_final=True),
                name="soccer_controllerupdate_final_uniq",
            ),
            models.UniqueConstraint(
                fields=["token", "session"],
                condition=models.Q(is_final=False),
                name="soccer_controllerupdate_session_uniq",
            ),
        ]
        indexes = [
            models.Index(fields=["match", "status"], name="soccer_ctrlupdate_match"),
            models.Index(fields=["tournament", "status"], name="soccer_ctrlupdate_t_status"),
        ]

    def __str__(self):
        return self.event_id

    # What the controller said, oriented to the scoreboard's sides, for the host page.

    @property
    def state(self) -> str:
        return self.payload.get("state") or ""

    @property
    def period(self) -> str:
        return self.payload.get("period") or ""

    @property
    def clock(self) -> dict:
        clock = self.payload.get("clock")
        return clock if isinstance(clock, dict) else {}

    @property
    def clock_text(self) -> str:
        """``4:48 left`` from ``remaining_s``, else ``5:12`` from ``elapsed_s``, else empty."""
        for key, suffix in (("remaining_s", " left"), ("elapsed_s", "")):
            value = self.clock.get(key)
            if isinstance(value, int | float) and not isinstance(value, bool):
                minutes, seconds = divmod(int(value), 60)
                return f"{minutes}:{seconds:02d}{suffix}"
        return ""

    @property
    def score(self) -> dict:
        score = self.payload.get("score")
        return score if isinstance(score, dict) else {}

    @property
    def home_score(self):
        return self.score.get("away" if self.swapped else "home")

    @property
    def away_score(self):
        return self.score.get("home" if self.swapped else "away")

    @property
    def subject(self) -> dict:
        subject = self.payload.get("subject")
        return subject if isinstance(subject, dict) else {}

    @property
    def subject_key(self) -> str:
        """Names the subject: a session's row can move on to another match."""
        text = json.dumps(self.subject, sort_keys=True)
        return hashlib.sha256(text.encode()).hexdigest()[:16]

    @property
    def decision_token(self) -> str:
        """What a host's click is decided on. Without ``seq``: a running match sends updates all
        the time, and a newer one about the same match must not refuse the click."""
        return snapshot_token(
            self, [self.subject_key, self.status, self.match_id, self.final_state]
        )

    @property
    def waits_for_confirmation(self) -> bool:
        return self.is_final and self.final_state == self.Final.STAGED and self.match_id is not None

    @property
    def teams_text(self) -> str:
        """``B-Human vs 12``: each team as the controller named it, else by its number; its home
        first, as in the score."""
        teams = sorted(self.subject.get("teams") or [], key=lambda t: t.get("side") == "away")
        return " vs ".join(str(t.get("name") or t.get("number") or "?") for t in teams)

    @property
    def summary(self) -> str:
        """``Running · second half · 4:48 left · 2-1``."""
        parts = [self.state.replace("_", " ").capitalize(), self.period.replace("_", " ")]
        parts.append(self.clock_text)
        if self.home_score is not None and self.away_score is not None:
            parts.append(f"{self.home_score}\N{EN DASH}{self.away_score}")
        return " · ".join(p for p in parts if p)
