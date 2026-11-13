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
    make_rescue_league,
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

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _assignments_url(tournament, league):
    """The Reviewers tab, where reviewers are assigned."""
    return reverse("documents:reviewers", kwargs={"slug": tournament.slug})


def _assign(client, tournament, league, data):
    """POST ``data`` to the Reviewers tab for the league's document."""
    return client.post(
        _assignments_url(tournament, league),
        {"document": DocumentFactory(league=league).pk, **data},
    )


def _messages(resp):
    return [str(m) for m in get_messages(resp.wsgi_request)]


# ---------------------------------------------------------------------------
# Reviewers tab -- add / remove
# ---------------------------------------------------------------------------


def test_add_blank_team_creates_all_teams_assignment(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    block = ReviewBlockFactory(league=league)
    reviewer = ReviewerFactory(league=league)
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    resp = _assign(
        client, tournament, league, {"action": "add", "reviewer": reviewer.pk, "team": ""}
    )
    assert resp.status_code in (302, 303)
    assignment = ReviewAssignment.objects.get(review_block=block, reviewer=reviewer)
    assert assignment.team is None
    assert any("all teams" in m for m in _messages(resp))


def test_add_with_team_creates_team_scoped_assignment(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    block = ReviewBlockFactory(league=league)
    reviewer = ReviewerFactory(league=league)
    team = TeamFactory(league=league)
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    resp = _assign(
        client, tournament, league, {"action": "add", "reviewer": reviewer.pk, "team": team.pk}
    )
    assert resp.status_code in (302, 303)
    assignment = ReviewAssignment.objects.get(review_block=block, reviewer=reviewer)
    assert assignment.team_id == team.id


def test_add_duplicate_does_not_create_second_row_shows_info(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    block = ReviewBlockFactory(league=league)
    reviewer = ReviewerFactory(league=league)
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))
    payload = {"action": "add", "reviewer": reviewer.pk, "team": ""}

    _assign(client, tournament, league, payload)
    resp = _assign(client, tournament, league, payload)

    assert ReviewAssignment.objects.filter(review_block=block, reviewer=reviewer).count() == 1
    assert any("already exists" in m for m in _messages(resp))


def test_remove_of_another_sports_assignment_is_forbidden(client):
    tournament = TournamentFactory(is_public=False)
    rescue = make_rescue_league(tournament)
    soccer = LeagueFactory(tournament=tournament, league_type="soccer")
    block = ReviewBlockFactory(league=soccer)
    reviewer = ReviewerFactory(league=soccer)
    assignment = ReviewAssignmentFactory(review_block=block, reviewer=reviewer)
    client.force_login(add_staff(tournament, "rescue.committee"))

    resp = client.post(
        _assignments_url(tournament, rescue),
        {"action": "remove", "document": block.document_id, "reviewer": reviewer.pk},
    )
    assert resp.status_code == 403
    assert ReviewAssignment.objects.filter(pk=assignment.pk).exists()


def _soccer_rubric(tournament, sections=2):
    """A soccer league with one document, its sections, a reviewer and three teams."""
    league = LeagueFactory(tournament=tournament, league_type="soccer")
    document = DocumentFactory(league=league, name="Team description paper")
    blocks = [ReviewBlockFactory(league=league, document=document) for _ in range(sections)]
    reviewer = ReviewerFactory(league=league)
    teams = [TeamFactory(league=league) for _ in range(3)]
    return league, document, blocks, reviewer, teams


def test_assigning_a_document_writes_a_row_for_every_section_and_team(client):
    tournament = TournamentFactory(is_public=False)
    league, document, blocks, reviewer, teams = _soccer_rubric(tournament)
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    resp = _assign(
        client,
        tournament,
        league,
        {
            "action": "add",
            "document": document.pk,
            "reviewer": [reviewer.pk],
            "team": [teams[0].pk, teams[1].pk],
        },
    )

    assert resp.status_code == 302 and f"document={document.pk}" in resp["Location"]
    assert set(ReviewAssignment.objects.values_list("review_block_id", "team_id")) == {
        (block.pk, team.pk) for block in blocks for team in teams[:2]
    }


def test_assigning_with_no_team_ticked_assigns_every_team_on_every_section(client):
    tournament = TournamentFactory(is_public=False)
    league, document, blocks, reviewer, _teams = _soccer_rubric(tournament, sections=3)
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    _assign(
        client,
        tournament,
        league,
        {"action": "add", "document": document.pk, "reviewer": [reviewer.pk]},
    )

    assert set(ReviewAssignment.objects.values_list("review_block_id", "team_id")) == {
        (block.pk, None) for block in blocks
    }


def test_removing_a_team_deletes_that_teams_rows_on_every_section(client):
    tournament = TournamentFactory(is_public=False)
    league, document, blocks, reviewer, teams = _soccer_rubric(tournament)
    for block in blocks:
        for team in teams[:2]:
            ReviewAssignmentFactory(review_block=block, reviewer=reviewer, team=team)
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    resp = _assign(
        client,
        tournament,
        league,
        {
            "action": "remove",
            "document": document.pk,
            "reviewer": reviewer.pk,
            "team": teams[0].pk,
        },
    )

    assert resp.status_code == 302
    assert set(ReviewAssignment.objects.values_list("review_block_id", "team_id")) == {
        (block.pk, teams[1].pk) for block in blocks
    }


def test_removing_a_reviewer_without_a_team_deletes_every_row_of_the_document(client):
    tournament = TournamentFactory(is_public=False)
    league, document, blocks, reviewer, teams = _soccer_rubric(tournament)
    other_document = DocumentFactory(league=league, name="Poster")
    kept = ReviewAssignmentFactory(
        review_block=ReviewBlockFactory(league=league, document=other_document),
        reviewer=reviewer,
        team=teams[0],
    )
    for block in blocks:
        ReviewAssignmentFactory(review_block=block, reviewer=reviewer, team=teams[0])
        ReviewAssignmentFactory(review_block=block, reviewer=reviewer)
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    _assign(
        client,
        tournament,
        league,
        {"action": "remove", "document": document.pk, "reviewer": reviewer.pk},
    )

    assert list(ReviewAssignment.objects.all()) == [kept]


def test_removing_all_teams_leaves_the_team_rows(client):
    tournament = TournamentFactory(is_public=False)
    league, document, blocks, reviewer, teams = _soccer_rubric(tournament)
    for block in blocks:
        ReviewAssignmentFactory(review_block=block, reviewer=reviewer, team=teams[0])
        ReviewAssignmentFactory(review_block=block, reviewer=reviewer)
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    _assign(
        client,
        tournament,
        league,
        {"action": "remove", "document": document.pk, "reviewer": reviewer.pk, "team": "all"},
    )

    assert set(ReviewAssignment.objects.values_list("review_block_id", "team_id")) == {
        (block.pk, teams[0].pk) for block in blocks
    }


def test_another_sports_committee_cannot_assign_on_a_document_outside_its_leagues(client):
    tournament = TournamentFactory(is_public=False)
    league, document, _blocks, reviewer, _teams = _soccer_rubric(tournament)
    client.force_login(add_staff(tournament, "rescue.committee"))

    resp = _assign(
        client,
        tournament,
        league,
        {
            "action": "add",
            "document": document.pk,
            "reviewer": [reviewer.pk],
        },
    )

    assert resp.status_code == 403
    assert not ReviewAssignment.objects.exists()
    page = client.get(_assignments_url(tournament, league))
    assert document not in page.context["documents"]


def test_the_tab_lists_who_reviews_which_team_of_the_filtered_document(client):
    tournament = TournamentFactory(is_public=False)
    league, document, blocks, reviewer, teams = _soccer_rubric(tournament)
    other = DocumentFactory(league=league, name="Poster")
    for block in blocks:  # one row per section, listed once
        ReviewAssignmentFactory(review_block=block, reviewer=reviewer, team=teams[0])
        ReviewAssignmentFactory(review_block=block, reviewer=reviewer, team=teams[1])
    ReviewAssignmentFactory(
        review_block=ReviewBlockFactory(league=league, document=other), reviewer=reviewer
    )
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    page = client.get(_assignments_url(tournament, league), {"document": document.pk})

    (row,) = page.context["assignments"]
    assert row["document"] == document and row["reviewer"] == reviewer
    assert [entry["team"] for entry in row["teams"]] == [teams[0], teams[1]]
    assert not row["all_teams"]
    assert teams[0].name in page.content.decode()
    # The document is the user's saved filter now: a bare visit restores it, clearing drops it.
    assert len(client.get(_assignments_url(tournament, league)).context["assignments"]) == 1
    cleared = client.get(_assignments_url(tournament, league), {"clear": 1})
    assert len(cleared.context["assignments"]) == 2


def test_status_rows_count_reviewers_and_tell_each_ones_progress(client):
    tournament = TournamentFactory(is_public=False)
    league, document, blocks, _reviewer, teams = _soccer_rubric(tournament, sections=2)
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
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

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
    assert halfway.sections == [b.title for b in blocks]
    page = client.get(reverse("documents:submissions", kwargs={"slug": tournament.slug}))
    html = page.content.decode()
    assert "1 of 3 done" in html and "1 of 4 answered" in html
    assert "Not started" in html and "Done " in html


def test_status_lists_what_each_reviewer_is_to_review_and_how_far_they_are(client):
    tournament = TournamentFactory(is_public=False)
    league, document, blocks, _reviewer, teams = _soccer_rubric(tournament, sections=1)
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
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))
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


