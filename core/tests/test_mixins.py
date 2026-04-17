"""Integration tests for core.mixins — throwaway View subclasses + RequestFactory."""

import pytest
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponse
from django.test import Client, RequestFactory
from django.urls import path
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


# ---------------------------------------------------------------------------
# EditorRequiredMixin
# ---------------------------------------------------------------------------


class TestEditorRequiredMixin:
    def test_private_anon_404(self):
        t = TournamentFactory(is_public=False)
        with pytest.raises(Http404):
            _get(EditorRequiredProbe, t.slug, AnonymousUser())

    def test_private_non_member_404(self):
        t = TournamentFactory(is_public=False)
        with pytest.raises(Http404):
            _get(EditorRequiredProbe, t.slug, UserFactory())

    def test_public_anon_redirects_to_login(self):
        t = TournamentFactory(is_public=True)
        response = _get(EditorRequiredProbe, t.slug, AnonymousUser())
        assert response.status_code == 302
        assert "/accounts/login/" in response["Location"]
        # ?next=<path> — Django's QueryDict.urlencode(safe="/") keeps
        # "/" unencoded in the next-URL value, so the slug survives and
        # the slash separators appear literally in the Location header.
        assert t.slug in response["Location"]

    def test_public_authenticated_non_member_403(self):
        t = TournamentFactory(is_public=True)
        with pytest.raises(PermissionDenied):
            _get(EditorRequiredProbe, t.slug, UserFactory())

    def test_private_editor_ok(self):
        t = TournamentFactory(is_public=False)
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="editor")
        response = _get(EditorRequiredProbe, t.slug, user)
        assert response.status_code == 200

    def test_private_host_ok(self):
        t = TournamentFactory(is_public=False)
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="host")
        response = _get(EditorRequiredProbe, t.slug, user)
        assert response.status_code == 200

    def test_private_region_admin_ok(self):
        t = TournamentFactory(is_public=False)
        user = UserFactory()
        RegionAdminFactory(user=user, region=t.region)
        response = _get(EditorRequiredProbe, t.slug, user)
        assert response.status_code == 200

    def test_private_site_admin_ok(self):
        t = TournamentFactory(is_public=False)
        admin = UserFactory(is_superuser=True, is_staff=True)
        response = _get(EditorRequiredProbe, t.slug, admin)
        assert response.status_code == 200


# ---------------------------------------------------------------------------
# HostRequiredMixin  (stricter: editors NOT allowed)
# ---------------------------------------------------------------------------


class TestHostRequiredMixin:
    def test_private_anon_404(self):
        t = TournamentFactory(is_public=False)
        with pytest.raises(Http404):
            _get(HostRequiredProbe, t.slug, AnonymousUser())

    def test_public_anon_redirects_to_login(self):
        t = TournamentFactory(is_public=True)
        response = _get(HostRequiredProbe, t.slug, AnonymousUser())
        assert response.status_code == 302
        assert "/accounts/login/" in response["Location"]

    def test_private_non_member_404(self):
        t = TournamentFactory(is_public=False)
        with pytest.raises(Http404):
            _get(HostRequiredProbe, t.slug, UserFactory())

    def test_public_authenticated_non_member_403(self):
        t = TournamentFactory(is_public=True)
        with pytest.raises(PermissionDenied):
            _get(HostRequiredProbe, t.slug, UserFactory())

    def test_private_editor_forbidden(self):
        t = TournamentFactory(is_public=False)
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="editor")
        # Editor is a member → tournament is visible → not 404.
        # But editor lacks host-level rights → PermissionDenied.
        with pytest.raises(PermissionDenied):
            _get(HostRequiredProbe, t.slug, user)

    def test_private_host_ok(self):
        t = TournamentFactory(is_public=False)
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="host")
        response = _get(HostRequiredProbe, t.slug, user)
        assert response.status_code == 200

    def test_private_region_admin_ok(self):
        t = TournamentFactory(is_public=False)
        user = UserFactory()
        RegionAdminFactory(user=user, region=t.region)
        response = _get(HostRequiredProbe, t.slug, user)
        assert response.status_code == 200

    def test_private_site_admin_ok(self):
        t = TournamentFactory(is_public=False)
        admin = UserFactory(is_superuser=True, is_staff=True)
        response = _get(HostRequiredProbe, t.slug, admin)
        assert response.status_code == 200


# ---------------------------------------------------------------------------
# End-to-end Client test — prove Http404 becomes an actual HTTP 404 response
# through Django's middleware stack and URL resolver, not just a raised
# exception caught by RequestFactory-level assertions. The cross-agent
# review flagged this as the one test gap with real regression-catching
# value: a future middleware that re-shapes Http404 into something else
# would slip past the RequestFactory tests.
# ---------------------------------------------------------------------------


