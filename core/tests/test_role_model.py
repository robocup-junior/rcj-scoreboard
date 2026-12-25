"""Task 2.1: a tournament role may carry one fixed permission set (``core.roles.ROLES``)."""

import pytest
from django.core.exceptions import ValidationError

from core.models import League
from core.tests.factories import (
    LeagueFactory,
    RoleFactory,
    TournamentFactory,
)
from tests.facets import scenario

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    "wrong, field, right",
    [
        (
            {"sport": "rescue", "permission": "rescue.nope"},
            "permission",
            {"permission": "rescue.judge"},
        ),
        ({"sport": "soccer", "permission": "rescue.judge"}, "permission", {"sport": "rescue"}),
        ({"sport": "rescue", "is_referee": True}, "is_referee", {"sport": "soccer"}),
    ],
    ids=["an unknown permission", "a permission of another sport", "a referee outside soccer"],
)
def facet_a_permission_and_the_referee_flag_must_fit_the_roles_sport(wrong, field, right):
    tournament = TournamentFactory()
    with pytest.raises(ValidationError) as err:
        RoleFactory.build(tournament=tournament, **wrong).full_clean()
    assert field in err.value.message_dict

    RoleFactory.build(tournament=tournament, **{**wrong, **right}).full_clean()


def facet_league_forces_the_role_sport():
    league = LeagueFactory(league_type=League.Type.RESCUE)
    role = RoleFactory.build(tournament=league.tournament, league=league, sport="soccer")
    with pytest.raises(ValidationError) as err:
        role.full_clean()
    assert "sport" in err.value.message_dict

    role.sport = "rescue"
    role.full_clean()
    assert role.decided_by_sport == "rescue"


def facet_a_general_role_is_decided_by_no_sport():
    assert RoleFactory.build(sport="").decided_by_sport == ""


test_a_role_validates_its_permission_sport_and_tournament = scenario()
