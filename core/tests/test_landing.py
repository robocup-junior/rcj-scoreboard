"""Where a user lands after signing in, and the home page's review line."""

import datetime

import pytest
from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from core.models import TournamentMembership
from core.tests.factories import (
    OrganizerRequestFactory,
    PersonFactory,
    TeamFactory,
    TournamentFactory,
    UserFactory,
    add_member,
    make_applicant,
    make_rescue_league,
)
from core.tests.landing_helpers import _my_reviews, _reviewer
from core.web.landing import post_login_url
from documents.models import Reviewer
from documents.tests.factories import (
    DocumentFactory,
    ReviewAssignmentFactory,
    ReviewBlockFactory,
    ReviewerFactory,
    ReviewFactory,
    ReviewQuestionFactory,
    SubmissionFactory,
)
from soccer.tests.factories import RefereeFactory
from tests.helpers import get_home, give_permission

pytestmark = pytest.mark.django_db


def _dashboard(tournament):
    return reverse("tournament:dashboard", kwargs={"slug": tournament.slug})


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
        if extra == "host":
            TournamentMembership.objects.create(user=user, tournament=tournament, role="host")
        elif extra == "grant":
            give_permission(user, tournament, "rescue.judge")
        elif extra == "contact":
            TeamFactory(league=league).contacts.create(email=user.email, kind="mentor")
        elif extra == "referee":
            RefereeFactory(tournament=tournament, person__user=user)
        elif extra == "admin":
            user.is_superuser = True
            user.save()
        return user

    for extra in ("host", "grant", "contact", "referee", "admin"):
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


def _teams_to_review(league, user, count, *, submitted=0):
    document = DocumentFactory(league=league, name="Poster")
    block = ReviewBlockFactory(document=document)
    ReviewQuestionFactory(review_block=block)
    ReviewAssignmentFactory(
        review_block=block, reviewer=Reviewer.objects.get(user=user, league=league)
    )
    for i in range(count):
        submission = SubmissionFactory(
            team=TeamFactory(league=league, name=f"T{i}"),
            document=document,
            submitted_at=timezone.now(),
        )
        if i < submitted:
            ReviewFactory(
                submission=submission,
                reviewer=user,
                submitted_at=timezone.now(),
                reviewed_version=submission.submitted_version(),
            )
    return document


def test_home_says_how_many_reviews_are_left(client):
    user, tournament, league = _reviewer()
    document = _teams_to_review(league, user, 4, submitted=1)
    client.force_login(user)

    html = get_home(client).content.decode()
    assert "You have 3 reviews to do" in html
    assert "changed" not in html.split("data-review-todo")[1].split("</a>")[0]
    assert _my_reviews(tournament) in html

    # One team resubmitted since the review: it is a "changed" review to do.
    submission = document.submissions.get(team__name="T0")
    submission.record_version(at=timezone.now())
    html = get_home(client).content.decode()
    assert "You have 4 reviews to do &middot; 1 changed" in html

    # The singular, and no line at zero, for an archived tournament, or for a host.
    league_two = make_rescue_league(tournament, abbrev="RS2")
    one = ReviewerFactory(league=league_two).user
    _teams_to_review(league_two, one, 1)
    client.force_login(one)
    assert "You have 1 review to do" in get_home(client).content.decode()

    league_three = make_rescue_league(tournament, abbrev="RS3")
    done = ReviewerFactory(league=league_three).user
    _teams_to_review(league_three, done, 2, submitted=2)
    client.force_login(done)
    assert "data-review-todo" not in get_home(client).content.decode()

    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))
    assert "data-review-todo" not in get_home(client).content.decode()

    archived_user, archived, archived_league = _reviewer()
    _teams_to_review(archived_league, archived_user, 2)
    archived.is_archived = True
    archived.save()
    client.force_login(archived_user)
    assert "data-review-todo" not in get_home(client).content.decode()
