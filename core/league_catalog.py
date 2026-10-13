"""The standard RoboCupJunior leagues a host can pick from instead of typing them in.

Only leagues whose ``app`` is in ``SELECTABLE_APPS`` can be picked; the
others are listed so hosts see what is coming, until their league app exists.
"""

from dataclasses import dataclass

SELECTABLE_APPS = frozenset({"soccer"})


@dataclass(frozen=True)
class CatalogLeague:
    name: str
    abbrev: str
    app: str

    @property
    def selectable(self) -> bool:
        return self.app in SELECTABLE_APPS


CATALOG: tuple[CatalogLeague, ...] = (
    CatalogLeague("Soccer Open", "OPEN", "soccer"),
    CatalogLeague("Soccer Lightweight", "LW", "soccer"),
    CatalogLeague("Soccer Entry", "ENTRY", "soccer"),
    CatalogLeague("Rescue Line", "LINE", "rescue"),
    CatalogLeague("Rescue Line Entry", "LINEE", "rescue"),
    CatalogLeague("Rescue Maze", "MAZE", "rescue"),
    CatalogLeague("Rescue Maze Entry", "MAZEE", "rescue"),
    CatalogLeague("Rescue Simulation", "SIM", "rescue"),
    CatalogLeague("OnStage", "ONSTAGE", "onstage"),
    CatalogLeague("OnStage Entry", "ONSTAGEE", "onstage"),
)
