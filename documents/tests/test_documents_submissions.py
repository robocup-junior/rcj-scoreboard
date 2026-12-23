"""The hand-in filter page and its prefill of the mail compose page."""

import datetime

import pytest
from django.test import Client
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory, UserFactory
from documents.submissions import filter_rows, submission_rows
from documents.tests.factories import (
    SubmissionFactory,
    document_of,
    key_of,
    login_host,
    seed_standard,
)
from tests.world import module_world

pytestmark = pytest.mark.django_db


def build():
    tournament = TournamentFactory()
    se = LeagueFactory(tournament=tournament, abbrev="SE", league_type="soccer")
    ls = LeagueFactory(tournament=tournament, abbrev="LS", league_type="soccer")
    for league in (se, ls):
        seed_standard(league)
    alpha = TeamFactory(league=se, name="Alpha")
    beta = TeamFactory(league=se, name="Beta")
    gamma = TeamFactory(league=ls, name="Gamma")
    user = UserFactory()
    TournamentMembership.objects.create(user=user, tournament=tournament, role="host")
    return {
        "tournament": tournament,
        "se": se,
        "ls": ls,
        "teams": (alpha, beta, gamma),
        "user": user,
    }


_world = module_world(build)


@pytest.fixture
def world(client, _world):
    client.force_login(_world["user"])
    return _world


def _hand_in(team, template_key, *, late=False):
    config = document_of(team.league, template_key)
    return SubmissionFactory(
        team=team,
        document=config,
        submitted_at=datetime.datetime(2027, 3, 1, tzinfo=datetime.UTC),
        late=late,
    )


def _url(tournament):
    return reverse("documents:submissions", kwargs={"slug": tournament.slug})


def test_one_row_per_team_and_item_including_the_missing(world):
    alpha = world["teams"][0]
    _hand_in(alpha, "poster")
    _hand_in(alpha, "tdp", late=True)
    rows = submission_rows(world["tournament"], [world["se"], world["ls"]])
    assert len(rows) == 3 * 3  # three teams, three items on
    by = {(r.team.name, key_of(r.config)): r.status for r in rows}
    assert by[("Alpha", "poster")] == "submitted"
    assert by[("Alpha", "tdp")] == "late"
    assert by[("Beta", "poster")] == "missing"


def test_a_row_shows_the_average_of_the_submitted_reviews_out_of_the_maximum(world):
    from decimal import Decimal

    from documents.models import Review, ReviewAssignment, ReviewBlock, Reviewer, ReviewQuestion
    from documents.scoring import document_max_points

    alpha = world["teams"][0]
    submission = _hand_in(alpha, "tdp")
    config = submission.document
    questions = list(ReviewQuestion.objects.filter(review_block__document=config))
    assert len(questions) >= 2
    first, second = (str(q.pk) for q in questions[:2])
    when = datetime.datetime(2027, 3, 2, tzinfo=datetime.UTC)
    reviewers = []
    for _ in range(2):  # only assigned reviewers count
        user = UserFactory()
        row = Reviewer.objects.create(user=user, league=config.league)
        for block in ReviewBlock.objects.filter(document=config):
            ReviewAssignment.objects.create(review_block=block, reviewer=row)
        reviewers.append(user)
    Review.objects.create(
        submission=submission,
        reviewer=reviewers[0],
        scores={first: 3, second: 2},
        submitted_at=when,
    )
    Review.objects.create(
        submission=submission,
        reviewer=reviewers[1],
        scores={first: 1, second: 0},
        submitted_at=when,
    )
    # A draft counts for nothing until it is submitted.
    Review.objects.create(submission=submission, reviewer=UserFactory(), scores={first: 5})

    by = {
        (r.team.name, key_of(r.config)): r
        for r in submission_rows(world["tournament"], [world["se"], world["ls"]])
    }
    row = by[("Alpha", "tdp")]
    assert row.points == Decimal(3)  # (5 + 1) / 2 reviews
    assert row.reviews_counted == 2
    assert row.max_points == document_max_points(config) > 0
    assert by[("Beta", "tdp")].points is None  # no submitted review yet
    assert by[("Beta", "tdp")].max_points == row.max_points


