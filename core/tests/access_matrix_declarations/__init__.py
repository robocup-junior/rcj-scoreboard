"""The access matrix declarations: which caller each tournament and root route admits.

Every module of this package except ``vocabulary`` is a part: it declares the routes of one
area in any of the tables below, under the same name (``CAPABILITIES``, ``EXCEPTIONS``,
``PUBLIC``, ...). This package joins each table across the parts, so a new area adds its own
module and edits no shared list. A route a table names in two parts fails the import, and so
does a route in two of the tables that decide who passes (``_decided_once``).
"""

from __future__ import annotations

import importlib
import pkgutil
from typing import TYPE_CHECKING

# Re-exported: the matrix and its helpers import everything from this package.
from core.tests.access_matrix_declarations.general import HUB_SPORTS as HUB_SPORTS
from core.tests.access_matrix_declarations.general import VIEW_AS_TEAM_CAPS as VIEW_AS_TEAM_CAPS
from core.tests.access_matrix_declarations.vocabulary import G_API_TOKEN as G_API_TOKEN
from core.tests.access_matrix_declarations.vocabulary import G_BALLOT_BOX as G_BALLOT_BOX
from core.tests.access_matrix_declarations.vocabulary import G_DEBUG_MEDIA as G_DEBUG_MEDIA
from core.tests.access_matrix_declarations.vocabulary import G_DJANGO_ADMIN as G_DJANGO_ADMIN
from core.tests.access_matrix_declarations.vocabulary import G_JOIN_CODE as G_JOIN_CODE
from core.tests.access_matrix_declarations.vocabulary import G_LOGOUT as G_LOGOUT
from core.tests.access_matrix_declarations.vocabulary import G_PUBLIC as G_PUBLIC
from core.tests.access_matrix_declarations.vocabulary import G_REGION_ADMIN as G_REGION_ADMIN
from core.tests.access_matrix_declarations.vocabulary import G_REGION_PEOPLE as G_REGION_PEOPLE
from core.tests.access_matrix_declarations.vocabulary import G_REGION_PUBLIC as G_REGION_PUBLIC
from core.tests.access_matrix_declarations.vocabulary import (
    G_REQUEST_DECIDER as G_REQUEST_DECIDER,
)
from core.tests.access_matrix_declarations.vocabulary import G_SIGNED_IN as G_SIGNED_IN
from core.tests.access_matrix_declarations.vocabulary import G_SITE_ADMIN as G_SITE_ADMIN
from core.tests.access_matrix_declarations.vocabulary import RESCUE as RESCUE
from core.tests.access_matrix_declarations.vocabulary import SOCCER as SOCCER
from core.tests.access_matrix_declarations.vocabulary import Outcome as Outcome

if TYPE_CHECKING:
    from core.roles import Cap
    from core.tests.access_matrix_declarations.vocabulary import CapabilityRule, Rule
    from core.tests.access_matrix_helpers import Route

_PARTS = [
    importlib.import_module(f"{__name__}.{module.name}")
    for module in pkgutil.iter_modules(__path__)
    if module.name != "vocabulary"
]


def _joined(table: str, empty):
    """``table`` of every part that declares it, joined; a name in two parts is an error."""
    joined = empty
    for part in _PARTS:
        entries = getattr(part, table, empty)
        if twice := set(joined) & set(entries):
            raise ValueError(f"{part.__name__}: {table} names {sorted(twice)} in another part too")
        joined = {**joined, **entries} if isinstance(empty, dict) else joined | entries
    return joined


SOCCER_ONLY: frozenset[str] = _joined("SOCCER_ONLY", frozenset())
BLOCK_OWNER_ROUTES: frozenset[str] = _joined("BLOCK_OWNER_ROUTES", frozenset())
TEAM_PAGE_ROUTES: frozenset[str] = _joined("TEAM_PAGE_ROUTES", frozenset())
TEAM_PHOTO_ROUTES: frozenset[str] = _joined("TEAM_PHOTO_ROUTES", frozenset())
CAPABILITIES: dict[str, CapabilityRule] = _joined("CAPABILITIES", {})
PUBLIC: frozenset[str] = _joined("PUBLIC", frozenset())
MEMBERS: frozenset[str] = _joined("MEMBERS", frozenset())
QUERIES: dict[str, tuple[str, ...]] = _joined("QUERIES", {})
PUBLIC_POST: dict[str, Cap | tuple[Cap, str]] = _joined("PUBLIC_POST", {})
EMPTY_POST_404: frozenset[str] = _joined("EMPTY_POST_404", frozenset())
OBJECT_SPORT_404: dict[str, tuple[Cap, str]] = _joined("OBJECT_SPORT_404", {})
OBJECT_SPORT_404_ON_POST: frozenset[str] = _joined("OBJECT_SPORT_404_ON_POST", frozenset())
NEEDS_SCHEDULABLE_LEAGUE: frozenset[str] = _joined("NEEDS_SCHEDULABLE_LEAGUE", frozenset())
NEEDS_HUB_SPORT: frozenset[str] = _joined("NEEDS_HUB_SPORT", frozenset())
ANY_OF_CAPS: frozenset[str] = _joined("ANY_OF_CAPS", frozenset())
SCREEN_ROWS: frozenset[str] = _joined("SCREEN_ROWS", frozenset())
HOST_ONLY_403: frozenset[str] = _joined("HOST_ONLY_403", frozenset())
OBJECT_SPORT_403: dict[str, tuple[Cap, str | None]] = _joined("OBJECT_SPORT_403", {})
OBJECT_SPORT_403_ON_POST: dict[str, tuple[Cap, str | None]] = _joined(
    "OBJECT_SPORT_403_ON_POST", {}
)
TOKEN: frozenset[str] = _joined("TOKEN", frozenset())
PORTAL: frozenset[str] = _joined("PORTAL", frozenset())
PORTAL_RESCUE_ONLY: frozenset[str] = _joined("PORTAL_RESCUE_ONLY", frozenset())
EXCEPTIONS: dict[str, Rule] = _joined("EXCEPTIONS", {})
GLOBAL: dict[str, str] = _joined("GLOBAL", {})


def _decided_once(**tables) -> None:
    """Each tournament route sits in one table that decides who passes (``route_class`` reads
    them in this order); a route in two would follow the first and leave the other unchecked.
    The other tables only adjust an outcome and may combine with any of these."""
    decider: dict[str, str] = {}
    for table, names in tables.items():
        for name in names:
            if name in decider:
                raise ValueError(f"{name} is in both {decider[name]} and {table}: keep one")
            decider[name] = table


_decided_once(
    TOKEN=TOKEN,
    PORTAL=PORTAL,
    EXCEPTIONS=EXCEPTIONS,
    PUBLIC=PUBLIC,
    MEMBERS=MEMBERS,
    CAPABILITIES=CAPABILITIES,
)


def _global_kind(route: Route) -> str | None:
    if route.pattern.startswith("admin/"):
        return G_DJANGO_ADMIN
    if route.pattern.startswith("^media/"):
        return G_DEBUG_MEDIA
    return GLOBAL.get(route.name)
