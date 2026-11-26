import pytest
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponse
from django.test import Client, RequestFactory
from django.urls import path
from django.views.generic import View

from core.mixins import (
    CapabilityRequiredMixin,
    PublicOrMemberMixin,
)
from core.roles import Cap
from core.tests.factories import TournamentFactory
from rcj_scoreboard.urls import urlpatterns as root_urlpatterns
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


class CapProbe(CapabilityRequiredMixin, _Probe):
    required_caps = Cap.TOURNAMENT_SETTINGS


def _call(view_cls, slug, user, method="get", **kwargs):
    request = getattr(RequestFactory(), method)(f"/{slug}/")
    request.user = user
    return view_cls.as_view()(request, slug=slug, **kwargs)


@pytest.mark.parametrize(
    "probe, public, kind, outcome",
    [
        # The probe is not on the public keep-list (PUBLIC_PAGES): only linked people open it.
        (PublicProbe, True, "anon", 404),
        (PublicProbe, True, "viewer", 404),
        (PublicProbe, True, "scorer", 200),
        (PublicProbe, False, "anon", 404),
        (PublicProbe, False, "viewer", 404),
        (PublicProbe, False, "host", 200),
        (PublicProbe, False, "region_admin", 200),
        (PublicProbe, False, "superuser", 200),
        (CapProbe, False, "anon", 404),
        (CapProbe, False, "viewer", 404),
        (CapProbe, True, "anon", "login"),
        (CapProbe, True, "viewer", 403),
        (CapProbe, False, "scorer", 403),
        (CapProbe, False, "host", 200),
        (CapProbe, False, "region_admin", 200),
        (CapProbe, False, "superuser", 200),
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


# The real routes too: the 403 page renders base.html, which reverses app URLs.
urlpatterns = [
    path("pm/<slug:slug>/", PublicProbe.as_view()),
    path("hr/<slug:slug>/", CapProbe.as_view()),
    *root_urlpatterns,
]


@pytest.mark.urls(__name__)
def test_private_slug_is_indistinguishable_from_missing_over_http():
    private = TournamentFactory(is_public=False)
    client = Client()
    private_response = client.get(f"/pm/{private.slug}/")
    missing_response = client.get("/pm/does-not-exist/")
    assert private_response.status_code == missing_response.status_code == 404
    assert private_response.content == missing_response.content


def test_host_dispatch_query_count(django_assert_num_queries):
    tournament = TournamentFactory(is_public=False)
    host = make_caller("host", tournament)
    # Tournament lookup, visibility, region-admin check, membership check.
    with django_assert_num_queries(4):
        assert _call(CapProbe, tournament.slug, host).status_code == 200


def test_public_anon_dispatch_query_count(django_assert_num_queries):
    tournament = TournamentFactory(is_public=True)
    with django_assert_num_queries(2), pytest.raises(Http404):
        _call(PublicProbe, tournament.slug, AnonymousUser())