# pytest-django picks up a module-level ``urlpatterns`` when the test uses
# the ``@pytest.mark.urls(__name__)`` marker. Mount all three probe views
# under predictable paths so the Client can exercise them end-to-end.
urlpatterns = [
    path("pm/<slug:slug>/", PublicOrMemberProbe.as_view(), name="probe_public_or_member"),
    path("er/<slug:slug>/", EditorRequiredProbe.as_view(), name="probe_editor"),
    path("hr/<slug:slug>/", HostRequiredProbe.as_view(), name="probe_host"),
]


@pytest.mark.urls(__name__)
class TestEndToEndHttp:
    def test_private_slug_returns_http_404_through_middleware(self):
        t = TournamentFactory(is_public=False)
        response = Client().get(f"/pm/{t.slug}/")
        assert response.status_code == 404

    def test_nonexistent_slug_returns_http_404_through_middleware(self):
        response = Client().get("/pm/does-not-exist/")
        assert response.status_code == 404

    def test_private_slug_is_indistinguishable_from_nonexistent(self):
        """Leak-free property: both response shapes must be identical.

        If a future middleware added a header ("X-Tournament-Exists") or
        a body hint ("Maybe you meant...") to the private branch only,
        an attacker could distinguish. We assert the two 404 responses
        are byte-identical in status code and content — header set is
        intentionally NOT compared because Django appends a Date header.
        """
        t = TournamentFactory(is_public=False)
        client = Client()
        private_response = client.get(f"/pm/{t.slug}/")
        missing_response = client.get("/pm/does-not-exist/")
        assert private_response.status_code == missing_response.status_code == 404
        assert private_response.content == missing_response.content

    def test_public_authenticated_non_member_on_host_mixin_is_403(self):
        """Positive-path sanity check: public tournament + logged-in non-member
        on HostRequiredMixin goes through the full middleware stack and
        lands on a 403 (not 404, not 500, not login redirect).
        """
        t = TournamentFactory(is_public=True)
        user = UserFactory(password="unusable")
        client = Client()
        client.force_login(user)
        response = client.get(f"/hr/{t.slug}/")
        assert response.status_code == 403


# ---------------------------------------------------------------------------
# Query-count regression guard. The cross-agent review established that
# HostRequiredMixin.dispatch for an authenticated private host should emit
# exactly 4 queries (tournament lookup, visibility .exists(), region-admin
# .exists() on region_id, membership .exists()). Pin this with
# assertNumQueries so a future refactor that reintroduces a lazy FK fetch
# or a doubled visibility check fails CI instead of only showing up in
# production latency.
# ---------------------------------------------------------------------------


class TestQueryCount:
    def test_host_mixin_private_host_dispatch_is_four_queries(self, django_assert_num_queries):
        t = TournamentFactory(is_public=False)
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="host")
        with django_assert_num_queries(4):
            response = _get(HostRequiredProbe, t.slug, user)
        assert response.status_code == 200

    def test_public_or_member_public_anon_dispatch_is_two_queries(self, django_assert_num_queries):
        """Anonymous hit on a public tournament: one Tournament lookup by slug
        + one visibility .exists(). No region/membership checks fire.
        """
        t = TournamentFactory(is_public=True)
        with django_assert_num_queries(2):
            response = _get(PublicOrMemberProbe, t.slug, AnonymousUser())
        assert response.status_code == 200


# ---------------------------------------------------------------------------
# HTTP-method matrix. The permission gate sits in dispatch() which runs
# before Django's method-specific handler dispatch, so the same policy
# should apply uniformly to GET/POST/HEAD/OPTIONS/PATCH/DELETE. The
# existing tests only exercise GET; if a future refactor moved any check
# into get()-specific code, non-GET methods would silently skip the gate.
# ---------------------------------------------------------------------------


class _AllMethodsProbe(PublicOrMemberMixin, View):
    http_method_names = ["get", "post", "head", "options", "patch", "delete"]

    def get(self, request, *args, **kwargs):
        return HttpResponse("ok")

    post = head = options = patch = delete = get


class TestMethodMatrix:
    @pytest.mark.parametrize("method", ["get", "post", "head", "options", "patch", "delete"])
    def test_private_anon_is_404_regardless_of_method(self, method):
        """Every HTTP method must hit the dispatch-level visibility check;
        a private slug on anonymous traffic returns 404 on every verb,
        not just GET.
        """
        t = TournamentFactory(is_public=False)
        request = getattr(RequestFactory(), method)(f"/{t.slug}/")
        request.user = AnonymousUser()
        with pytest.raises(Http404):
            _AllMethodsProbe.as_view()(request, slug=t.slug)
