import pytest

from core.tests.factories import (
    LeagueFactory,
    VolunteerEventFactory,
    VolunteerRoleFactory,
)


@pytest.fixture
def vocabulary(tournament):
    """What the host configured for volunteers: two leagues, a role in each, one past event."""
    rescue = LeagueFactory(
        tournament=tournament, name="Rescue", abbrev="RES", order=1, league_type="rescue"
    )
    soccer = LeagueFactory(tournament=tournament, name="Soccer", abbrev="SOC", order=2)
    return {
        "rescue": rescue,
        "soccer": soccer,
        "maze": VolunteerRoleFactory(tournament=tournament, league=rescue, name="Maze Judge"),
        "timekeeper": VolunteerRoleFactory(tournament=tournament, league=soccer, name="Timekeeper"),
        "event": VolunteerEventFactory(tournament=tournament, name="RoboCup Bordeaux", year=2023),
    }
