import pytest

from core.models import JoinLink
from core.people.service import referee_role
from core.setup import wizard
from core.setup.apply_template import apply_template
from core.tests.factories import (
    LeagueFactory,
    RoleFactory,
    VolunteerEventFactory,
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
        "maze": RoleFactory(tournament=tournament, league=rescue, name="Maze Judge"),
        "timekeeper": RoleFactory(tournament=tournament, league=soccer, name="Timekeeper"),
        "event": VolunteerEventFactory(tournament=tournament, name="RoboCup Bordeaux", year=2023),
    }


@pytest.fixture
def code(tournament):
    """An auto-approve link for the (private) ``tournament``: the old join code. It needs a role:
    a link without roles always waits for approval."""
    link = JoinLink.create_for(tournament, auto_approve=True, roles=[referee_role(tournament)])
    return link.code


@pytest.fixture
def started(tournament):
    """``tournament`` with a wizard, past its first step, as the create page leaves it."""
    apply_template(tournament)
    wizard.enable(tournament, steps={"basics": wizard.DONE})
    return tournament
