"""Where a user lands after signing in, and the home page's review line."""

import datetime

import pytest
from django.conf import settings
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import (
    OrganizerRequestFactory,
    PersonFactory,
    TeamFactory,
    TournamentFactory,
    UserFactory,
    make_applicant,
    make_rescue_league,
)
from core.tests.landing_helpers import _my_reviews, _reviewer
from core.web.landing import post_login_url
from documents.tests.factories import (
    ReviewerFactory,
)
from soccer.tests.factories import RefereeFactory
from tests.helpers import give_permission

pytestmark = pytest.mark.django_db


def _dashboard(tournament):
    return reverse("tournament:dashboard", kwargs={"slug": tournament.slug})


@pytest.mark.sweep
def test_only_reviewer_lands_on_my_reviews_and_any_other_role_on_the_dashboard(client):
    """Not My reviews with any other role: the dashboard of the user's one tournament (an
    admin's too; admin rights are no link), or Home with two."""
    from core.tests.auth_views_helpers import LOGIN_URL, _challenge, _verify

    user, tournament, league = _reviewer()
    assert post_login_url(user) == _my_reviews(tournament)
    give_permission(user, tournament, "rescue.reviewer")  # a reviewer staff grant still counts
    assert post_login_url(user) == _my_reviews(tournament)
    assert post_login_url(UserFactory()) == settings.LOGIN_REDIRECT_URL  # no reviewer row

    # Verifying the sign-in link lands on My reviews, and a ``next`` wins.
    client.post(LOGIN_URL, {"email": user.email})
    assert _verify(client, user, _challenge(client))["Location"] == _my_reviews(tournament)
    other = ReviewerFactory(league=league).user
    client.post(LOGIN_URL, {"email": other.email, "next": "/join/ABCD2345/"})
    assert _verify(client, other, _challenge(client))["Location"] == "/join/ABCD2345/"

    def reviewer_also(extra):
        user = ReviewerFactory(league=league).user
        if extra == "contact":
            TeamFactory(league=league).contacts.create(email=user.email, kind="mentor")
        elif extra == "admin":
            user.is_superuser = True
            user.save()
        return user

    # (The host, grant and referee roles beside reviewing land the same way: the next test.)
    for extra in ("contact", "admin"):
        assert post_login_url(reviewer_also(extra)) == _dashboard(tournament), extra
    two = ReviewerFactory(league=league).user
    ReviewerFactory(user=two, league=make_rescue_league(TournamentFactory(), abbrev="RSC"))
    assert post_login_url(two) == settings.LOGIN_REDIRECT_URL


def _member(user, league, kind="member"):
    team = TeamFactory(league=league)
    team.contacts.create(email=user.email.upper(), kind=kind)
    return team


def test_a_member_of_one_team_lands_in_the_portal_and_anyone_else_on_the_dashboard():
    """Any other role or link: the dashboard of the user's one non-archived tournament, active
    or not; with two own tournaments, none left or only an archived one: Home."""
    from documents.portal import portal_url

    tournament = TournamentFactory()
    league = make_rescue_league(tournament)
    dashboard = _dashboard(tournament)
    home = settings.LOGIN_REDIRECT_URL

    user = UserFactory()
    team = _member(user, league)  # stored upper-case: still the user's row
    assert post_login_url(user) == portal_url(team)

    def other(case):
        user = UserFactory()
        team = _member(user, league, kind="mentor" if case == "mentor" else "member")
        if case == "one_tournament":
            TeamFactory(league=league, name="Other").contacts.create(email=user.email)
        elif case == "referee":
            RefereeFactory(tournament=tournament, person__user=user)
        elif case == "volunteer":
            PersonFactory(tournament=tournament, user=user, email=user.email)
        elif case == "request":
            make_applicant(tournament=tournament, user=user)
        elif case == "organizer request":
            OrganizerRequestFactory(requester=user)
        elif case == "host":
            TournamentMembership.objects.create(user=user, tournament=tournament, role="host")
        elif case == "grant":
            give_permission(user, tournament, "rescue.judge")
        elif case == "reviewer":
            ReviewerFactory(user=user, league=league)
        elif case == "admin":
            user.is_superuser = True
            user.save()
        elif case == "removed":
            team.contacts.all().delete()
        return user

    for case, expected in (
        ("mentor", dashboard),
        ("one_tournament", dashboard),
        ("referee", dashboard),
        ("volunteer", dashboard),
        ("request", dashboard),
        ("organizer request", dashboard),
        ("host", dashboard),
        ("grant", dashboard),
        ("reviewer", dashboard),
        ("admin", dashboard),
        ("removed", home),
    ):
        assert post_login_url(other(case)) == expected, case

    two = UserFactory()
    _member(two, league)
    _member(two, make_rescue_league(TournamentFactory(), abbrev="RSC"))
    assert post_login_url(two) == home, "two tournaments"
    for case in ("past", "archived"):
        gone = TournamentFactory()
        if case == "archived":
            gone.is_archived = True
        else:
            gone.start_date = gone.end_date = datetime.date(2020, 1, 1)
        gone.save()
        user = UserFactory()
        _member(user, make_rescue_league(gone))
        assert post_login_url(user) == (home if case == "archived" else _dashboard(gone)), case
