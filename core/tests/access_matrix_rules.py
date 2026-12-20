"""The access matrix's reviewed route policy."""

from __future__ import annotations

from dataclasses import dataclass

from core.roles import Cap


@dataclass(frozen=True)
class CapabilityRule:
    """Reviewed route policy, independent of the view declaration being tested."""

    get: Cap
    scope: str | None = "league"  # URL/object league, a fixed sport, or tournament-wide
    post: Cap | None = None

    def cap(self, method: str) -> Cap:
        return self.get if method == "GET" else (self.post or self.get)
