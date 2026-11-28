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


def _reviewer(tournament=None):
    tournament = tournament or TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    return ReviewerFactory(league=league).user, tournament, league


def _my_reviews(tournament):
    return reverse("documents:my_reviews", kwargs={"slug": tournament.slug})


def _dashboard(tournament):
    return reverse("tournament:dashboard", kwargs={"slug": tournament.slug})


def test_only_reviewer_lands_on_my_reviews():
    user, tournament, _ = _reviewer()
    assert post_login_url(user) == _my_reviews(tournament)


def test_a_reviewer_staff_grant_alone_still_counts():
    user, tournament, _ = _reviewer()
    give_permission(user, tournament, "rescue.reviewer")
    assert post_login_url(user) == _my_reviews(tournament)


def test_no_reviewer_row_lands_on_the_default():
    assert post_login_url(UserFactory()) == settings.LOGIN_REDIRECT_URL


@pytest.mark.parametrize("extra", ["host", "grant", "contact", "referee", "two", "admin"])
def test_any_other_role_lands_in_the_one_own_tournament(extra):
    """Not My reviews: the dashboard of the user's one tournament (an admin's too; admin
    rights are no link), or Home with two."""
    user, tournament, league = _reviewer()
    if extra == "host":
        TournamentMembership.objects.create(user=user, tournament=tournament, role="host")
    elif extra == "grant":
        give_permission(user, tournament, "rescue.judge")
    elif extra == "contact":
        TeamFactory(league=league).contacts.create(email=user.email, kind="mentor")
    elif extra == "referee":
        RefereeFactory(tournament=tournament, person__user=user)
    elif extra == "two":
        ReviewerFactory(user=user, league=make_rescue_league(TournamentFactory(), abbrev="RSC"))
    elif extra == "admin":
        user.is_superuser = True
        user.save()
    expected = settings.LOGIN_REDIRECT_URL if extra == "two" else _dashboard(tournament)
    assert post_login_url(user) == expected


def _member(user, tournament=None, kind="member"):
    team = TeamFactory(league=make_rescue_league(tournament or TournamentFactory()))
    team.contacts.create(email=user.email.upper(), kind=kind)
    return team


def test_a_member_with_one_team_lands_in_the_portal():
    from documents.portal import portal_url

    user = UserFactory()
    team = _member(user)  # stored upper-case: still the user's row
    assert post_login_url(user) == portal_url(team)


@pytest.mark.parametrize(
    "case",
    [
        "mentor",
        "two_tournaments",
        "one_tournament",
        "referee",
        "volunteer",
        "request",
        "organizer request",
        "host",
        "grant",
        "reviewer",
        "admin",
        "removed",
        "past tournament",
        "archived tournament",
    ],
)
def test_who_does_not_land_in_the_portal(case):
    """Any other role or link: the dashboard of the user's one non-archived tournament, active
    or not; with two own tournaments, none left or only an archived one: Home."""
    user = UserFactory()
    team = _member(user, kind="mentor" if case == "mentor" else "member")
    if case == "two_tournaments":
        _member(user)
    elif case == "one_tournament":
        TeamFactory(league=team.league, name="Other").contacts.create(email=user.email)
    elif case == "referee":
        RefereeFactory(tournament=team.league.tournament, person__user=user)
    elif case == "volunteer":
        PersonFactory(tournament=team.league.tournament, user=user, email=user.email)
    elif case == "request":
        make_applicant(tournament=team.league.tournament, user=user)
    elif case == "organizer request":
        OrganizerRequestFactory(requester=user)
    elif case == "host":
        TournamentMembership.objects.create(
            user=user, tournament=team.league.tournament, role="host"
        )
    elif case == "grant":
        give_permission(user, team.league.tournament, "rescue.judge")
    elif case == "reviewer":
        ReviewerFactory(user=user, league=team.league)
    elif case == "admin":
        user.is_superuser = True
        user.save()
    elif case == "removed":
        team.contacts.all().delete()
    elif case in ("past tournament", "archived tournament"):
        tournament = team.league.tournament
        if case == "archived tournament":
            tournament.is_archived = True
        else:
            tournament.start_date = tournament.end_date = datetime.date(2020, 1, 1)
        tournament.save()
    if case in ("two_tournaments", "removed", "archived tournament"):
        assert post_login_url(user) == settings.LOGIN_REDIRECT_URL
    else:
        assert post_login_url(user) == _dashboard(team.league.tournament)


def test_verify_lands_on_my_reviews_and_next_wins(client):
    from core.tests.test_auth_views import LOGIN_URL, _challenge, _verify

    user, tournament, _ = _reviewer()
    client.post(LOGIN_URL, {"email": user.email})
    assert _verify(client, user, _challenge(client))["Location"] == _my_reviews(tournament)
    other, _, _ = _reviewer()
    client.post(LOGIN_URL, {"email": other.email, "next": "/join/ABCD2345/"})
    assert _verify(client, other, _challenge(client))["Location"] == "/join/ABCD2345/"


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


def test_home_uses_the_singular_and_has_no_line_at_zero(client):
    user, _, league = _reviewer()
    _teams_to_review(league, user, 1)
    client.force_login(user)
    assert "You have 1 review to do" in get_home(client).content.decode()


def test_home_has_no_line_when_nothing_is_left(client):
    user, _, league = _reviewer()
    _teams_to_review(league, user, 2, submitted=2)
    client.force_login(user)
    assert "data-review-todo" not in get_home(client).content.decode()


def test_home_has_no_line_for_a_host_without_reviewer_rows(client):
    tournament = TournamentFactory(is_public=False)
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))
    assert "data-review-todo" not in get_home(client).content.decode()


def test_home_has_no_line_for_an_archived_tournament(client):
    user, tournament, league = _reviewer()
    _teams_to_review(league, user, 2)
    tournament.is_archived = True
    tournament.save()
    client.force_login(user)
    assert "data-review-todo" not in get_home(client).content.decode()
