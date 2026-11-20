"""Comments on a review (one per rubric block, plus an overall one) are the reviewer's notes for
the organisers: they autosave, come back on the reviewer's own page and show on the Status tab to
hosts only."""

import json

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import TournamentMembership
from core.tests.factories import (
    TeamFactory,
    TournamentFactory,
    UserFactory,
    add_staff,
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
    portal_home_url,
    post_review_submit,
    team_contact,
    team_document_url,
)

pytestmark = pytest.mark.django_db

SECRET = "Secret remark about the robot"


@pytest.fixture
def world():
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


def _url(world, page):
    return reverse(
        f"documents:review_{page}",
        kwargs={
            "slug": world["tournament"].slug,
            "abbrev": world["league"].abbrev,
            "pk": world["config"].pk,
            "team_pk": world["team"].pk,
        },
    )


def _save(client, world, key, value):
    return client.post(
        _url(world, "save"),
        json.dumps({"kind": "comment", "key": str(key), "value": value}),
        content_type="application/json",
    )


def _status(client, world):
    return client.get(reverse("documents:submissions", kwargs={"slug": world["tournament"].slug}))


def _host(world):
    user = UserFactory()
    TournamentMembership.objects.create(user=user, tournament=world["tournament"], role="host")
    return user


def _write_comments(client, world):
    client.force_login(world["user"])
    assert (
        _save(client, world, world["blocks"][1].id, "Second <b>block</b>\nline").status_code == 200
    )
    assert _save(client, world, world["blocks"][0].id, SECRET).status_code == 200
    assert _save(client, world, "overall", "Overall note").status_code == 200
    client.logout()


def test_comment_autosaves_and_reloads_in_reviewer_page(client, world):
    client.force_login(world["user"])
    block = world["blocks"][0]
    page = client.get(_url(world, "team")).content.decode()
    assert "Comment (only organizers see it)" in page and "Overall comment" in page
    assert f'data-review-comment="{block.id}"' in page and 'data-review-comment="overall"' in page
    assert _save(client, world, block.id, SECRET).status_code == 200
    assert _save(client, world, "overall", "Overall note").status_code == 200
    page = client.get(_url(world, "team")).content.decode()
    assert SECRET in page and "Overall note" in page
    assert "Comments (" not in page


def test_comment_not_in_other_reviewers_page_or_html(client, world):
    _write_comments(client, world)
    client.force_login(world["other"])
    page = client.get(_url(world, "team")).content.decode()
    assert SECRET not in page and "Overall note" not in page
    assert (
        client.get(
            reverse("documents:my_reviews", kwargs={"slug": world["tournament"].slug})
        ).status_code
        == 200
    )


def test_comment_not_visible_to_team_contact(client, world):
    _write_comments(client, world)
    contact = team_contact(world["team"])
    client.force_login(contact)
    for url in (
        portal_home_url(world["tournament"], world["team"]),
        team_document_url(world["tournament"], world["team"], world["config"]),
        team_document_url(world["tournament"], world["team"], world["config"], name="answer"),
        reverse(
            "portal:documents",
            kwargs={"slug": world["tournament"].slug, "team_pk": world["team"].pk},
        ),
    ):
        body = client.get(url).content.decode()
        assert SECRET not in body and "Overall note" not in body


def test_status_shows_comments_to_host_only(client, world):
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
    staff = add_staff(world["tournament"], "soccer.scorekeeper")
    for user in (staff, world["user"], world["other"]):
        client.force_login(user)
        response = _status(client, world)
        assert SECRET not in response.content.decode()


def test_status_omits_empty_comments(client, world):
    client.force_login(world["user"])
    _save(client, world, "overall", "   ")
    _save(client, world, world["blocks"][0].id, "x")
    _save(client, world, world["blocks"][0].id, "")
    client.force_login(_host(world))
    assert "Comments (" not in _status(client, world).content.decode()


def test_comment_length_limit_400(client, world):
    client.force_login(world["user"])
    response = _save(client, world, "overall", "x" * 5001)
    assert response.status_code == 400 and response.json()["error"]
    assert _save(client, world, "overall", "x" * 5000).status_code == 200
    assert Review.objects.get().comments["overall"] == "x" * 5000


def test_comment_with_html_is_escaped_on_status(client, world):
    _write_comments(client, world)
    client.force_login(_host(world))
    page = _status(client, world).content.decode()
    assert "Second &lt;b&gt;block&lt;/b&gt;<br>line" in page
    assert "<b>block</b>" not in page


def test_comment_survives_reopen_and_resubmit(client, world):
    client.force_login(world["user"])
    for block in world["blocks"]:
        score = {"kind": "score", "key": str(block.questions.get().id), "value": 4}
        response = client.post(
            _url(world, "save"), json.dumps(score), content_type="application/json"
        )
        assert response.status_code == 200
    assert _save(client, world, world["blocks"][0].id, SECRET).status_code == 200
    assert _save(client, world, world["blocks"][1].id, "Second note").status_code == 200
    assert _save(client, world, "overall", "Overall note").status_code == 200
    submission = Submission.objects.get()
    assert post_review_submit(client, _url(world, "submit"), submission).status_code == 200

    # The team hands in a newer version: the review reopens, comments untouched.
    version = submission.record_version(at=timezone.now())
    assert reopen_reviews(submission, version) == 1
    review = Review.objects.get()
    assert review.submitted_at is None
    assert SECRET in client.get(_url(world, "team")).content.decode()

    assert post_review_submit(client, _url(world, "submit"), submission).status_code == 200
    review.refresh_from_db()
    assert review.submitted_at is not None
    assert review.comments["overall"] == "Overall note"
    assert review.comments[str(world["blocks"][0].id)] == SECRET
    assert SECRET in client.get(_url(world, "team")).content.decode()
    client.force_login(_host(world))
    page = _status(client, world).content.decode()
    assert "Comments (3)" in page and SECRET in page
