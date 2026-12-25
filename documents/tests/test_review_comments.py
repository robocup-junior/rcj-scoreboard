"""Comments on a review (one per rubric block, plus an overall one) are the reviewer's notes for
the organisers: they autosave, come back on the reviewer's own page and show on the Status tab to
hosts only."""

import pytest
from django.utils import timezone

from core.tests.factories import (
    TeamFactory,
    TournamentFactory,
    make_rescue_league,
)
from documents.models import Review, ReviewAssignment, Submission
from documents.review_changes import reopen_reviews
from documents.tests.factories import (
    DocumentFactory,
    ReviewBlockFactory,
    ReviewerFactory,
    ReviewQuestionFactory,
    SubmissionFactory,
    post_review_submit,
    team_contact,
    team_document_url,
)
from tests.helpers import make_caller, post_json, url
from tests.world import module_world

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]

SECRET = "Secret remark about the robot"


def build_world():
    tournament = TournamentFactory()
    league = make_rescue_league(tournament)
    config = DocumentFactory(league=league, name="TDP", requirement="required")
    first = ReviewBlockFactory(document=config, title="Design", order=1)
    second = ReviewBlockFactory(document=config, title="Strategy", order=2)
    for block in (first, second):
        ReviewQuestionFactory(review_block=block, scale_least=1, scale_most=6)
    team = TeamFactory(league=league, name="Alpha")
    SubmissionFactory(team=team, document=config, submitted_at=timezone.now())
    reviewer = ReviewerFactory(league=league)
    other = ReviewerFactory(league=league)
    for who in (reviewer, other):
        for block in (first, second):
            ReviewAssignment.objects.create(review_block=block, reviewer=who)
    return {
        "tournament": tournament,
        "league": league,
        "config": config,
        "blocks": (first, second),
        "team": team,
        "user": reviewer.user,
        "other": other.user,
    }


world = module_world(build_world)


def _url(world, page):
    return url(f"documents:review_{page}", world["config"], world["team"])


def _save(client, world, key, value):
    return post_json(
        client, _url(world, "save"), {"kind": "comment", "key": str(key), "value": value}
    )


def _status(client, world):
    return client.get(url("documents:submissions", world["tournament"]))


def _host(world):
    user = make_caller("host", world["tournament"])
    return user


def _write_comments(client, world):
    client.force_login(world["user"])
    assert (
        _save(client, world, world["blocks"][1].id, "Second <b>block</b>\nline").status_code == 200
    )
    assert _save(client, world, world["blocks"][0].id, SECRET).status_code == 200
    assert _save(client, world, "overall", "Overall note").status_code == 200
    client.logout()


@pytest.mark.sweep
def test_a_comment_autosaves_is_the_reviewers_own_and_never_reaches_the_team(client, world):
    client.force_login(world["user"])
    block = world["blocks"][0]
    assert _save(client, world, block.id, SECRET).status_code == 200
    assert _save(client, world, "overall", "Overall note").status_code == 200
    page = client.get(_url(world, "team")).content.decode()
    assert SECRET in page and "Overall note" in page
    assert "Comments (" not in page
    response = _save(client, world, "overall", "x" * 5001)
    assert response.status_code == 400 and response.json()["error"]
    assert _save(client, world, "overall", "x" * 5000).status_code == 200
    assert Review.objects.get().comments["overall"] == "x" * 5000
    assert _save(client, world, "overall", "Overall note").status_code == 200

    client.force_login(world["other"])
    page = client.get(_url(world, "team")).content.decode()
    assert SECRET not in page and "Overall note" not in page
    my_reviews = url("documents:my_reviews", world["tournament"])
    assert client.get(my_reviews).status_code == 200

    client.force_login(team_contact(world["team"]))
    for page_url in (
        team_document_url(world["tournament"], world["team"], world["config"]),
        team_document_url(world["tournament"], world["team"], world["config"], name="answer"),
    ):
        body = client.get(page_url).content.decode()
        assert SECRET not in body and "Overall note" not in body


def test_the_status_tab_shows_comments_to_hosts_only_and_a_reopen_keeps_them(client, world):
    client.force_login(world["other"])
    _save(client, world, "overall", "   ")
    _save(client, world, world["blocks"][0].id, "x")
    _save(client, world, world["blocks"][0].id, "")
    client.force_login(_host(world))
    assert "Comments (" not in _status(client, world).content.decode(), "empty comments"

    _write_comments(client, world)
    client.force_login(_host(world))
    page = _status(client, world).content.decode()
    assert "Comments (3)" in page
    assert SECRET in page and "Overall note" in page and "Overall" in page
    # rubric order: Design, Strategy, then the overall comment
    assert (
        page.index("Design</strong>")
        < page.index("Strategy</strong>")
        < page.index("Overall</strong>")
    )
    assert "Second &lt;b&gt;block&lt;/b&gt;<br>line" in page
    assert "<b>block</b>" not in page
    staff = make_caller("soccer.inspector", world["tournament"])
    for user in (staff, world["user"]):
        client.force_login(user)
        assert SECRET not in _status(client, world).content.decode()

    # Submitted, then the team hands in a newer version: the review reopens, comments untouched.
    client.force_login(world["user"])
    for block in world["blocks"]:
        score = {"kind": "score", "key": str(block.questions.get().id), "value": 4}
        response = post_json(client, _url(world, "save"), score)
        assert response.status_code == 200
    submission = Submission.objects.get()
    assert post_review_submit(client, _url(world, "submit"), submission).status_code == 200
    version = submission.record_version(at=timezone.now())
    assert reopen_reviews(submission, version, reviewer_ids=[world["user"].pk]) == 1
    review = Review.objects.get(reviewer=world["user"])
    assert review.submitted_at is None
    assert SECRET in client.get(_url(world, "team")).content.decode()

    assert post_review_submit(client, _url(world, "submit"), submission).status_code == 200
    review.refresh_from_db()
    assert review.submitted_at is not None
    assert review.comments["overall"] == "Overall note"
    assert review.comments[str(world["blocks"][0].id)] == SECRET
