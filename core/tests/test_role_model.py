"""Task 2.1: a tournament role may carry one fixed permission set (``core.roles.ROLES``)."""

import pytest
from django.core.exceptions import ValidationError

from core.models import League
from core.tests.factories import (
    LeagueFactory,
    PersonFactory,
    RoleAssignmentFactory,
    RoleFactory,
    TournamentFactory,
)

pytestmark = pytest.mark.django_db


def test_permission_must_be_a_known_key():
    role = RoleFactory.build(
        tournament=TournamentFactory(), sport="rescue", permission="rescue.nope"
    )
    with pytest.raises(ValidationError) as err:
        role.full_clean()
    assert "permission" in err.value.message_dict

    role.permission = "rescue.judge"
    role.full_clean()


def test_permission_sport_must_match_role_sport():
    role = RoleFactory.build(
        tournament=TournamentFactory(), sport="soccer", permission="rescue.judge"
    )
    with pytest.raises(ValidationError) as err:
        role.full_clean()
    assert "permission" in err.value.message_dict


def test_league_forces_the_role_sport():
    league = LeagueFactory(league_type=League.Type.RESCUE)
    role = RoleFactory.build(tournament=league.tournament, league=league, sport="soccer")
    with pytest.raises(ValidationError) as err:
        role.full_clean()
    assert "sport" in err.value.message_dict

    role.sport = "rescue"
    role.full_clean()
    assert role.decided_by_sport == "rescue"


def test_referee_flag_only_on_soccer_roles():
    tournament = TournamentFactory()
    role = RoleFactory.build(tournament=tournament, sport="rescue", is_referee=True)
    with pytest.raises(ValidationError) as err:
        role.full_clean()
    assert "is_referee" in err.value.message_dict

    role.sport = "soccer"
    role.full_clean()


def test_a_general_role_is_decided_by_no_sport():
    assert RoleFactory.build(sport="").decided_by_sport == ""


def test_assignment_across_tournaments_is_invalid():
    assignment = RoleAssignmentFactory.build(
        person=PersonFactory(), role=RoleFactory(tournament=TournamentFactory())
    )
    with pytest.raises(ValidationError) as err:
        assignment.full_clean()
    assert "role" in err.value.message_dict

    RoleAssignmentFactory(person=assignment.person).full_clean()
