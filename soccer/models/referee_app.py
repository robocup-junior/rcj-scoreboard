"""Referee-app capability tokens and their idempotent result submissions."""

import datetime
import hashlib
import secrets

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.crypto import salted_hmac

from core.models.hours import tournament_tz


class MatchCapabilityToken(models.Model):
    """Per-match bearer credential ``<selector>.<secret>``; only the secret's hash is stored.

    The secret is derived from the random selector with ``SECRET_KEY``, so ``raw_token`` can give a
    referee the same link again while the database alone still gives nobody a working token.
    """

    SELECTOR_BYTES = 16

    selector = models.CharField(max_length=64, unique=True)
    verifier_hash = models.CharField(max_length=64)
    match = models.ForeignKey(
        "soccer.Match", on_delete=models.CASCADE, related_name="capability_tokens"
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="minted_capability_tokens",
    )
    expires_at = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"token for {self.match_id} (sel={self.selector[:6]}…)"

    @staticmethod
    def hash_secret(secret: str) -> str:
        return hashlib.sha256(secret.encode("utf-8")).hexdigest()

    @staticmethod
    def _derive_secret(selector: str) -> str:
        return salted_hmac("soccer.capability_token", selector, algorithm="sha256").hexdigest()

    @classmethod
    def mint(cls, *, match, created_by, ttl):
        selector = secrets.token_urlsafe(cls.SELECTOR_BYTES)
        secret = cls._derive_secret(selector)
        token = cls.objects.create(
            selector=selector,
            verifier_hash=cls.hash_secret(secret),
            match=match,
            created_by=created_by,
            expires_at=timezone.now() + ttl,
        )
        return token, f"{selector}.{secret}"

    def raw_token(self) -> str | None:
        """The whole token again, or None when its secret was not derived with today's key."""
        secret = self._derive_secret(self.selector)
        return f"{self.selector}.{secret}" if self.verify_secret(secret) else None

    def verify_secret(self, secret: str) -> bool:
        return secrets.compare_digest(self.verifier_hash, self.hash_secret(secret))

    def is_live(self) -> bool:
        return self.revoked_at is None and self.expires_at > timezone.now()

    @staticmethod
    def takes_events(tournament) -> models.Q:
        """The links that still take live events: until they expire or their day ends.

        A phone that was offline sends its events later than the link's few hours, up to the end
        of the tournament's local day the link was made on. Revoked links are left to the caller.
        """
        now = timezone.now()
        tz = tournament_tz(tournament)
        midnight = datetime.datetime.combine(now.astimezone(tz).date(), datetime.time.min, tz)
        return models.Q(expires_at__gt=now) | models.Q(created_at__gte=midnight)


class ResultSubmission(models.Model):
    """Idempotency record: one row per accepted (token, idempotency_key)."""

    token = models.ForeignKey(
        MatchCapabilityToken, on_delete=models.CASCADE, related_name="submissions"
    )
    idempotency_key = models.CharField(max_length=128)
    request_hash = models.CharField(max_length=64)
    response_status = models.PositiveSmallIntegerField()
    response_body = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["token", "idempotency_key"],
                name="soccer_resultsubmission_token_key_uniq",
            )
        ]

    def __str__(self):
        return f"submission {self.idempotency_key!r} for token {self.token_id}"
