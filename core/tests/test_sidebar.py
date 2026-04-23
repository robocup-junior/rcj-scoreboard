"""Tests for sidebar context processor and template rendering."""

import pytest
from django.test import RequestFactory

from core.context_processors import nav
from core.tests.factories import (
    RegionAdminFactory,
    UserFactory,
)


def _request(path="/", user=None):
    req = RequestFactory().get(path)
    req.user = user
    # resolver_match is set by URLResolver in real requests; nav() tolerates None
    req.resolver_match = None
    return req


class TestNavDisplayName:
    @pytest.mark.django_db
    def test_display_name_uses_full_name_when_present(self):
        user = UserFactory(first_name="Ada", last_name="Lovelace")
        ctx = nav(_request(user=user))
        assert ctx["display_name"] == "Ada Lovelace"

    @pytest.mark.django_db
    def test_display_name_falls_back_to_email(self):
        user = UserFactory(email="u@example.test", first_name="", last_name="")
        ctx = nav(_request(user=user))
        assert ctx["display_name"] == "u@example.test"

    @pytest.mark.django_db
    def test_anonymous_has_no_display_name(self):
        from django.contrib.auth.models import AnonymousUser

        ctx = nav(_request(user=AnonymousUser()))
        assert ctx["display_name"] is None


class TestNavTopLevelRoleLabel:
    @pytest.mark.django_db
    def test_site_admin_label(self):
        user = UserFactory(is_superuser=True)
        ctx = nav(_request(user=user))
        assert ctx["role_label"] == "site admin"

    @pytest.mark.django_db
    def test_region_admin_label(self):
        user = UserFactory()
        RegionAdminFactory(user=user)
        ctx = nav(_request(user=user))
        assert ctx["role_label"] == "region admin"

    @pytest.mark.django_db
    def test_site_admin_outranks_region_admin(self):
        user = UserFactory(is_superuser=True)
        RegionAdminFactory(user=user)
        ctx = nav(_request(user=user))
        assert ctx["role_label"] == "site admin"

    @pytest.mark.django_db
    def test_plain_user_has_no_role_label(self):
        user = UserFactory()
        ctx = nav(_request(user=user))
        assert ctx["role_label"] is None

    @pytest.mark.django_db
    def test_anonymous_has_no_role_label(self):
        from django.contrib.auth.models import AnonymousUser

        ctx = nav(_request(user=AnonymousUser()))
        assert ctx["role_label"] is None
