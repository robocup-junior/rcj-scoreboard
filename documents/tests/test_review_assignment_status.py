"""Reviewer assignment on the Reviewers tab and per-reviewer progress on the Status tab."""

import pytest
from django.contrib.messages import get_messages
from django.urls import reverse
from django.utils import timezone

from core.models import TournamentMembership
from core.tests.factories import (
    LeagueFactory,
    TeamFactory,
    TournamentFactory,
    UserFactory,
    add_member,
    add_staff,
)
from documents.models import ReviewAssignment, Submission
from documents.submissions import submission_rows
from documents.tests.factories import (
    DocumentFactory,
    ReviewAssignmentFactory,
    ReviewBlockFactory,
    ReviewerFactory,
    ReviewFactory,
    ReviewQuestionFactory,
)
from tests.world import module_world

pytestmark = pytest.mark.django_db


def build_world():
    """A soccer league with one document of two sections, a reviewer, three teams and a host."""
    tournament = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=tournament, league_type="soccer")
    document = DocumentFactory(league=league, name="Team description paper")
    return {
        "tournament": tournament,
        "league": league,
        "document": document,
        "blocks": [ReviewBlockFactory(document=document) for _ in range(2)],
        "reviewer": ReviewerFactory(league=league),
        "teams": [TeamFactory(league=league) for _ in range(3)],
        "host": add_member(tournament, TournamentMembership.Role.HOST),
    }


world = module_world(build_world)


def _tab(tournament):
    """The Reviewers tab, where reviewers are assigned."""
    return reverse("documents:reviewers", kwargs={"slug": tournament.slug})


def _messages(resp):
    return [str(m) for m in get_messages(resp.wsgi_request)]


def _rows():
    return set(ReviewAssignment.objects.values_list("review_block_id", "reviewer_id", "team_id"))


def test_assigning_and_removing_a_reviewer_on_the_tab(client, world):
    """Slow: one world, then add and remove walked through in order (a post and a check each)."""
    tournament, document, blocks = world["tournament"], world["document"], world["blocks"]
    reviewer, teams = world["reviewer"], world["teams"]
    tab = _tab(tournament)
    second = ReviewerFactory(league=world["league"])
    kept = ReviewAssignmentFactory(
        review_block=ReviewBlockFactory(document=DocumentFactory(league=world["league"])),
        reviewer=reviewer,
        team=teams[0],
    )  # another document's row stays through every removal below
    mine = ReviewAssignmentFactory(review_block=blocks[0], reviewer=reviewer)

    # Another sport's committee may neither remove nor assign on this document.
    client.force_login(add_staff(tournament, "rescue.committee"))
    body = {"action": "remove", "document": document.pk, "reviewer": reviewer.pk}
    assert client.post(tab, body).status_code == 403
    assert ReviewAssignment.objects.filter(pk=mine.pk).exists()
    add = {"action": "add", "document": document.pk, "reviewer": [second.pk]}
    assert client.post(tab, add).status_code == 403
    assert ReviewAssignment.objects.count() == 2
    assert document not in client.get(tab).context["documents"]
    mine.delete()

    client.force_login(world["host"])
    # Some teams ticked: a row for every section and team.
    resp = client.post(tab, {**add, "reviewer": [reviewer.pk], "team": [teams[0].pk, teams[1].pk]})
    assert resp.status_code == 302 and f"document={document.pk}" in resp["Location"]
    team_rows = {(b.pk, reviewer.pk, t.pk) for b in blocks for t in teams[:2]}
    assert _rows() == team_rows | {(kept.review_block_id, reviewer.pk, teams[0].pk)}

    # No team ticked: an all-teams row on every section, for every reviewer ticked.
    resp = client.post(tab, {**add, "reviewer": [reviewer.pk, second.pk]})
    assert any("Added 2 assignment(s)" in m for m in _messages(resp))
    everyone = {(b.pk, r.pk, None) for b in blocks for r in (reviewer, second)}
    assert _rows() >= team_rows | everyone
    resp = client.post(tab, {**add, "reviewer": [reviewer.pk]})
    assert any("already exists" in m for m in _messages(resp))
    assert len(_rows()) == len(team_rows | everyone) + 1, "no second row"

    # Remove one team: its rows go on every section.
    client.post(tab, {**body, "team": teams[0].pk})
    assert _rows() == (
        team_rows | everyone | {(kept.review_block_id, reviewer.pk, teams[0].pk)}
    ) - {(b.pk, reviewer.pk, teams[0].pk) for b in blocks}
    # Remove "all teams": the team rows stay.
    client.post(tab, {**body, "team": "all"})
    assert (blocks[0].pk, reviewer.pk, None) not in _rows()
    assert (blocks[0].pk, reviewer.pk, teams[1].pk) in _rows()
    assert (blocks[0].pk, second.pk, None) in _rows()
    # Remove without a team: every row of the reviewer on this document, none on another.
    client.post(tab, body)
    assert not ReviewAssignment.objects.filter(review_block__document=document, reviewer=reviewer)
    assert ReviewAssignment.objects.filter(pk=kept.pk).exists()
    assert ReviewAssignment.objects.filter(reviewer=second).count() == 2
    # What is gone is gone.
    resp = client.post(tab, {**body, "team": teams[0].pk})
    assert _messages(resp)[-1] == "That assignment no longer exists."


