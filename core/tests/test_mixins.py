"""Integration tests for core.mixins — throwaway View subclasses + RequestFactory."""

import pytest
from django.contrib.auth.models import AnonymousUser
from django.http import Http404, HttpResponse
from django.test import RequestFactory
from django.views.generic import View

from core.mixins import (
    EditorRequiredMixin,
    HostRequiredMixin,
    PublicOrMemberMixin,
)
from core.tests.factories import (
    RegionAdminFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# Probe views — minimal CBVs that do nothing but return 200
# ---------------------------------------------------------------------------


class PublicOrMemberProbe(PublicOrMemberMixin, View):
    def get(self, request, *args, **kwargs):
        return HttpResponse(f"ok:{self.tournament.slug}")


class EditorRequiredProbe(EditorRequiredMixin, View):
    def get(self, request, *args, **kwargs):
        return HttpResponse(f"ok:{self.tournament.slug}")


class HostRequiredProbe(HostRequiredMixin, View):
    def get(self, request, *args, **kwargs):
        return HttpResponse(f"ok:{self.tournament.slug}")


def _get(view_cls, slug, user):
    """Call view.as_view() with a request bound to ``user``."""
    request = RequestFactory().get(f"/{slug}/")
    request.user = user
    return view_cls.as_view()(request, slug=slug)


# ---------------------------------------------------------------------------
# PublicOrMemberMixin
# ---------------------------------------------------------------------------


class TestPublicOrMemberMixin:
    def test_public_anon_ok(self):
        t = TournamentFactory(is_public=True)
        response = _get(PublicOrMemberProbe, t.slug, AnonymousUser())
        assert response.status_code == 200
        assert response.content == f"ok:{t.slug}".encode()

    def test_private_anon_404(self):
        t = TournamentFactory(is_public=False)
        with pytest.raises(Http404):
            _get(PublicOrMemberProbe, t.slug, AnonymousUser())

    def test_private_non_member_404(self):
        t = TournamentFactory(is_public=False)
        with pytest.raises(Http404):
            _get(PublicOrMemberProbe, t.slug, UserFactory())

    def test_private_host_ok(self):
        t = TournamentFactory(is_public=False)
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="host")
        response = _get(PublicOrMemberProbe, t.slug, user)
        assert response.status_code == 200

    def test_private_region_admin_ok(self):
        t = TournamentFactory(is_public=False)
        user = UserFactory()
        RegionAdminFactory(user=user, region=t.region)
        response = _get(PublicOrMemberProbe, t.slug, user)
        assert response.status_code == 200

    def test_private_site_admin_ok(self):
        t = TournamentFactory(is_public=False)
        admin = UserFactory(is_superuser=True, is_staff=True)
        response = _get(PublicOrMemberProbe, t.slug, admin)
        assert response.status_code == 200

    def test_nonexistent_slug_404(self):
        with pytest.raises(Http404):
            _get(PublicOrMemberProbe, "does-not-exist", AnonymousUser())
