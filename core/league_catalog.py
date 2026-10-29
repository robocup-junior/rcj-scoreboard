"""The standard leagues a tournament knows by name (#379).

Only the four soccer leagues exist so far. A catalog league carries what the rest of the
app derives from "which league is this": the table type (1v1 or 2v2, for field sharing)
and the robot-inspection checklist. It deliberately carries NO league code: codes appear
in URLs and match codes, never change once set, and are still being decided (#379).

A league is matched to its catalog row by ``League.catalog_key`` first, then by name, so a
hand-made league called "Soccer Entry Lightweight" is still recognised. Retired names
(Lightweight, Open) live in ``aliases``. Matching is case-insensitive and exact.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CatalogLeague:
    key: str  # stored on League.catalog_key
    name: str
    league_type: str  # a League.Type value
    table_type: str = ""  # "1v1" / "2v2" (soccer)
    inspection_category: str = ""  # a LeagueInspectionProfile.Category value
    robots_per_team: int | None = None
    aliases: tuple[str, ...] = ()  # retired names that are still recognised


SOCCER_LEAGUES = (
    CatalogLeague(
        key="soccer_infrared",
        name="Soccer Infrared",
        league_type="soccer",
        table_type="2v2",
        inspection_category="infrared",
        robots_per_team=2,
        aliases=("Soccer Lightweight", "Lightweight"),
    ),
    CatalogLeague(
        key="soccer_vision",
        name="Soccer Vision",
        league_type="soccer",
        table_type="2v2",
        inspection_category="vision",
        robots_per_team=2,
        aliases=("Soccer Open", "Open"),
    ),
    CatalogLeague(
        key="soccer_entry_standard_kit",
        name="Soccer Entry Standard Kit",
        league_type="soccer",
        table_type="1v1",
        inspection_category="entry_sk",
        robots_per_team=1,
        aliases=("Soccer 1v1 Entry Standard Kit", "Entry Standard Kit", "1:1 Standard Kit"),
    ),
    CatalogLeague(
        key="soccer_entry_infrared",
        name="Soccer Entry Infrared",
        league_type="soccer",
        table_type="1v1",
        inspection_category="entry_ir",
        robots_per_team=1,
        aliases=(
            "Soccer Entry Lightweight",
            "Soccer 1v1 Entry Lightweight",
            "Entry Lightweight",
            "1:1 Lightweight",
        ),
    ),
)

CATALOG = SOCCER_LEAGUES
BY_KEY = {entry.key: entry for entry in CATALOG}


def _fold(name: str) -> str:
    return " ".join((name or "").split()).casefold()


_BY_NAME = {_fold(n): entry for entry in CATALOG for n in (entry.name, *entry.aliases)}


def catalog_entry_by_name(name: str, league_type: str | None = None) -> CatalogLeague | None:
    """The row whose name or retired name is ``name`` (case-insensitive, exact)."""
    entry = _BY_NAME.get(_fold(name))
    if entry is not None and league_type is not None and entry.league_type != league_type:
        return None
    return entry


def catalog_entry_for(league) -> CatalogLeague | None:
    """The catalog row of ``league``: by its key, else by its name or a retired name."""
    entry = BY_KEY.get(league.catalog_key) if league.catalog_key else None
    return entry or catalog_entry_by_name(league.name, league.league_type)


def is_retired_name(name: str) -> bool:
    """True when ``name`` is a retired alias rather than the catalog name itself."""
    entry = _BY_NAME.get(_fold(name))
    return entry is not None and _fold(name) != _fold(entry.name)


def table_type_for(league) -> str | None:
    """The league's catalog table type, or ``None`` when it has none."""
    entry = catalog_entry_for(league)
    return (entry.table_type or None) if entry else None
