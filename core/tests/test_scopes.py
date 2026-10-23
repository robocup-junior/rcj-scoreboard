import pytest

from core import scopes
from core.tests.factories import RegionAdminFactory, RegionFactory, TournamentFactory
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db


@pytest.fixture
def public():
    return TournamentFactory(is_public=True)


@pytest.fixture
def private():
    return TournamentFactory(is_public=False)


PUB, PRIV, BOTH = ("public",), ("private",), ("public", "private")

# kind: (visible, editable, can_create_in_region)
MATRIX = {
    "superuser": (BOTH, BOTH, True),
    "region_admin": (BOTH, PRIV, True),
    "foreign_admin": (BOTH, (), False),
    "host": (BOTH, PRIV, False),
    "scorer": (BOTH, (), False),
    "viewer": (BOTH, (), False),
    "inactive_host": (PUB, (), False),
    "inactive_superuser": (PUB, (), False),
    "anon": (PUB, (), False),
    "none": (PUB, (), False),
}


@pytest.mark.parametrize("kind", MATRIX)
def test_permission_matrix(kind, public, private):
    visible, editable, can_create = MATRIX[kind]
    by_name = {"public": public, "private": private}
    caller = make_caller(kind, private)
    assert set(scopes.tournaments_visible_to(caller)) == {by_name[n] for n in visible}
    assert set(scopes.tournaments_editable_by(caller)) == {by_name[n] for n in editable}

    assert scopes.can_create_tournament_in_region(caller, private.region) is can_create


@pytest.mark.parametrize(
    "call",
    [
        scopes.tournaments_visible_to,
        scopes.tournaments_editable_by,
        lambda caller: scopes.can_create_tournament_in_region(caller, RegionFactory()),
    ],
)
def test_unknown_principal_type_raises(call):
    with pytest.raises(NotImplementedError, match="Unsupported principal"):
        call(object())


@pytest.mark.parametrize("scope", [scopes.tournaments_visible_to, scopes.tournaments_editable_by])
def test_region_admin_who_is_also_member_sees_tournament_once(scope, private):
    user = make_caller("host", private)
    RegionAdminFactory(user=user, region=private.region)
    assert list(scope(user)) == [private]
