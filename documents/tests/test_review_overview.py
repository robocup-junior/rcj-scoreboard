"""The organizer's Open view of one team's hand-in: every reviewer's scores and comments."""

from datetime import timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from core.models import TournamentMembership
from core.tests.factories import TeamFactory, TournamentFactory, UserFactory, make_rescue_league
from documents.graphs.rubric import scores_for_document
from documents.models import Review, ReviewAssignment, Submission
from documents.submissions import submission_rows
from documents.tests.factories import (
    DocumentFactory,
    ReviewBlockFactory,
    ReviewerFactory,
    ReviewFactory,
    ReviewQuestionFactory,
    SubmissionFactory,
    assign_reviewer,
)
from tests.world import module_world

pytestmark = pytest.mark.django_db


def build_world():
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


world = module_world(build_world)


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


def _columns(response):
    return {c["name"]: c for c in response.context["columns"]}


def test_open_shows_every_reviewer_with_state_and_says_why_a_review_is_not_counted(client, world):
    """Slow: one world, then reviewers added in states (submitted, draft, not started, conflict,
    unassigned, lost role) and the page read after each step."""
    ada, bob = _reviewer(world, "Ada"), _reviewer(world, "Bob")
    _review(world, ada, 4, comments={str(world["block"].id): "Clear diagrams", "overall": "Good"})
    bob_review = _review(world, bob, 6, comments={str(world["block"].id): "Missing sensors"})
    client.force_login(world["host"])
    before = (Review.objects.count(), Submission.objects.count())

    with CaptureQueriesContext(connection) as queries:
        response = client.get(_url(world))

    assert response.status_code == 200
    html = response.content.decode()
    for text in ("Ada", "Bob", "Is it clear?", "Clear diagrams", "Missing sensors", "Good"):
        assert text in html
    (block,) = response.context["score_blocks"]
    (row,) = block["questions"]
    assert [cell["value"] for cell in row["cells"]] == [4, 6]
    assert response.context["totals"]["average"] == 5
    assert row["average"] == 5
    assert (Review.objects.count(), Submission.objects.count()) == before
    writes = [
        q["sql"]
        for q in queries
        if q["sql"].split(None, 1)[0].upper() in {"INSERT", "UPDATE", "DELETE"}
        and "django_session" not in q["sql"]
    ]
    assert writes == [], "opening writes nothing"

    cy, dan = _reviewer(world, "Cy"), _reviewer(world, "Dan")
    _review(world, dan, 2, submitted_at=None)
    response = client.get(_url(world))
    states = {name: c["progress"].state for name, c in _columns(response).items()}
    assert states == {
        "Ada": "submitted",
        "Bob": "submitted",
        "Cy": "not_started",
        "Dan": "in_progress",
    }
    assert response.context["totals"]["average"] == 5, "the total counts submitted reviews only"

    bob_review.conflict_declared_at = timezone.now()
    bob_review.conflict_reason = "Mentor"
    bob_review.save()
    _review(world, cy, 6, unassigned_at=timezone.now())
    ReviewAssignment.objects.filter(reviewer=cy).delete()
    eve = _reviewer(world, "Eve")
    _review(world, eve, 6)
    eve.delete()
    response = client.get(_url(world))
    columns = _columns(response)
    assert columns["Ada"]["reason"] == ""
    assert "Mentor" in columns["Bob"]["reason"]
    assert columns["Cy"]["reason"] == "No longer assigned to this team"
    assert columns["Eve"]["reason"] == "No longer a reviewer"
    assert response.context["totals"]["average"] == 4
    html = response.content.decode()
    assert "Conflict declared" in html and "Clear conflict" in html
    assert "is-uncounted" in html

    def count():
        with CaptureQueriesContext(connection) as queries:
            assert client.get(_url(world)).status_code == 200
        return len(queries)

    one = count()
    for name in "FGHI":
        _review(world, _reviewer(world, name), 4)
    assert count() == one, "queries do not grow with the number of reviewers"


def test_open_is_for_organizers_of_a_handed_in_team_only(client, world):
    reviewer = _reviewer(world, "Ada")
    _review(world, reviewer, 4)
    other = TeamFactory(league=world["league"], name="Bravo")
    SubmissionFactory(team=other, document=world["config"], submitted_at=None)
    third = TeamFactory(league=world["league"], name="Charlie")
    client.force_login(reviewer.user)
    assert client.get(_url(world)).status_code in (403, 404)
    client.logout()
    assert client.get(_url(world)).status_code in (302, 403, 404)
    client.force_login(UserFactory())
    assert client.get(_url(world)).status_code in (403, 404)

    client.force_login(world["host"])
    assert client.get(_url(world, team=other)).status_code == 404, "a draft only"
    assert client.get(_url(world, team=third)).status_code == 404, "nothing handed in"
    # An organizer who does not review cannot score.
    assert client.get(_url(world, page="team")).status_code == 403
    for page in ("save", "submit", "conflict", "ask_reopen"):
        assert client.post(_url(world, page=page), {}).status_code == 403

    # The Status row has the Open link, and the hub's review button targets Status.
    slug = world["tournament"].slug
    status = client.get(reverse("documents:submissions", kwargs={"slug": slug})).content.decode()
    assert status.count(f'href="{_url(world)}"') == 1
    assert status.count(">Open</a>") == 1
    hub = client.get(reverse("documents:hub", kwargs={"slug": slug})).content.decode()
    assert (
        reverse("documents:submissions", kwargs={"slug": slug})
        + f"?league={world['league'].pk}&amp;item=TDP"
    ) in hub


def test_status_points_equal_the_open_total_the_graph_score_and_the_late_penalty(client, world):
    for name, score in zip("ABCDE", (1, 2, 3, 4, 6), strict=True):
        _review(world, _reviewer(world, name), score)
    client.force_login(world["host"])

    def row():
        (found,) = [
            r
            for r in submission_rows(world["tournament"], [world["league"]])
            if r.team == world["team"]
        ]
        return found

    opened = client.get(_url(world)).context["totals"]["average"]
    # The bundled graph drops the highest and the lowest of five: (2 + 3 + 4) / 3.
    assert (
        row().points
        == opened
        == scores_for_document(world["config"])[world["team"].pk]["score"]
        == 3
    )
    assert row().reviews_counted == 5

    world["submission"].penalty_percent = 50
    world["submission"].save()
    response = client.get(_url(world))
    totals = response.context["totals"]
    assert totals["average"] == row().points == 1.5
    assert totals["raw"] == row().raw_points == 3 and row().penalty_percent == 50
    assert "3 before the 50% late penalty" in response.content.decode()
