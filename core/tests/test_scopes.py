import pytest
from django.test import RequestFactory

from core import scopes
from core.models import TournamentMembership
from core.tests.factories import TournamentFactory, TournamentMembershipFactory, UserFactory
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

# kind: (visible, editable, can_create_in_region)
MATRIX = {
    "superuser": (BOTH, BOTH, True),
    "region_admin": (BOTH, PRIV, True),
    "foreign_admin": (PUB, (), False),
    "host": (BOTH, PRIV, False),
    "scorer": (BOTH, (), False),
    "viewer": (PUB, (), False),
    "inactive_host": (PUB, (), False),
    "inactive_superuser": (PUB, (), False),
    "anon": (PUB, (), False),
    "none": (PUB, (), False),
}


def test_permission_matrix(public, private):
    by_name = {"public": public, "private": private}
    for kind, (visible, editable, can_create) in MATRIX.items():
        caller = make_caller(kind, private)
        assert set(scopes.tournaments_visible_to(caller)) == {by_name[n] for n in visible}, kind
        assert set(scopes.tournaments_editable_by(caller)) == {by_name[n] for n in editable}, kind
        assert scopes.can_create_tournament_in_region(caller, private.region) is can_create, kind


def test_unknown_principal_type_raises():
    for call in (
        scopes.tournaments_visible_to,
        scopes.tournaments_editable_by,
        lambda caller: scopes.can_create_tournament_in_region(caller, "global"),
    ):
        with pytest.raises(NotImplementedError, match="Unsupported principal"):
            call(object())


def test_a_read_request_keeps_the_callers_ids_and_a_write_reads_them_again(private):
    user = UserFactory()
    later = TournamentFactory(is_public=False)
    TournamentMembershipFactory(user=user, tournament=private, role=TournamentMembership.Role.HOST)
    get, post = RequestFactory().get("/"), RequestFactory().post("/")

    def seen(request=None):
        return set(scopes.tournaments_visible_to(user, request))

    assert seen(get) == seen(post) == seen() == {private}
    TournamentMembershipFactory(user=user, tournament=later, role=TournamentMembership.Role.HOST)
    assert seen(post) == seen() == {private, later}
    assert seen(get) == {private}, "a read keeps what it saw until the response ends"
    assert seen(RequestFactory().get("/")) == {private, later}