def _unpack(world):
    return (
        world["league"],
        world["document"],
        world["blocks"],
        world["reviewer"],
        world["teams"],
    )


def test_the_tab_lists_who_reviews_which_team_of_the_filtered_document(client, world):
    tournament = world["tournament"]
    league, document, blocks, reviewer, teams = _unpack(world)
    other = DocumentFactory(league=league, name="Poster")
    for block in blocks:  # one row per section, listed once
        ReviewAssignmentFactory(review_block=block, reviewer=reviewer, team=teams[0])
        ReviewAssignmentFactory(review_block=block, reviewer=reviewer, team=teams[1])
    ReviewAssignmentFactory(review_block=ReviewBlockFactory(document=other), reviewer=reviewer)
    client.force_login(world["host"])

    page = client.get(_tab(tournament), {"document": document.pk})

    (row,) = page.context["assignments"]
    assert row["document"] == document and row["reviewer"] == reviewer
    assert [entry["team"] for entry in row["teams"]] == [teams[0], teams[1]]
    assert not row["all_teams"]
    assert teams[0].name in page.content.decode()
    # The document is the user's saved filter now: a bare visit restores it, clearing drops it.
    assert len(client.get(_tab(tournament)).context["assignments"]) == 1
    cleared = client.get(_tab(tournament), {"clear": 1})
    assert len(cleared.context["assignments"]) == 2


def test_status_rows_count_reviewers_and_tell_each_ones_progress(client, world):
    tournament = world["tournament"]
    league, document, blocks, _reviewer, teams = _unpack(world)
    team = teams[0]
    questions = [ReviewQuestionFactory(review_block=b) for b in blocks for _ in range(2)]
    submission = Submission.objects.create(
        team=team, document=document, answers={}, submitted_at=timezone.now()
    )
    reviewers = [
        ReviewerFactory(league=league, user=UserFactory(email=f"r{i}@x.test")) for i in range(3)
    ]
    for reviewer in reviewers:
        for block in blocks:
            ReviewAssignmentFactory(review_block=block, reviewer=reviewer)
    done_at = timezone.now()
    ReviewFactory(
        submission=submission,
        reviewer=reviewers[0].user,
        scores={str(q.pk): 4 for q in questions},
        submitted_at=done_at,
    )
    ReviewFactory(
        submission=submission, reviewer=reviewers[1].user, scores={str(questions[0].pk): 2}
    )
    client.force_login(world["host"])

    (row,) = [
        r
        for r in submission_rows(tournament, [league], with_reviewers=True)
        if r.team == team and r.config == document
    ]

    assert (row.reviewers_done, row.reviewers_expected, row.reviewers_missing) == (1, 3, True)
    done, halfway, untouched = row.reviewers
    assert (done.state, done.submitted_at) == ("submitted", done_at)
    assert (halfway.state, halfway.answered, halfway.total) == ("in_progress", 1, 4)
    assert (untouched.state, untouched.answered) == ("not_started", 0)
    page = client.get(reverse("documents:submissions", kwargs={"slug": tournament.slug}))
    html = page.content.decode()
    assert "1 of 3 done" in html and "1 of 4 answered" in html
    assert "Not started" in html and "Done " in html