def test_status_row_without_an_assigned_reviewer_says_so(client):
    tournament = TournamentFactory(is_public=False)
    _league, document, _blocks, _reviewer, teams = _soccer_rubric(tournament)
    Submission.objects.create(
        team=teams[0], document=document, answers={}, submitted_at=timezone.now()
    )
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    page = client.get(reverse("documents:submissions", kwargs={"slug": tournament.slug}))

    assert "No reviewer assigned" in page.content.decode()


# ---------------------------------------------------------------------------
# Reviewers tab -- access
# ---------------------------------------------------------------------------


def test_assignment_view_judge_forbidden(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    client.force_login(add_staff(tournament, "rescue.judge"))

    resp = client.get(_assignments_url(tournament, league))
    assert resp.status_code == 403


# ---------------------------------------------------------------------------
# ReviewStatusView -- pending computation
# ---------------------------------------------------------------------------


def test_several_blocks_and_reviewers_give_one_assignment_each(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    for _ in range(2):
        ReviewBlockFactory(league=league)
    reviewers = [ReviewerFactory(league=league) for _ in range(2)]
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))
    payload = {
        "action": "add",
        "reviewer": [r.pk for r in reviewers],
    }
    _assign(client, tournament, league, payload)
    assert ReviewAssignment.objects.filter(team__isnull=True).count() == 4


