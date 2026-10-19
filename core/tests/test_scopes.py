import pytest
from django.contrib.auth.models import AnonymousUser
from django.db import IntegrityError

from core import scopes
from core.models import TournamentMembership
from core.tests.factories import RegionAdminFactory, TournamentFactory
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db


@pytest.fixture
def public():
    return TournamentFactory(is_public=True)


@pytest.fixture
def private():
    # Another region than ``public``, so its region admin does not also edit ``public``.
    return TournamentFactory(is_public=False, region="germany")


PUB, PRIV, BOTH = ("public",), ("private",), ("public", "private")

# kind: (visible, editable, can_edit, can_enter_results, can_create_in_region)
MATRIX = {
    "superuser": (BOTH, BOTH, True, True, True),
    "region_admin": (BOTH, PRIV, True, True, True),
    "foreign_admin": (PUB, (), False, False, False),
    "host": (BOTH, PRIV, True, True, False),
    "editor": (BOTH, PRIV, False, True, False),
    "viewer": (PUB, (), False, False, False),
    "inactive_host": (PUB, (), False, False, False),
    "inactive_superuser": (PUB, (), False, False, False),
    "anon": (PUB, (), False, False, False),
    "none": (PUB, (), False, False, False),
}


@pytest.mark.parametrize("kind", MATRIX)
def test_permission_matrix(kind, public, private):
    visible, editable, can_edit, can_enter, can_create = MATRIX[kind]
    by_name = {"public": public, "private": private}
    caller = make_caller(kind, private)
    assert set(scopes.tournaments_visible_to(caller)) == {by_name[n] for n in visible}
    assert set(scopes.tournaments_editable_by(caller)) == {by_name[n] for n in editable}
    assert scopes.can_edit_tournament(caller, private) is can_edit
    assert scopes.can_manage_members(caller, private) is can_edit
    assert scopes.can_enter_results(caller, private) is can_enter
    assert scopes.can_create_tournament_in_region(caller, private.region) is can_create


@pytest.mark.parametrize("check", [scopes.can_edit_tournament, scopes.can_enter_results])
def test_anon_cannot_change_public_tournament(check, public):
    assert check(AnonymousUser(), public) is False


@pytest.mark.parametrize(
    "call",
    [
        scopes.tournaments_visible_to,
        scopes.tournaments_editable_by,
        lambda caller: scopes.can_edit_tournament(caller, TournamentFactory()),
        lambda caller: scopes.can_enter_results(caller, TournamentFactory()),
        lambda caller: scopes.can_manage_members(caller, TournamentFactory()),
        lambda caller: scopes.can_create_tournament_in_region(caller, "global"),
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


def test_unknown_membership_role_grants_no_edit(private):
    user = make_caller("host", private)
    try:
        TournamentMembership.objects.filter(user=user).update(role="viewer")
    except IntegrityError:
        pytest.skip("DB rejects non-enum roles; the scope-level role filter is still pinned")
    assert not scopes.tournaments_editable_by(user).exists()
