"""The standard RoboCupJunior leagues a tournament knows by name: one catalog (#221, #379).

A catalog league carries what the rest of the app derives from "which league is this": the
suggested league code the picker creates it with, the table type (1v1 or 2v2, for field
sharing) and the robot-inspection category that picks its checklist. The league picker
(``/t/<slug>/leagues/select/``) creates a league from a row, and the inspection setup, the
tables and the retired-name rename command read the same rows.

Only leagues whose type is in ``SELECTABLE_TYPES`` can be picked; the other rows (OnStage) are
listed so hosts see what is coming, until their league app can be set up from the catalog.

The league codes are PLACEHOLDERS for the soccer rows (``SIR``, ``SV``, ``SESK``, ``SEIR``) and
the Rescue rows (``RL``, ``RLE``, ``RM``, ``RME``, ``RSIM``): codes are part of URLs and match
codes and never change once a league has one, and the agreed codes are still being decided
(#379, #308; the Rescue people confirm theirs). Change them here before they ship; nothing else
refers to them.

A Rescue row carries its ``subleague``. Ticking it creates the league exactly as Add league does
(``rescue.league_provisioning``); there is no Rescue-specific setup in the wizard.

A league is matched to its catalog row by ``League.catalog_key`` first, then by name, so a
hand-made league called "Soccer Entry Lightweight" is still recognised. Retired names
(Lightweight, Open) live in ``aliases``. Matching is case-insensitive and exact.
"""

from __future__ import annotations

from dataclasses import dataclass

#: League types a host can create from the catalog today.
SELECTABLE_TYPES = frozenset({"soccer", "rescue"})


@dataclass(frozen=True)
class CatalogLeague:
    key: str  # stored on League.catalog_key
    name: str
    abbrev: str  # the league code a new league gets
    league_type: str  # a League.Type value
    table_type: str = ""  # "1v1" / "2v2" (soccer)
    inspection_category: str = ""  # a LeagueInspection.Category value
    robots_per_team: int | None = None
    #: Goals credited for a bye (soccer): a standard league's 10:0, a SuperTeam league's 3:0.
    #: The points of a bye are the win points.
    bye_home_goals: int = 10
    #: Goals credited to the other team when a match is forfeited (soccer): 10 in a standard
    #: league, 3 in a SuperTeam league. ``None``: no fixed score, the organizer types the goals.
    forfeit_goals: int | None = None
    aliases: tuple[str, ...] = ()  # retired names that are still recognised
    subleague: str = ""  # a RescueLeagueConfig.Subleague value (rescue)
    # Names hosts and events use for the same league. Shown on the picker only: they are not
    # matched against league names (``aliases`` are), so nothing is ever renamed because of them.
    also_called: tuple[str, ...] = ()

    @property
    def selectable(self) -> bool:
        return self.league_type in SELECTABLE_TYPES


SOCCER_LEAGUES = (
    CatalogLeague(
        key="soccer_infrared",
        name="Soccer Infrared",
        abbrev="SIR",
        league_type="soccer",
        table_type="2v2",
        inspection_category="infrared",
        robots_per_team=2,
        forfeit_goals=10,
        aliases=("Soccer Lightweight", "Lightweight"),
        also_called=("2vs2 Lightweight", "2vs2 Infrared"),
    ),
    CatalogLeague(
        key="soccer_vision",
        name="Soccer Vision",
        abbrev="SV",
        league_type="soccer",
        table_type="2v2",
        inspection_category="vision",
        robots_per_team=2,
        forfeit_goals=10,
        aliases=("Soccer Open", "Open"),
        also_called=("2vs2 Open",),
    ),
    CatalogLeague(
        key="soccer_entry_standard_kit",
        name="Soccer Entry Standard Kit",
        abbrev="SESK",
        league_type="soccer",
        table_type="1v1",
        inspection_category="entry_sk",
        robots_per_team=1,
        forfeit_goals=10,
        aliases=("Soccer 1v1 Entry Standard Kit", "Entry Standard Kit", "1:1 Standard Kit"),
        also_called=("1vs1 Standard Kit",),
    ),
    CatalogLeague(
        key="soccer_entry_infrared",
        name="Soccer Entry Infrared",
        abbrev="SEIR",
        league_type="soccer",
        table_type="1v1",
        inspection_category="entry_ir",
        robots_per_team=1,
        forfeit_goals=10,
        aliases=(
            "Soccer Entry Lightweight",
            "Soccer 1v1 Entry Lightweight",
            "Entry Lightweight",
            "1:1 Lightweight",
        ),
        also_called=("1vs1 Lightweight", "1vs1 Infrared"),
    ),
    # SuperTeam (CONCEPT3-4 a, MISC-1 a): soccer leagues like the others, except that a bye and a
    # forfeit are 3:0 wins (still the win points). Vision and Infrared run side by side, each with its own teams
    # and table. The Vision row keeps the key of the former single SuperTeam row, which existing
    # leagues store. The codes are placeholders, like the others.
    CatalogLeague(
        key="soccer_superteam",
        name="Soccer SuperTeam Vision",
        abbrev="SSTV",
        league_type="soccer",
        bye_home_goals=3,
        forfeit_goals=3,
        aliases=("Soccer SuperTeam",),
        also_called=("SuperTeam Vision",),
    ),
    CatalogLeague(
        key="soccer_superteam_infrared",
        name="Soccer SuperTeam Infrared",
        abbrev="SSTIR",
        league_type="soccer",
        bye_home_goals=3,
        forfeit_goals=3,
        also_called=("SuperTeam Infrared",),
    ),
)

RESCUE_LEAGUES = (
    CatalogLeague(
        "rescue_line",
        "Rescue Line",
        "RL",
        "rescue",
        inspection_category="rescue_line",
        subleague="line",
    ),
    CatalogLeague(
        "rescue_line_entry",
        "Rescue Line Entry",
        "RLE",
        "rescue",
        inspection_category="rescue_line",
        subleague="line_entry",
    ),
    CatalogLeague(
        "rescue_maze",
        "Rescue Maze",
        "RM",
        "rescue",
        inspection_category="rescue_maze",
        subleague="maze",
    ),
    CatalogLeague(
        "rescue_maze_entry",
        "Rescue Maze Entry",
        "RME",
        "rescue",
        inspection_category="rescue_maze",
        subleague="maze_entry",
    ),
    CatalogLeague(
        "rescue_simulation",
        "Rescue Simulation",
        "RSIM",
        "rescue",
        inspection_category="rescue_simulation",
        subleague="simulation",
    ),
)

#: Listed on the picker but not yet creatable from it.
OTHER_LEAGUES = (
    CatalogLeague("onstage", "OnStage", "ONSTAGE", "onstage"),
    CatalogLeague("onstage_entry", "OnStage Entry", "ONSTAGEE", "onstage"),
)

CATALOG = SOCCER_LEAGUES + RESCUE_LEAGUES + OTHER_LEAGUES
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
