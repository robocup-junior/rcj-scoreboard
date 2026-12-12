"""Helpers shared between tests, moved out of ``test_audience``."""

import pytest

from core.tests.factories import (
    LeagueFactory,
    PersonFactory,
    RoleAssignmentFactory,
    RoleFactory,
    TeamFactory,
    UserFactory,
)
from soccer.tests.factories import RefereeFactory, RefereeLeagueEligibilityFactory
from tests.helpers import give_permission


@pytest.fixture
def world(tournament):
    se = LeagueFactory(
        tournament=tournament, league_type="soccer", abbrev="SE", name="Soccer Entry"
    )
    sl = LeagueFactory(
        tournament=tournament, league_type="soccer", abbrev="SL", name="Soccer Lightweight"
    )
    rl = LeagueFactory(tournament=tournament, league_type="rescue", abbrev="RL", name="Rescue Line")
    teams = {
        "se": [TeamFactory(league=se, name=f"SE{i}") for i in range(2)],
        "sl": [TeamFactory(league=sl)],
        "rl": [TeamFactory(league=rl)],
    }
    teams["se"][0].contacts.create(email="mentor@a.test", kind="mentor")
    teams["se"][0].contacts.create(email="member@a.test", kind="member")
    teams["se"][1].contacts.create(email="mentor2@a.test", kind="mentor")
    teams["rl"][0].contacts.create(email="rescue@a.test", kind="mentor")
    anna = RefereeFactory(tournament=tournament)
    RefereeLeagueEligibilityFactory(referee=anna, league=se)
    RefereeLeagueEligibilityFactory(referee=anna, league=sl)
    jonas = RefereeFactory(tournament=tournament)
    RefereeLeagueEligibilityFactory(referee=jonas, league=sl)
    lena = PersonFactory(tournament=tournament)
    RoleAssignmentFactory(person=lena, role=RoleFactory(tournament=tournament, league=se))
    general = PersonFactory(tournament=tournament)
    RoleAssignmentFactory(person=general, role=RoleFactory(tournament=tournament, league=None))
    grant = give_permission(UserFactory(), tournament, "soccer.committee").person
    return {
        "se": se,
        "sl": sl,
        "rl": rl,
        "teams": teams,
        "anna": anna,
        "jonas": jonas,
        "lena": lena,
        "general": general,
        "grant": grant,
    }
