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
from core.tests.factories import TournamentFactory
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db

METHODS = ["get", "post", "head", "options", "patch", "delete"]


class _Probe(View):
    http_method_names = METHODS

    def get(self, request, *args, **kwargs):
        return HttpResponse(f"ok:{self.tournament.slug}")

    post = head = options = patch = delete = get


class PublicProbe(PublicOrMemberMixin, _Probe):
    pass


class EditorProbe(EditorRequiredMixin, _Probe):
    pass


class HostProbe(HostRequiredMixin, _Probe):
    pass


def _call(view_cls, slug, user, method="get", **kwargs):
    request = getattr(RequestFactory(), method)(f"/{slug}/")
    request.user = user
    return view_cls.as_view()(request, slug=slug, **kwargs)


@pytest.mark.parametrize(
    "probe, public, kind, outcome",
    [
        (PublicProbe, True, "anon", 200),
        (PublicProbe, False, "anon", 404),
        (PublicProbe, False, "viewer", 404),
        (PublicProbe, False, "host", 200),
        (PublicProbe, False, "region_admin", 200),
        (PublicProbe, False, "superuser", 200),
        (EditorProbe, False, "anon", 404),
        (EditorProbe, False, "viewer", 404),
        (EditorProbe, True, "anon", "login"),
        (EditorProbe, True, "viewer", 403),
        (EditorProbe, False, "editor", 200),
        (EditorProbe, False, "host", 200),
        (EditorProbe, False, "region_admin", 200),
        (EditorProbe, False, "superuser", 200),
        (HostProbe, False, "anon", 404),
        (HostProbe, False, "viewer", 404),
        (HostProbe, True, "anon", "login"),
        (HostProbe, True, "viewer", 403),
        (HostProbe, False, "editor", 403),
        (HostProbe, False, "host", 200),
        (HostProbe, False, "region_admin", 200),
        (HostProbe, False, "superuser", 200),
    ],
)
def test_access_matrix(probe, public, kind, outcome):
    tournament = TournamentFactory(is_public=public)
    caller = make_caller(kind, tournament)
    if outcome in (404, 403):
        with pytest.raises(Http404 if outcome == 404 else PermissionDenied):
            _call(probe, tournament.slug, caller)
        return
    response = _call(probe, tournament.slug, caller)
    if outcome == "login":
        assert response.status_code == 302
        assert "/accounts/login/" in response["Location"]
        assert tournament.slug in response["Location"]
    else:
        assert response.status_code == 200
        assert response.content == f"ok:{tournament.slug}".encode()


urlpatterns = [
    path("pm/<slug:slug>/", PublicProbe.as_view()),
    path("hr/<slug:slug>/", HostProbe.as_view()),
]


@pytest.mark.urls(__name__)
def test_private_slug_is_indistinguishable_from_missing_over_http():
    private = TournamentFactory(is_public=False)
    client = Client()
    private_response = client.get(f"/pm/{private.slug}/")
    missing_response = client.get("/pm/does-not-exist/")
    assert private_response.status_code == missing_response.status_code == 404
    assert private_response.content == missing_response.content


@pytest.mark.urls(__name__)
def test_public_non_member_on_host_view_is_403_over_http():
    tournament = TournamentFactory(is_public=True)
    client = Client()
    client.force_login(make_caller("viewer", tournament))
    assert client.get(f"/hr/{tournament.slug}/").status_code == 403


def test_host_dispatch_query_count(django_assert_num_queries):
    tournament = TournamentFactory(is_public=False)
    host = make_caller("host", tournament)
    # Tournament lookup, visibility, region-admin check, membership check.
    with django_assert_num_queries(4):
        assert _call(HostProbe, tournament.slug, host).status_code == 200


def test_public_anon_dispatch_query_count(django_assert_num_queries):
    tournament = TournamentFactory(is_public=True)
    with django_assert_num_queries(2):
        assert _call(PublicProbe, tournament.slug, AnonymousUser()).status_code == 200
