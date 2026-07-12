"""Unit tests for core.scopes — one module per scope function."""

import pytest
from django.contrib.auth.models import AnonymousUser

from core import scopes
from core.models import TournamentMembership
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

    def test_future_viewer_role_would_not_grant_edit(self, private):
        """Guard against the 'every membership role edits' latent bug.

        If a future migration adds a non-editing role to the enum, the
        scope function must exclude memberships with that role. Simulate
        by flipping an existing membership's role to a non-enum value
        via ``update()`` (bypassing model-level validation). If the DB
        CHECK constraint rejects the raw value on the active backend,
        skip — the portable regression guard is the explicit
        ``role__in=[HOST, EDITOR]`` filter in the scope function itself.
        """
        from django.db import IntegrityError

        user = UserFactory()
        m = TournamentMembershipFactory(user=user, tournament=private, role="host")
        try:
            TournamentMembership.objects.filter(pk=m.pk).update(role="viewer")
        except IntegrityError:
            pytest.skip("DB rejects non-enum role; scope-layer filter still enforced")
        assert _ids(scopes.tournaments_editable_by(user)) == set()


# ---------------------------------------------------------------------------
# can_edit_tournament  (site / region / host — NOT editor)
# ---------------------------------------------------------------------------


class TestCanEditTournament:
    def test_site_admin_yes(self, private):
        assert (
            scopes.can_edit_tournament(UserFactory(is_superuser=True, is_staff=True), private)
            is True
        )

    def test_region_admin_yes(self, private):
        user = UserFactory()
        RegionAdminFactory(user=user, region=private.region)
        assert scopes.can_edit_tournament(user, private) is True

    def test_region_admin_other_region_no(self, private):
        user = UserFactory()
        RegionAdminFactory(user=user, region=RegionFactory())
        assert scopes.can_edit_tournament(user, private) is False

    def test_host_yes(self, private):
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=private, role="host")
        assert scopes.can_edit_tournament(user, private) is True

    def test_editor_no(self, private):
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=private, role="editor")
        assert scopes.can_edit_tournament(user, private) is False

    def test_anon_public_no(self, public):
        assert scopes.can_edit_tournament(AnonymousUser(), public) is False

    def test_anon_private_no(self, private):
        assert scopes.can_edit_tournament(AnonymousUser(), private) is False

    def test_inactive_user_no(self, private):
        user = UserFactory(is_active=False)
        TournamentMembershipFactory(user=user, tournament=private, role="host")
        assert scopes.can_edit_tournament(user, private) is False

    def test_unknown_caller_raises_not_implemented(self, private):
        class FakeToken:
            pass

        with pytest.raises(NotImplementedError, match="#32"):
            scopes.can_edit_tournament(FakeToken(), private)


# ---------------------------------------------------------------------------
# can_enter_results  (site / region / host / editor)
# ---------------------------------------------------------------------------


class TestCanEnterResults:
    def test_site_admin_yes(self, private):
        assert (
            scopes.can_enter_results(UserFactory(is_superuser=True, is_staff=True), private) is True
        )

    def test_region_admin_yes(self, private):
        user = UserFactory()
        RegionAdminFactory(user=user, region=private.region)
        assert scopes.can_enter_results(user, private) is True

    def test_host_yes(self, private):
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=private, role="host")
        assert scopes.can_enter_results(user, private) is True

    def test_editor_yes(self, private):
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=private, role="editor")
        assert scopes.can_enter_results(user, private) is True

    def test_non_member_no(self, private):
        assert scopes.can_enter_results(UserFactory(), private) is False

    def test_anon_public_no(self, public):
        assert scopes.can_enter_results(AnonymousUser(), public) is False

    def test_anon_private_no(self, private):
        assert scopes.can_enter_results(AnonymousUser(), private) is False

    def test_inactive_user_no(self, private):
        user = UserFactory(is_active=False)
        TournamentMembershipFactory(user=user, tournament=private, role="host")
        assert scopes.can_enter_results(user, private) is False


# ---------------------------------------------------------------------------
# can_manage_members  (aliases can_edit_tournament in v1 — spec §10.3 lists
# the two rights as independent rows, so we keep the callable but test it
# as an alias rather than duplicating can_edit_tournament's full matrix)
# ---------------------------------------------------------------------------