def _rules_post(client, tournament, league, rules):
    return client.post(
        _assignments_url(tournament, league), {"action": "rules", "rules": list(rules)}
    )


def test_a_host_saves_the_conflict_rules_and_the_tab_shows_them(client):
    from documents.conflicts import RULES, switched_off

    tournament = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=tournament, league_type="soccer")
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    _rules_post(client, tournament, league, ["contacts", "region"])

    assert switched_off(tournament) == set(RULES) - {"contacts", "region"}
    shown = client.get(_assignments_url(tournament, league)).context["conflict_rules"]
    assert {key: on for key, _text, on in shown} == {
        key: key in ("contacts", "region") for key in RULES
    }
    _rules_post(client, tournament, league, [])
    assert switched_off(tournament) == set(RULES)


def test_a_committee_cannot_change_the_tournament_wide_rules(client):
    from documents.conflicts import switched_off

    tournament = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=tournament, league_type="soccer")
    client.force_login(add_staff(tournament, "soccer.committee"))

    page = client.get(_assignments_url(tournament, league))
    assert page.status_code == 200 and not page.context["can_set_rules"]
    assert _rules_post(client, tournament, league, []).status_code == 403
    assert switched_off(tournament) == set()


def test_removing_an_assignment_that_is_gone_says_so(client):
    tournament = TournamentFactory(is_public=False)
    league, document, _blocks, reviewer, teams = _soccer_rubric(tournament)
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        _assignments_url(tournament, league),
        {
            "action": "remove",
            "document": document.pk,
            "reviewer": reviewer.pk,
            "team": teams[0].pk,
        },
    )

    assert _messages(resp) == ["That assignment no longer exists."]
