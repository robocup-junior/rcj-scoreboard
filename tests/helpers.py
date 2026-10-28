"""Helpers shared by tests across apps."""

import importlib
import sys
from contextlib import contextmanager

from core.roles import REVIEWER_ROLE, ROLES

ANON_REDIRECT = "login"


def assert_access(client_for, url, *, method="get", data=None, **expected):
    """Assert each role's status for ``url``: ``role=code`` or ``role="login"`` (redirect)."""
    for role, want in expected.items():
        response = getattr(client_for(role), method)(url, data or {})
        if want == ANON_REDIRECT:
            assert response.status_code == 302, (role, response.status_code)
            assert "/accounts/login/" in response["Location"], role
        else:
            assert response.status_code == want, (role, response.status_code, want)


def make_scorer(tournament, user=None):
    """What a former EDITOR became (migration ``core/0026``): a sport-wide Rescue judge
    plus a sport-wide soccer Scorekeeper. Returns the user."""
    from core.models import StaffGrant
    from core.tests.factories import UserFactory

    user = user or UserFactory()
    for role in ("rescue.judge", "soccer.scorekeeper"):
        StaffGrant.objects.create(user=user, tournament=tournament, role=role)
    return user


def _rebuild_urlconf():
    from django.conf import settings
    from django.urls import clear_url_caches

    module = sys.modules.get(settings.ROOT_URLCONF)
    if module is not None:
        importlib.reload(module)
    clear_url_caches()


@contextmanager
def django_admin(enabled: bool):
    """Mount (or unmount) ``/admin/`` for the block, whatever ``DJANGO_ADMIN_ENABLED`` says.

    ``rcj_scoreboard/urls.py`` reads the flag when it is imported, so the URLconf is rebuilt
    on the way in and again on the way out. Use the ``django_admin_on``/``_off`` fixtures.
    """
    from django.test import override_settings

    try:
        with override_settings(DJANGO_ADMIN_ENABLED=enabled):
            _rebuild_urlconf()
            yield
    finally:
        _rebuild_urlconf()


def assert_not_saved(response, field_id=None):
    """Assert a failed save: status 400 and the "Not saved" summary, linking ``field_id`` if set."""
    html = response.content.decode()
    assert response.status_code == 400
    assert "data-error-summary" in html
    assert "Not saved" in html
    if field_id:
        assert f'<a href="#{field_id}" class="alert-link">' in html


def make_caller(kind, tournament, *, match=None):
    """A principal of ``kind`` relative to ``tournament`` (see ``CALLER_KINDS``).

    ``assigned_referee`` needs the ``match`` the referee is assigned to.
    """
    from django.contrib.auth.models import AnonymousUser

    from core.tests.factories import RegionAdminFactory, UserFactory
    from core.tests.factories import TournamentMembershipFactory as Membership

    if kind == "anon":
        return AnonymousUser()
    if kind == "none":
        return None
    if kind in ("superuser", "inactive_superuser"):
        return UserFactory(is_superuser=True, is_staff=True, is_active=kind == "superuser")
    if kind == "staff_only":
        return UserFactory(is_staff=True)
    if kind not in CALLER_KINDS:
        raise ValueError(kind)
    user = UserFactory(is_active=kind != "inactive_host")
    if kind == "region_admin":
        RegionAdminFactory(user=user, region=tournament.region)
    elif kind == "foreign_admin":
        RegionAdminFactory(user=user, region="usa" if tournament.region != "usa" else "japan")
    elif kind == "scorer":
        make_scorer(tournament, user)
    elif kind in ("host", "inactive_host"):
        Membership(user=user, tournament=tournament, role="host")
    elif kind in ROLES:
        _grant_role(user, tournament, kind)
    elif kind == "reviewer_row":
        _add_reviewer_rows(user, tournament)
    elif kind in ("referee", "assigned_referee"):
        _link_referee(user, tournament, match if kind == "assigned_referee" else None)
    return user


def _grant_role(user, tournament, role):
    from core.models import StaffGrant

    StaffGrant.objects.create(user=user, tournament=tournament, role=role)
    if role == REVIEWER_ROLE:
        # What the grant flow does: a reviewer grant is mirrored into per-league reviewer rows.
        from rescue.documents import sync_reviewer_rows

        sync_reviewer_rows(tournament)


def _add_reviewer_rows(user, tournament):
    """A reviewer row in every rescue league, added by hand: no ``rescue.reviewer`` grant."""
    from core.models import League
    from rescue.tests.factories import RescueDocumentReviewerFactory

    for league in League.objects.filter(tournament=tournament, league_type=League.Type.RESCUE):
        RescueDocumentReviewerFactory(user=user, league=league)


def _link_referee(user, tournament, match):
    from soccer.tests.factories import MatchRefereeFactory, RefereeFactory

    referee = RefereeFactory(tournament=tournament, user=user)
    if match is not None:
        MatchRefereeFactory(match=match, referee=referee)


CALLER_KINDS = (
    "anon",
    "none",
    "viewer",  # authenticated, no membership anywhere
    "scorer",  # sport-wide Rescue judge + Scorekeeper: what an EDITOR became
    "host",
    "inactive_host",
    "region_admin",
    "foreign_admin",  # admin of some other region
    "superuser",
    "inactive_superuser",
    "staff_only",  # is_staff without is_superuser: a leftover flag that grants nothing
    *ROLES,  # one StaffGrant of that role
    "reviewer_row",  # hand-added RescueDocumentReviewer rows, no reviewer grant
    "referee",  # linked to a Referee of the tournament, assigned to no match
    "assigned_referee",  # the same, assigned to the ``match`` passed to make_caller
)
