"""Unit tests for core.scopes — one module per scope function."""

import pytest
from django.contrib.auth.models import AnonymousUser

from core import scopes
from core.tests.factories import (
    RegionAdminFactory,
    RegionFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def public():
    return TournamentFactory(is_public=True)


@pytest.fixture
def private():
    return TournamentFactory(is_public=False)


def _ids(qs):
    return set(qs.values_list("pk", flat=True))


# ---------------------------------------------------------------------------
# tournaments_visible_to
# ---------------------------------------------------------------------------


class TestTournamentsVisibleTo:
    def test_site_admin_sees_all(self, public, private):
        admin = UserFactory(is_superuser=True, is_staff=True)
        assert _ids(scopes.tournaments_visible_to(admin)) == {public.pk, private.pk}

    def test_region_admin_sees_own_region_plus_public(self, public, private):
        user = UserFactory()
        RegionAdminFactory(user=user, region=private.region)
        assert _ids(scopes.tournaments_visible_to(user)) == {public.pk, private.pk}

    def test_region_admin_other_region_sees_only_public(self, public, private):
        user = UserFactory()
        RegionAdminFactory(user=user, region=RegionFactory())
        assert _ids(scopes.tournaments_visible_to(user)) == {public.pk}

    def test_host_sees_own_tournament_plus_public(self, public, private):
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=private, role="host")
        assert _ids(scopes.tournaments_visible_to(user)) == {public.pk, private.pk}

    def test_editor_sees_own_tournament_plus_public(self, public, private):
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=private, role="editor")
        assert _ids(scopes.tournaments_visible_to(user)) == {public.pk, private.pk}

    def test_anon_sees_only_public(self, public, private):
        assert _ids(scopes.tournaments_visible_to(AnonymousUser())) == {public.pk}

    def test_none_treated_as_anon(self, public, private):
        assert _ids(scopes.tournaments_visible_to(None)) == {public.pk}

    def test_inactive_user_treated_as_anon(self, public, private):
        user = UserFactory(is_active=False)
        TournamentMembershipFactory(user=user, tournament=private, role="host")
        assert _ids(scopes.tournaments_visible_to(user)) == {public.pk}

    def test_unknown_caller_raises_not_implemented(self, public):
        class FakeToken:
            pass

        with pytest.raises(NotImplementedError, match="#32"):
            scopes.tournaments_visible_to(FakeToken())

    def test_region_admin_and_member_of_same_tournament_appears_once(self, private):
        user = UserFactory()
        RegionAdminFactory(user=user, region=private.region)
        TournamentMembershipFactory(user=user, tournament=private, role="host")
        qs = scopes.tournaments_visible_to(user)
        assert qs.count() == 1
        assert qs.get().pk == private.pk


# ---------------------------------------------------------------------------
# tournaments_editable_by
# ---------------------------------------------------------------------------


class TestTournamentsEditableBy:
    def test_site_admin_edits_all(self, public, private):
        admin = UserFactory(is_superuser=True, is_staff=True)
        assert _ids(scopes.tournaments_editable_by(admin)) == {public.pk, private.pk}

    def test_region_admin_edits_own_region_only(self, public, private):
        user = UserFactory()
        RegionAdminFactory(user=user, region=private.region)
        assert _ids(scopes.tournaments_editable_by(user)) == {private.pk}

    def test_region_admin_other_region_edits_nothing(self, public, private):
        user = UserFactory()
        RegionAdminFactory(user=user, region=RegionFactory())
        assert _ids(scopes.tournaments_editable_by(user)) == set()

    def test_host_edits_own_tournament(self, public, private):
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=private, role="host")
        assert _ids(scopes.tournaments_editable_by(user)) == {private.pk}

    def test_editor_edits_own_tournament(self, public, private):
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=private, role="editor")
        assert _ids(scopes.tournaments_editable_by(user)) == {private.pk}

    def test_anon_edits_nothing(self, public, private):
        assert _ids(scopes.tournaments_editable_by(AnonymousUser())) == set()

    def test_none_treated_as_anon(self, public, private):
        assert _ids(scopes.tournaments_editable_by(None)) == set()

    def test_inactive_user_treated_as_anon(self, public, private):
        user = UserFactory(is_active=False)
        TournamentMembershipFactory(user=user, tournament=private, role="host")
        assert _ids(scopes.tournaments_editable_by(user)) == set()

    def test_unknown_caller_raises_not_implemented(self, public):
        class FakeToken:
            pass

        with pytest.raises(NotImplementedError, match="#32"):
            scopes.tournaments_editable_by(FakeToken())

    def test_region_admin_and_member_of_same_tournament_appears_once(self, private):
        user = UserFactory()
        RegionAdminFactory(user=user, region=private.region)
        TournamentMembershipFactory(user=user, tournament=private, role="host")
        qs = scopes.tournaments_editable_by(user)
        assert qs.count() == 1
        assert qs.get().pk == private.pk
