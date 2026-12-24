"""The leagues a regional committee seats a representative for.

The Federation's procedure for regional committees (v1.2, "Accreditation") asks for one
representative per Junior league (Soccer, Rescue, OnStage) and at least one per Major league the
region takes part in. Junior teams exist on this site; the Major leagues are trunks only: a name
a seat can point at, with no tournament behind it yet.
"""

from dataclasses import dataclass

JUNIOR = "junior"
MAJOR = "major"
BRANCH_NAMES = {JUNIOR: "Junior", MAJOR: "Major"}
BRANCH_CHOICES = tuple(BRANCH_NAMES.items())


@dataclass(frozen=True)
class RegionalLeague:
    key: str
    name: str
    branch: str
    group: str


_JUNIOR = (
    RegionalLeague("junior-soccer", "Soccer", JUNIOR, "RoboCupJunior"),
    RegionalLeague("junior-rescue", "Rescue", JUNIOR, "RoboCupJunior"),
    RegionalLeague("junior-onstage", "OnStage", JUNIOR, "RoboCupJunior"),
)

# The Major leagues as robocup.org lists them (read 24 Dec 2026).
_MAJOR = (
    RegionalLeague("major-soccer-humanoid", "Humanoid", MAJOR, "RoboCupSoccer"),
    RegionalLeague("major-soccer-spl", "Standard Platform", MAJOR, "RoboCupSoccer"),
    RegionalLeague("major-soccer-msl", "Middle Size", MAJOR, "RoboCupSoccer"),
    RegionalLeague("major-soccer-ssl", "Small Size", MAJOR, "RoboCupSoccer"),
    RegionalLeague("major-soccer-sim", "Simulation", MAJOR, "RoboCupSoccer"),
    RegionalLeague("major-rescue-robot", "Robot", MAJOR, "RoboCupRescue"),
    RegionalLeague("major-rescue-sim", "Simulation", MAJOR, "RoboCupRescue"),
    RegionalLeague("major-home-opl", "Open Platform", MAJOR, "RoboCup@Home"),
    RegionalLeague("major-home-dspl", "Domestic Standard Platform", MAJOR, "RoboCup@Home"),
    RegionalLeague("major-home-sspl", "Social Standard Platform", MAJOR, "RoboCup@Home"),
    RegionalLeague("major-industrial-work", "@Work", MAJOR, "RoboCupIndustrial"),
    RegionalLeague("major-industrial-logistics", "Logistics", MAJOR, "RoboCupIndustrial"),
    RegionalLeague("major-industrial-smart", "Smart Manufacturing", MAJOR, "RoboCupIndustrial"),
)

LEAGUES = _JUNIOR + _MAJOR
BY_KEY = {league.key: league for league in LEAGUES}
JUNIOR_LEAGUES = _JUNIOR
MAJOR_LEAGUES = _MAJOR


def league_name(key: str) -> str:
    """ "Junior Soccer", "RoboCup@Home Open Platform"; the key itself when it is not known."""
    league = BY_KEY.get(key)
    if league is None:
        return key
    if league.branch == JUNIOR:
        return f"Junior {league.name}"
    return f"{league.group} {league.name}"


def choices(leagues=LEAGUES):
    """Choices grouped by the league's family, for a pick list."""
    groups: dict[str, list[tuple[str, str]]] = {}
    for league in leagues:
        groups.setdefault(league.group, []).append((league.key, league.name))
    return [(group, items) for group, items in groups.items()]


def branch_of(key: str) -> str:
    league = BY_KEY.get(key)
    return league.branch if league else JUNIOR