class TestCanManageMembers:
    def test_host_yes(self, private):
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=private, role="host")
        assert scopes.can_manage_members(user, private) is True

    def test_editor_no(self, private):
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=private, role="editor")
        assert scopes.can_manage_members(user, private) is False

    def test_matches_can_edit_tournament_across_roles(self, private):
        """While the functions are aliases, every caller kind must agree.

        If someone ever stops delegating (deliberately or by accident), this
        test fails loudly for the branch that drifted — stronger than a
        "both return True for a host" test could.
        """
        region = private.region

        site_admin = UserFactory(is_superuser=True, is_staff=True)
        region_admin = UserFactory()
        RegionAdminFactory(user=region_admin, region=region)
        foreign_admin = UserFactory()
        RegionAdminFactory(user=foreign_admin, region=RegionFactory())
        host = UserFactory()
        TournamentMembershipFactory(user=host, tournament=private, role="host")
        editor = UserFactory()
        TournamentMembershipFactory(user=editor, tournament=private, role="editor")
        non_member = UserFactory()
        inactive_host = UserFactory(is_active=False)
        TournamentMembershipFactory(user=inactive_host, tournament=private, role="host")

        callers = [
            site_admin,
            region_admin,
            foreign_admin,
            host,
            editor,
            non_member,
            inactive_host,
            AnonymousUser(),
        ]
        for caller in callers:
            assert scopes.can_manage_members(caller, private) == scopes.can_edit_tournament(
                caller, private
            ), f"alias drift for caller={caller!r}"

    def test_unknown_caller_raises_not_implemented(self, private):
        class FakeToken:
            pass

        with pytest.raises(NotImplementedError, match="#32"):
            scopes.can_manage_members(FakeToken(), private)


# ---------------------------------------------------------------------------
# can_create_tournament_in_region  (site / region admin of that region)
# ---------------------------------------------------------------------------


class TestCanCreateTournamentInRegion:
    def test_site_admin_yes(self):
        admin = UserFactory(is_superuser=True, is_staff=True)
        region = RegionFactory()
        assert scopes.can_create_tournament_in_region(admin, region) is True

    def test_region_admin_of_that_region_yes(self):
        user = UserFactory()
        region = RegionFactory()
        RegionAdminFactory(user=user, region=region)
        assert scopes.can_create_tournament_in_region(user, region) is True

    def test_region_admin_of_other_region_no(self):
        user = UserFactory()
        region = RegionFactory()
        other = RegionFactory()
        RegionAdminFactory(user=user, region=other)
        assert scopes.can_create_tournament_in_region(user, region) is False

    def test_anon_no(self):
        region = RegionFactory()
        assert scopes.can_create_tournament_in_region(AnonymousUser(), region) is False

    def test_inactive_user_no(self):
        region = RegionFactory()
        user = UserFactory(is_active=False)
        RegionAdminFactory(user=user, region=region)
        assert scopes.can_create_tournament_in_region(user, region) is False

    def test_unknown_caller_raises_not_implemented(self):
        region = RegionFactory()

        class FakeToken:
            pass

        with pytest.raises(NotImplementedError, match="#32"):
            scopes.can_create_tournament_in_region(FakeToken(), region)

    def test_inactive_superuser_no(self):
        # Guard against a future refactor that moves the is_superuser
        # check before _resolve_principal: inactive accounts must never
        # be elevated by their flags.
        region = RegionFactory()
        admin = UserFactory(is_superuser=True, is_staff=True, is_active=False)
        assert scopes.can_create_tournament_in_region(admin, region) is False


# ---------------------------------------------------------------------------
# can_create_tournaments  (site / region admin of at least one region)
# ---------------------------------------------------------------------------


class TestCanCreateTournaments:
    def test_site_admin_yes(self):
        admin = UserFactory(is_superuser=True, is_staff=True)
        assert scopes.can_create_tournaments(admin) is True

    def test_region_admin_of_any_region_yes(self):
        user = UserFactory()
        RegionAdminFactory(user=user, region=RegionFactory())
        assert scopes.can_create_tournaments(user) is True

    def test_plain_user_no(self):
        assert scopes.can_create_tournaments(UserFactory()) is False

    def test_host_membership_does_not_grant_creation(self, private):
        # Creation is a region-admin concern, orthogonal to any
        # tournament-scoped role — mirrors can_create_tournament_in_region.
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=private, role="host")
        assert scopes.can_create_tournaments(user) is False

    def test_anon_no(self):
        assert scopes.can_create_tournaments(AnonymousUser()) is False

    def test_none_treated_as_anon(self):
        assert scopes.can_create_tournaments(None) is False

    def test_inactive_user_no(self):
        user = UserFactory(is_active=False)
        RegionAdminFactory(user=user, region=RegionFactory())
        assert scopes.can_create_tournaments(user) is False

    def test_inactive_superuser_no(self):
        admin = UserFactory(is_superuser=True, is_staff=True, is_active=False)
        assert scopes.can_create_tournaments(admin) is False

    def test_unknown_caller_raises_not_implemented(self):
        class FakeToken:
            pass

        with pytest.raises(NotImplementedError, match="#32"):
            scopes.can_create_tournaments(FakeToken())