def test_status_lists_what_each_reviewer_is_to_review_and_how_far_they_are(client, world):
    tournament = world["tournament"]
    league, document, blocks, _reviewer, teams = _unpack(world)
    blocks = blocks[:1]
    question = ReviewQuestionFactory(review_block=blocks[0])
    submissions = [
        Submission.objects.create(
            team=team, document=document, answers={}, submitted_at=timezone.now()
        )
        for team in teams[:2]  # the third team has not handed in
    ]
    everyone = ReviewerFactory(league=league, user=UserFactory(email="a@x.test"))
    one_team = ReviewerFactory(league=league, user=UserFactory(email="b@x.test"))
    ReviewAssignmentFactory(review_block=blocks[0], reviewer=everyone)
    ReviewAssignmentFactory(review_block=blocks[0], reviewer=one_team, team=teams[0])
    ReviewFactory(
        submission=submissions[0],
        reviewer=everyone.user,
        scores={str(question.pk): 3},
        submitted_at=timezone.now(),
    )
    client.force_login(world["host"])
    url = reverse("documents:submissions", kwargs={"slug": tournament.slug})

    table = client.get(url).context["reviewer_table"]

    first, second = table
    assert first["reviewer"] == everyone.user
    assert {line["row"].team for line in first["lines"]} == set(teams[:2])
    assert (first["done"], first["total"], first["left"]) == (1, 2, 1)
    assert second["reviewer"] == one_team.user
    assert [line["progress"].state for line in second["lines"]] == ["not_started"]
    assert (second["done"], second["total"], second["left"]) == (0, 1, 1)
    # The main table's filters leave this table alone; it has its own.
    assert len(client.get(url, {"q": teams[1].name}).context["reviewer_table"]) == 2
    by_email = client.get(url, {"r_q": "b@x"}).context["reviewer_table"]
    assert [e["reviewer"] for e in by_email] == [one_team.user]
    done_only = client.get(url, {"r_status": "done"}).context["reviewer_table"]
    assert [(e["reviewer"], len(e["lines"]), e["total"]) for e in done_only] == [
        (everyone.user, 1, 2)
    ]
    assert [
        e["reviewer"]
        for e in client.get(url, {"r_status": "not_started"}).context["reviewer_table"]
    ] == [everyone.user, one_team.user]
    other = LeagueFactory(tournament=tournament, league_type="soccer")
    assert client.get(url, {"r_league": other.pk}).context["reviewer_table"] == []
    in_league = client.get(url, {"r_league": league.pk}).context["reviewer_table"]
    assert len(in_league) == 2
    # A document no reviewer has is no filter at all.
    assert len(client.get(url, {"r_document": "No such document"}).context["reviewer_table"]) == 2


def test_only_a_host_saves_the_conflict_rules_and_the_tab_shows_them(client, world):
    from documents.conflicts import RULES, switched_off

    tournament = world["tournament"]
    client.force_login(add_staff(tournament, "soccer.committee"))
    page = client.get(_tab(tournament))
    assert page.status_code == 200 and not page.context["can_set_rules"]
    rules = {"action": "rules", "rules": []}
    assert client.post(_tab(tournament), rules).status_code == 403
    assert switched_off(tournament) == set()

    client.force_login(world["host"])
    client.post(_tab(tournament), {**rules, "rules": ["contacts", "region"]})

    assert switched_off(tournament) == set(RULES) - {"contacts", "region"}
    shown = client.get(_tab(tournament)).context["conflict_rules"]
    assert {key: on for key, _text, on in shown} == {
        key: key in ("contacts", "region") for key in RULES
    }
    client.post(_tab(tournament), rules)
    assert switched_off(tournament) == set(RULES)
