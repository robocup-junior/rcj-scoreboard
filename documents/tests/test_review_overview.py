"""The organizer's Open view of one team's hand-in: every reviewer's scores and comments."""

from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core.models import TournamentMembership
from core.tests.factories import TeamFactory, TournamentFactory, UserFactory, make_rescue_league
from documents.models import Review, ReviewAssignment, Submission
from documents.tests.factories import (
    DocumentFactory,
    ReviewBlockFactory,
    ReviewerFactory,
    ReviewFactory,
    ReviewQuestionFactory,
    SubmissionFactory,
    assign_reviewer,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def world():
    tournament = TournamentFactory()
    league = make_rescue_league(tournament)
    config = DocumentFactory(league=league, name="TDP", requirement="required")
    block = ReviewBlockFactory(document=config, title="Design")
    question = ReviewQuestionFactory(
        review_block=block, title="Is it clear?", scale_least=1, scale_most=6
    )
    team = TeamFactory(league=league, name="Alpha")
    submission = SubmissionFactory(
        team=team, document=config, submitted_at=timezone.now() - timedelta(hours=1)
    )
    host = UserFactory()
    TournamentMembership.objects.create(user=host, tournament=tournament, role="host")
    return {
        "tournament": tournament,
        "league": league,
        "config": config,
        "block": block,
        "question": question,
        "team": team,
        "submission": submission,
        "host": host,
    }


def _reviewer(world, name):
    reviewer = ReviewerFactory(league=world["league"])
    reviewer.user.first_name = name
    # Columns are ordered by email; factory emails carry a sequence number ("user9" > "user10").
    reviewer.user.email = f"{name.lower()}@example.test"
    reviewer.user.save(update_fields=["first_name", "email"])
    assign_reviewer(world["block"], reviewer)
    return reviewer


def _review(world, reviewer, score, **fields):
    fields.setdefault("submitted_at", timezone.now())
    return ReviewFactory(
        submission=world["submission"],
        reviewer=reviewer.user,
        scores={str(world["question"].id): score},
        reviewed_version=world["submission"].submitted_version(),
        **fields,
    )


def _url(world, team=None, page="overview"):
    return reverse(
        f"documents:review_{page}",
        kwargs={
            "slug": world["tournament"].slug,
            "abbrev": world["league"].abbrev,
            "pk": world["config"].pk,
            "team_pk": (team or world["team"]).pk,
        },
    )


def test_open_lists_every_reviewers_scores_and_comments(client, world):
    ada, bob = _reviewer(world, "Ada"), _reviewer(world, "Bob")
    _review(world, ada, 4, comments={str(world["block"].id): "Clear diagrams", "overall": "Good"})
    _review(world, bob, 6, comments={str(world["block"].id): "Missing sensors"})
    client.force_login(world["host"])

    response = client.get(_url(world))

    assert response.status_code == 200
    html = response.content.decode()
    for text in ("Ada", "Bob", "Is it clear?", "Clear diagrams", "Missing sensors", "Good"):
        assert text in html
    (block,) = response.context["score_blocks"]
    (row,) = block["questions"]
    assert [cell["value"] for cell in row["cells"]] == [4, 6]
    assert row["average"] == 5


def test_open_shows_draft_and_submitted_reviews_with_state(client, world):
    ada, bob, cy = _reviewer(world, "Ada"), _reviewer(world, "Bob"), _reviewer(world, "Cy")
    _review(world, ada, 4)
    _review(world, bob, 2, submitted_at=None)
    client.force_login(world["host"])

    response = client.get(_url(world))

    states = {c["name"]: c["progress"].state for c in response.context["columns"]}
    assert states == {"Ada": "submitted", "Bob": "in_progress", "Cy": "not_started"}
    assert cy.user.pk in {c["user"].pk for c in response.context["columns"]}
    (row,) = response.context["score_blocks"][0]["questions"]
    # the average counts the submitted review only
    assert row["average"] == 4


def test_open_greys_uncounted_reviews_with_reason(client, world):
    ada, bob, cy = _reviewer(world, "Ada"), _reviewer(world, "Bob"), _reviewer(world, "Cy")
    _review(world, ada, 4)
    _review(world, bob, 6, conflict_declared_at=timezone.now(), conflict_reason="Mentor")
    _review(world, cy, 6, unassigned_at=timezone.now())
    ReviewAssignment.objects.filter(reviewer=cy).delete()
    client.force_login(world["host"])

    response = client.get(_url(world))

    columns = {c["name"]: c for c in response.context["columns"]}
    assert columns["Ada"]["reason"] == ""
    assert "Mentor" in columns["Bob"]["reason"]
    assert columns["Cy"]["reason"] == "No longer assigned to this team"
    (row,) = response.context["score_blocks"][0]["questions"]
    assert row["average"] == 4
    html = response.content.decode()
    assert "Conflict declared" in html and "Clear conflict" in html
    assert "is-uncounted" in html


def test_reviewer_and_team_contact_cannot_open(client, world):
    reviewer = _reviewer(world, "Ada")
    _review(world, reviewer, 4)
    client.force_login(reviewer.user)
    assert client.get(_url(world)).status_code in (403, 404)
    client.logout()
    assert client.get(_url(world)).status_code in (302, 403, 404)
    stranger = UserFactory()
    client.force_login(stranger)
    assert client.get(_url(world)).status_code in (403, 404)


def test_open_draft_only_team_404(client, world):
    other = TeamFactory(league=world["league"], name="Bravo")
    SubmissionFactory(team=other, document=world["config"], submitted_at=None)
    client.force_login(world["host"])
    assert client.get(_url(world, team=other)).status_code == 404
    third = TeamFactory(league=world["league"], name="Charlie")
    assert client.get(_url(world, team=third)).status_code == 404


def test_open_writes_nothing(client, world):
    reviewer = _reviewer(world, "Ada")
    _review(world, reviewer, 4)
    client.force_login(world["host"])
    before = (Review.objects.count(), Submission.objects.count())
    with CaptureQueriesContext(connection) as queries:
        assert client.get(_url(world)).status_code == 200
    assert (Review.objects.count(), Submission.objects.count()) == before
    writes = [
        q["sql"]
        for q in queries
        if q["sql"].split(None, 1)[0].upper() in {"INSERT", "UPDATE", "DELETE"}
        and "django_session" not in q["sql"]
    ]
    assert writes == []


def test_status_row_has_open_link_and_hub_review_button_targets_status(client, world):
    SubmissionFactory(
        team=TeamFactory(league=world["league"], name="Bravo"),
        document=world["config"],
        submitted_at=None,
    )
    client.force_login(world["host"])
    slug = world["tournament"].slug

    status = client.get(reverse("documents:submissions", kwargs={"slug": slug})).content.decode()
    assert status.count(f'href="{_url(world)}"') == 1
    assert status.count(">Open</a>") == 1

    hub = client.get(reverse("documents:hub", kwargs={"slug": slug})).content.decode()
    assert (
        reverse("documents:submissions", kwargs={"slug": slug})
        + f"?league={world['league'].pk}&amp;item=TDP"
    ) in hub


def test_average_trims_highest_and_lowest_like_scoring(client, world):
    from decimal import Decimal

    from documents.scoring import compute_document_scores

    for name, score in zip("ABCDE", (1, 2, 3, 4, 6), strict=True):
        _review(world, _reviewer(world, name), score)
    client.force_login(world["host"])

    response = client.get(_url(world))

    (row,) = response.context["score_blocks"][0]["questions"]
    assert row["average"] == Decimal(9) / 3  # 2, 3, 4 left after the trim
    assert response.context["totals"]["average"] == row["average"]
    scores = compute_document_scores(world["config"])
    assert scores[world["team"].pk]["reviewed"]


def test_review_of_a_user_who_lost_the_reviewer_role_is_not_counted(client, world):
    ada, bob = _reviewer(world, "Ada"), _reviewer(world, "Bob")
    _review(world, ada, 4)
    _review(world, bob, 6)
    bob.delete()
    client.force_login(world["host"])

    response = client.get(_url(world))

    columns = {c["name"]: c for c in response.context["columns"]}
    assert columns["Bob"]["reason"] == "No longer a reviewer"
    (row,) = response.context["score_blocks"][0]["questions"]
    assert row["average"] == 4


def test_queries_do_not_grow_with_the_number_of_reviewers(client, world):
    client.force_login(world["host"])
    _review(world, _reviewer(world, "A"), 3)

    def count():
        with CaptureQueriesContext(connection) as queries:
            assert client.get(_url(world)).status_code == 200
        return len(queries)

    one = count()
    for name in "BCDE":
        _review(world, _reviewer(world, name), 4)
    assert count() == one


def test_organizer_who_does_not_review_cannot_score(client, world):
    client.force_login(world["host"])
    assert client.get(_url(world, page="team")).status_code == 403
    for page in ("save", "submit", "conflict", "ask_reopen"):
        assert client.post(_url(world, page=page), {}).status_code == 403


def test_status_points_equal_the_open_total_and_the_ranking_with_five_reviewers(client, world):
    from documents.scoring import compute_document_scores
    from documents.submissions import submission_rows

    for name, score in zip("ABCDE", (1, 2, 3, 4, 6), strict=True):
        _review(world, _reviewer(world, name), score)
    client.force_login(world["host"])

    opened = client.get(_url(world)).context["totals"]["average"]
    (row,) = [
        r
        for r in submission_rows(world["tournament"], [world["league"]])
        if r.team == world["team"]
    ]
    assert row.points == opened == 3
    assert row.reviews_counted == 5 and row.trimmed
    assert compute_document_scores(world["config"])[world["team"].pk]["reviewed"]
    status = client.get(
        reverse("documents:submissions", kwargs={"slug": world["tournament"].slug})
    ).content.decode()
    assert "From 5 counted reviews; highest and lowest dropped" in status


def test_open_total_is_after_the_late_penalty_like_status(client, world):
    from documents.submissions import submission_rows

    for name, score in zip("ABC", (2, 4, 6), strict=True):
        _review(world, _reviewer(world, name), score)
    world["submission"].penalty_percent = 50
    world["submission"].save()
    client.force_login(world["host"])

    response = client.get(_url(world))
    totals = response.context["totals"]
    (row,) = [
        r
        for r in submission_rows(world["tournament"], [world["league"]])
        if r.team == world["team"]
    ]
    assert totals["raw"] == row.raw_points == 4
    assert totals["average"] == row.points == 2
    assert "4 before the 50% late penalty" in response.content.decode()