def test_filters_and_chip_counts(world, client):
    alpha, _beta, _gamma = world["teams"]
    _hand_in(alpha, "poster")
    rows = submission_rows(world["tournament"], [world["se"], world["ls"]])
    base, shown = filter_rows(
        rows, leagues={world["se"].pk}, item="Poster (PDF upload)", status="missing"
    )
    assert [r.team.name for r in shown] == ["Beta"] and len(base) == 2
    base, _ = filter_rows(rows, required_only=True)
    assert {key_of(r.config) for r in base} == {"tdp"}
    _, shown = filter_rows(rows, query="gam")
    assert {r.team.name for r in shown} == {"Gamma"}
    page = client.get(
        _url(world["tournament"]), {"status": "missing", "item": "Poster (PDF upload)"}
    )
    html = page.content.decode()
    assert page.status_code == 200
    assert "Beta" in html and "Gamma" in html and "Alpha" not in html
    assert "2 of 9 rows" in html and "Missing 2" not in html


def test_several_leagues_come_in_as_repeated_league_parameters(world, client):
    tournament, se, ls = world["tournament"], world["se"], world["ls"]
    third = LeagueFactory(tournament=tournament, abbrev="TH", league_type="soccer")
    seed_standard(third)
    TeamFactory(league=third, name="Delta")
    html = client.get(_url(tournament), {"league": [se.pk, ls.pk]}).content.decode()
    assert "Alpha" in html and "Gamma" in html and "Delta" not in html


def test_each_filter_bar_saves_restores_and_clears_its_own_choice(world, client):
    tournament, se, ls = world["tournament"], world["se"], world["ls"]
    url = _url(tournament)

    def fresh():
        """A client of a new host: saved filters are kept per user."""
        other = Client()
        login_host(other, tournament)
        return other

    client.get(url, {"league": se.pk, "item": "", "status": "", "q": "alp"})
    page = client.get(url)  # a bare visit restores the user's last choice
    html = page.content.decode()
    assert "Showing your saved filter" in html
    assert "Alpha" in html and "Beta" not in html and "Gamma" not in html
    assert {r.team.name for r in page.context["rows"]} == {"Alpha"}
    cleared = client.get(url, {"clear": 1})
    assert {r.team.name for r in cleared.context["rows"]} == {"Alpha", "Beta", "Gamma"}
    assert "Showing your saved filter" not in client.get(url).content.decode()

    both = fresh()
    both.get(url, {"q": "gam"})
    both.get(url, {"r_q": "nobody", "r_league": "", "r_document": "", "r_status": ""})
    page = both.get(url)
    assert {r.team.name for r in page.context["rows"]} == {"Gamma"}  # the main bar's choice
    assert page.context["r_q"] == "nobody"  # the reviewer bar's own
    assert page.context["r_bar"]["state"].restored and page.context["state"].restored
    both.get(url, {"r_clear": 1})
    page = both.get(url)
    assert page.context["r_q"] == "" and {r.team.name for r in page.context["rows"]} == {"Gamma"}

    tab = fresh()
    reviewers = reverse("documents:reviewers", kwargs={"slug": tournament.slug})
    tab.get(reviewers, {"league": ls.pk, "document": ""})
    restored = tab.get(reviewers).context["state"]
    assert restored.restored and [lg.pk for lg in restored.values["league"]] == [ls.pk]
    assert not tab.get(reviewers, {"clear": 1}).context["state"].values
    assert not tab.get(reviewers).context["state"].restored


def test_pending_reviewers_lists_only_unfinished(world):
    from documents.models import Review, ReviewAssignment, ReviewBlock, Reviewer, ReviewQuestion
    from documents.submissions import pending_reviewers

    alpha, beta, _gamma = world["teams"]
    league = world["se"]
    first = _hand_in(alpha, "tdp")
    second = _hand_in(beta, "tdp")
    config = first.document
    block = ReviewBlock.objects.filter(document=config).first()
    question = ReviewQuestion.objects.filter(review_block=block).first()
    done_user, open_user = UserFactory(), UserFactory()
    for user in (done_user, open_user):
        ReviewAssignment.objects.create(
            review_block=block, reviewer=Reviewer.objects.create(user=user, league=league)
        )
    when = datetime.datetime(2027, 3, 2, tzinfo=datetime.UTC)
    for submission in (first, second):
        Review.objects.create(
            submission=submission,
            reviewer=done_user,
            scores={str(question.pk): 1},
            submitted_at=when,
        )
    Review.objects.create(
        submission=first, reviewer=open_user, scores={str(question.pk): 1}, submitted_at=when
    )
    Review.objects.create(submission=second, reviewer=open_user, scores={str(question.pk): 1})

    pending = pending_reviewers(world["tournament"], [league])

    assert pending == {open_user: [(beta, config)]}
    assert pending_reviewers(world["tournament"], [world["ls"]]) == {}
