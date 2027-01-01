"""What the access matrix parts declare with: the outcomes, the rule types, the gates of
root-mounted routes. Not a part: it declares no route."""

from __future__ import annotations

import enum
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from core.people.approval_models import ApprovalMode
from core.roles import Cap, Sport

if TYPE_CHECKING:
    from core.tests.access_matrix_helpers import Caller, World

SOCCER, RESCUE, ONSTAGE = Sport.SOCCER.value, Sport.RESCUE.value, Sport.ONSTAGE.value


class Outcome(enum.Enum):
    ALLOW = "allowed (not 403 / 404 / login redirect)"
    FORBIDDEN = "403"
    NOT_FOUND = "404"
    LOGIN = "redirect to the login page"


@dataclass(frozen=True)
class CapabilityRule:
    """Reviewed route policy, independent of the view declaration being tested."""

    get: Cap
    scope: str | None = "league"  # URL/object league, a fixed sport, or tournament-wide
    post: Cap | None = None

    def cap(self, method: str) -> Cap:
        return self.get if method == "GET" else (self.post or self.get)


@dataclass(frozen=True)
class Rule:
    """Who gets past a view whose gate is not a plain ``required_caps``."""

    allows: Callable[[Caller, World], bool]
    why: str
    denied: Outcome = Outcome.FORBIDDEN
    get_only: bool = False  # the gate sits in get(); there is no post(), so POST answers 405
    # Past the gate the view refuses a caller not assigned to the object (the world assigns
    # nobody): every method the view handles is a 403, the others a 405.
    assigned_only: bool = False
    # One name, a gate per sport of the league it is run in; ``allows`` is then unused.
    by_sport: dict[str, Callable[[Caller, World], bool]] | None = None


def holds(caller, cap, sport):
    return cap in caller.caps(sport)


def junior_exec(caller, world):
    """A junior execs group counts only in international mode (``core.people.role_edit``)."""
    return caller.junior_exec and world.tournament.approval_mode == ApprovalMode.INTERNATIONAL


# Root-mounted routes: name -> how they are gated.
G_PUBLIC = "public"  # no gate
G_LOGOUT = "logout"  # POST signs out and goes to the login page; GET is a 405
G_SIGNED_IN = "signed in"  # any account; a visitor goes to the login page
G_REGION_ADMIN = "region admin"  # admin of some region, or a site admin
G_SITE_ADMIN = "site admin"  # superuser
G_DJANGO_ADMIN = "django admin"  # is_staff, framework-owned
G_API_TOKEN = "api token"  # Authorization: Bearer, never the session
G_DEBUG_MEDIA = "debug media"  # only mounted under DEBUG
# 404 unless the caller may decide that request; the world holds none, so signed-in is 404.
# The decide flow is tested in test_organizer_request_views.py.
G_REQUEST_DECIDER = "request decider"
# /join/<code>/ with the world's code: the form for any signed-in caller (a visitor signs in first).
G_JOIN_CODE = "join code"
# Regions (regional/). The world holds none, so these say what a caller outside every region
# meets; the circles inside a region are tested in regional/tests/test_access.py.
# open to everybody unless the region was declined; here (no region) a 404 for everybody
G_REGION_PUBLIC = "region public"
G_REGION_PEOPLE = "region people"  # a visitor goes to the login page; signed in, a 404
# Looks at nobody's account: a 404 for an unknown election, in the one method the route takes.
G_BALLOT_BOX = "ballot box"
