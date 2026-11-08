"""Regression tests for the block-level review rubric slice
(documents/review.py): host assignment screen (ReviewAssignmentView),
per-reviewer completion status + reminders (ReviewStatusView), and
the rewritten reviewer-facing queue/scoring form
(ReviewQueueView / ReviewFormView) against
the new ReviewBlock/ReviewQuestion/ReviewAssignment
models.

Scope: everything the deleted RescueDocumentBlockReviewer-era
test_document_review.py used to cover for the queue/form views, now
reconstructed against the real rubric structure -- plus the
assignment/status screens that never had tests before. Review config
building (ReviewConfigView) is covered elsewhere
(test_review_config_roster.py); the model/validate/sync layer is
covered in test_review.py.
"""

import io
from datetime import UTC, datetime, timedelta

import pytest
from django.contrib.messages import get_messages
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from core.mail_models import OutboundEmail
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
from documents.models import Review, ReviewAssignment, Submission, SubmissionFile, TeamPortal
from documents.review import reviewers_path
from documents.submissions import submission_rows
from documents.tests.factories import (
    DocumentFactory,
    ReviewAssignmentFactory,
    ReviewBlockFactory,
    ReviewerFactory,
    ReviewFactory,
    ReviewQuestionFactory,
    SubmissionFactory,
    TeamPortalFactory,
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


def _status_url(tournament, league):
    return reverse(
        "documents:review_status",
        kwargs={
            "slug": tournament.slug,
            "abbrev": league.abbrev,
            "item": DocumentFactory(league=league).pk,
        },
    )


def _queue_url(tournament, league):
    return reverse(
        "documents:review_queue",
        kwargs={
            "slug": tournament.slug,
            "abbrev": league.abbrev,
            "item": DocumentFactory(league=league).pk,
        },
    )


def _form_url(tournament, league, team):
    return reverse(
        "documents:review_team",
        kwargs={
            "slug": tournament.slug,
            "abbrev": league.abbrev,
            "item": DocumentFactory(league=league).pk,
            "team_pk": team.pk,
        },
    )


def _messages(resp):
    return [str(m) for m in get_messages(resp.wsgi_request)]


def _csv_upload(rows, header="ReviewerEmail,BlockTitle,TeamName"):
    body = (header + "\n" + "\n".join(rows) + "\n").encode()
    upload = io.BytesIO(body)
    upload.name = "assignments.csv"
    return upload


def _session_key(league):
    return f"review_assignment_import:{league.tournament_id}"


# ---------------------------------------------------------------------------
# ReviewAssignmentView -- add / remove
# ---------------------------------------------------------------------------


def test_add_blank_team_creates_all_teams_assignment(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    block = ReviewBlockFactory(league=league)
    reviewer = ReviewerFactory(league=league)
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    resp = _assign(
        client,
        tournament,
        league,
        {"action": "add", "review_block": block.pk, "reviewer": reviewer.pk, "team": ""},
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
        client,
        tournament,
        league,
        {"action": "add", "review_block": block.pk, "reviewer": reviewer.pk, "team": team.pk},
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
    payload = {"action": "add", "review_block": block.pk, "reviewer": reviewer.pk, "team": ""}

    _assign(client, tournament, league, payload)
    resp = _assign(client, tournament, league, payload)

    assert ReviewAssignment.objects.filter(review_block=block, reviewer=reviewer).count() == 1
    assert any("already exists" in m for m in _messages(resp))


def test_remove_deletes_assignment_in_same_league(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    block = ReviewBlockFactory(league=league)
    reviewer = ReviewerFactory(league=league)
    assignment = ReviewAssignmentFactory(review_block=block, reviewer=reviewer)
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    resp = _assign(client, tournament, league, {"action": "remove", "assignment_pk": assignment.pk})
    assert resp.status_code in (302, 303)
    assert not ReviewAssignment.objects.filter(pk=assignment.pk).exists()


def test_remove_of_another_sports_assignment_is_forbidden(client):
    tournament = TournamentFactory(is_public=False)
    rescue = make_rescue_league(tournament)
    soccer = LeagueFactory(tournament=tournament, league_type="soccer")
    assignment = ReviewAssignmentFactory(
        review_block=ReviewBlockFactory(league=soccer), reviewer=ReviewerFactory(league=soccer)
    )
    client.force_login(add_staff(tournament, "rescue.committee"))

    resp = client.post(
        _assignments_url(tournament, rescue), {"action": "remove", "assignment_pk": assignment.pk}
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


def test_adding_one_section_for_two_teams_creates_just_those_rows(client):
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
            "review_block": [blocks[0].pk],
            "reviewer": [reviewer.pk],
            "team": [teams[0].pk, teams[1].pk],
        },
    )

    assert resp.status_code == 302 and f"document={document.pk}" in resp["Location"]
    assert set(ReviewAssignment.objects.values_list("review_block_id", "team_id")) == {
        (blocks[0].pk, teams[0].pk),
        (blocks[0].pk, teams[1].pk),
    }


def test_adding_with_no_section_ticked_assigns_every_section(client):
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


def test_another_sports_committee_cannot_assign_on_a_document_outside_its_leagues(client):
    tournament = TournamentFactory(is_public=False)
    league, document, blocks, reviewer, _teams = _soccer_rubric(tournament)
    client.force_login(add_staff(tournament, "rescue.committee"))

    resp = _assign(
        client,
        tournament,
        league,
        {
            "action": "add",
            "document": document.pk,
            "review_block": [blocks[0].pk],
            "reviewer": [reviewer.pk],
        },
    )

    assert resp.status_code == 403
    assert not ReviewAssignment.objects.exists()
    page = client.get(_assignments_url(tournament, league))
    assert document not in page.context["documents"]


def test_the_old_assignments_url_redirects_to_the_reviewers_tab_of_that_document(client):
    tournament = TournamentFactory(is_public=False)
    league, document, _blocks, _reviewer, _teams = _soccer_rubric(tournament)
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    resp = client.get(
        reverse(
            "documents:review_assignments",
            kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "item": document.pk},
        )
    )

    assert resp.status_code == 302
    assert resp["Location"] == f"{_assignments_url(tournament, league)}?document={document.pk}"


def test_the_tab_lists_the_assignments_of_the_filtered_document_with_their_teams(client):
    tournament = TournamentFactory(is_public=False)
    league, document, blocks, reviewer, teams = _soccer_rubric(tournament)
    other = DocumentFactory(league=league, name="Poster")
    ReviewAssignmentFactory(review_block=blocks[0], reviewer=reviewer, team=teams[0])
    ReviewAssignmentFactory(review_block=blocks[0], reviewer=reviewer, team=teams[1])
    ReviewAssignmentFactory(
        review_block=ReviewBlockFactory(league=league, document=other), reviewer=reviewer
    )
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    page = client.get(_assignments_url(tournament, league), {"document": document.pk})

    (row,) = page.context["assignments"]
    assert row["document"] == document and row["block"] == blocks[0]
    assert {a.team for a in row["teams"]} == {teams[0], teams[1]}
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
        portal=team.portal, document=document, answers={}, submitted_at=timezone.now()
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
        for r in submission_rows(tournament, with_reviewers=True)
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
            portal=team.portal, document=document, answers={}, submitted_at=timezone.now()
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
    assert [line["row"].team for line in first["lines"]] == teams[:2]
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
        portal=teams[0].portal, document=document, answers={}, submitted_at=timezone.now()
    )
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    page = client.get(reverse("documents:submissions", kwargs={"slug": tournament.slug}))

    assert "No reviewer assigned" in page.content.decode()


# ---------------------------------------------------------------------------
# ReviewAssignmentView -- CSV preview / execute
# ---------------------------------------------------------------------------


def test_csv_preview_valid_stashes_session_without_writing_db(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    block = ReviewBlockFactory(league=league, title="Technical")
    reviewer_user = UserFactory(email="reviewer@example.test")
    ReviewerFactory(league=league, user=reviewer_user)
    team = TeamFactory(league=league, name="Falcons")
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    upload = _csv_upload(
        [
            f"{reviewer_user.email},{block.title},{team.name}",
            f"{reviewer_user.email},{block.title},",
        ]
    )
    resp = _assign(client, tournament, league, {"action": "csv_preview", "file": upload})
    assert resp.status_code in (302, 303)
    assert ReviewAssignment.objects.count() == 0
    rows = client.session[_session_key(league)]
    assert len(rows) == 2
    assert any("Previewing 2 assignment" in m for m in _messages(resp))


def test_csv_execute_commits_previewed_rows(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    block = ReviewBlockFactory(league=league, title="Technical")
    reviewer_user = UserFactory(email="reviewer@example.test")
    reviewer = ReviewerFactory(league=league, user=reviewer_user)
    team = TeamFactory(league=league, name="Falcons")
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))
    upload = _csv_upload(
        [
            f"{reviewer_user.email},{block.title},{team.name}",
            f"{reviewer_user.email},{block.title},",
        ]
    )
    _assign(client, tournament, league, {"action": "csv_preview", "file": upload})

    resp = _assign(client, tournament, league, {"action": "csv_execute"})
    assert resp.status_code in (302, 303)
    assert ReviewAssignment.objects.filter(review_block=block, reviewer=reviewer).count() == 2
    assert ReviewAssignment.objects.filter(
        review_block=block, reviewer=reviewer, team=team
    ).exists()
    assert ReviewAssignment.objects.filter(
        review_block=block, reviewer=reviewer, team__isnull=True
    ).exists()
    assert any("Imported 2 new assignment" in m for m in _messages(resp))
    assert _session_key(league) not in client.session


def test_csv_execute_without_pending_preview_shows_error_and_no_op(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    resp = _assign(client, tournament, league, {"action": "csv_execute"})
    assert resp.status_code in (302, 303)
    assert ReviewAssignment.objects.count() == 0
    assert any("Nothing to import" in m for m in _messages(resp))


def test_csv_execute_second_run_after_consumed_session_is_a_no_op(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    block = ReviewBlockFactory(league=league, title="Technical")
    reviewer_user = UserFactory(email="reviewer@example.test")
    ReviewerFactory(league=league, user=reviewer_user)
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))
    upload = _csv_upload([f"{reviewer_user.email},{block.title},"])
    _assign(client, tournament, league, {"action": "csv_preview", "file": upload})
    _assign(client, tournament, league, {"action": "csv_execute"})
    assert ReviewAssignment.objects.count() == 1

    resp = _assign(client, tournament, league, {"action": "csv_execute"})
    assert ReviewAssignment.objects.count() == 1
    assert any("Nothing to import" in m for m in _messages(resp))


def test_csv_preview_missing_required_column_shows_error_no_session(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))
    upload = _csv_upload(["a@example.test,"], header="ReviewerEmail,TeamName")

    resp = _assign(client, tournament, league, {"action": "csv_preview", "file": upload})
    assert resp.status_code in (302, 303)
    assert any("must have columns" in m for m in _messages(resp))
    assert _session_key(league) not in client.session


def test_csv_preview_with_nul_shows_file_error_no_session(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))
    upload = _csv_upload(["a@example.test\x00,Block"])

    resp = _assign(client, tournament, league, {"action": "csv_preview", "file": upload})
    assert resp.status_code in (302, 303)
    assert any("NUL" in m for m in _messages(resp))
    assert _session_key(league) not in client.session
    assert ReviewAssignment.objects.count() == 0


def test_csv_preview_unknown_reviewer_email_shows_error_no_session(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    block = ReviewBlockFactory(league=league, title="Technical")
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))
    upload = _csv_upload([f"nobody@example.test,{block.title},"])

    resp = _assign(client, tournament, league, {"action": "csv_preview", "file": upload})
    assert any("no granted reviewer" in m for m in _messages(resp))
    assert _session_key(league) not in client.session
    assert ReviewAssignment.objects.count() == 0


def test_csv_preview_unknown_block_title_shows_error_no_session(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    reviewer_user = UserFactory(email="reviewer@example.test")
    ReviewerFactory(league=league, user=reviewer_user)
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))
    upload = _csv_upload([f"{reviewer_user.email},Nonexistent Block,"])

    resp = _assign(client, tournament, league, {"action": "csv_preview", "file": upload})
    assert any("no review block titled" in m for m in _messages(resp))
    assert _session_key(league) not in client.session


def test_csv_preview_unknown_team_name_shows_error_no_session(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    block = ReviewBlockFactory(league=league, title="Technical")
    reviewer_user = UserFactory(email="reviewer@example.test")
    ReviewerFactory(league=league, user=reviewer_user)
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))
    upload = _csv_upload([f"{reviewer_user.email},{block.title},Ghost Team"])

    resp = _assign(client, tournament, league, {"action": "csv_preview", "file": upload})
    assert any("no team named" in m for m in _messages(resp))
    assert _session_key(league) not in client.session


def test_assignment_view_judge_forbidden(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    client.force_login(add_staff(tournament, "rescue.judge"))

    resp = client.get(_assignments_url(tournament, league))
    assert resp.status_code == 403


# ---------------------------------------------------------------------------
# ReviewStatusView -- pending computation
# ---------------------------------------------------------------------------


def test_status_submitted_review_clears_all_pending_rows_for_that_team(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    team = TeamFactory(league=league)
    block_x = ReviewBlockFactory(league=league)
    block_y = ReviewBlockFactory(league=league)
    reviewer = ReviewerFactory(league=league)
    ReviewAssignmentFactory(review_block=block_x, reviewer=reviewer, team=team)
    ReviewAssignmentFactory(review_block=block_y, reviewer=reviewer, team=team)
    document = SubmissionFactory(portal=TeamPortalFactory(team=team))
    # Blank scores but submitted -- "done" is all-or-nothing per team, not per block.
    ReviewFactory(
        submission=document, reviewer=reviewer.user, submitted_at=timezone.now(), scores={}
    )
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    resp = client.get(_status_url(tournament, league))
    row = next(r for r in resp.context["rows"] if r["reviewer"] == reviewer)
    assert row["has_assignments"] is True
    assert row["pending"] == []
    assert row["pending_count"] == 0


def test_status_pending_one_row_per_assigned_block_when_no_review_submitted(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    team = TeamFactory(league=league)
    block_x = ReviewBlockFactory(league=league)
    block_y = ReviewBlockFactory(league=league)
    reviewer = ReviewerFactory(league=league)
    ReviewAssignmentFactory(review_block=block_x, reviewer=reviewer, team=team)
    ReviewAssignmentFactory(review_block=block_y, reviewer=reviewer, team=team)
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    resp = client.get(_status_url(tournament, league))
    row = next(r for r in resp.context["rows"] if r["reviewer"] == reviewer)
    assert row["pending_count"] == 2
    assert {p["block"] for p in row["pending"]} == {block_x, block_y}
    assert all(p["team"] == team for p in row["pending"])


def test_status_has_assignments_false_for_reviewer_with_none(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    reviewer = ReviewerFactory(league=league)
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    resp = client.get(_status_url(tournament, league))
    row = next(r for r in resp.context["rows"] if r["reviewer"] == reviewer)
    assert row["has_assignments"] is False
    assert row["pending"] == []


def test_status_post_sends_reminder_email_for_reviewer_with_pending_work(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    team = TeamFactory(league=league)
    block = ReviewBlockFactory(league=league)
    reviewer = ReviewerFactory(league=league)
    ReviewAssignmentFactory(review_block=block, reviewer=reviewer, team=team)
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(_status_url(tournament, league), {"reviewer_pk": reviewer.pk})
    assert resp.status_code in (302, 303)
    assert len(mail.outbox) == 1
    assert mail.outbox[0].to == [reviewer.user.email]

    row = OutboundEmail.objects.get(to_email=reviewer.user.email)
    assert row.team is None
    assert "1 pending" in row.subject
    assert "1 pending" in row.plain_body
    assert any("Sent reminder" in m for m in _messages(resp))


def test_status_reminder_escapes_names_in_html_body_only(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    team = TeamFactory(league=league, name="<script>x</script>")
    block = ReviewBlockFactory(league=league)
    reviewer = ReviewerFactory(league=league)
    ReviewAssignmentFactory(review_block=block, reviewer=reviewer, team=team)
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    client.post(_status_url(tournament, league), {"reviewer_pk": reviewer.pk})
    row = OutboundEmail.objects.get(to_email=reviewer.user.email)
    assert "<script>" not in row.html_body
    assert "&lt;script&gt;x&lt;/script&gt;" in row.html_body
    assert "<br>" in row.html_body
    assert "- <script>x</script> (" in row.plain_body


def test_status_post_no_pending_work_sends_no_email_shows_info(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    reviewer = ReviewerFactory(league=league)
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(_status_url(tournament, league), {"reviewer_pk": reviewer.pk})
    assert resp.status_code in (302, 303)
    assert len(mail.outbox) == 0
    assert not OutboundEmail.objects.filter(to_email=reviewer.user.email).exists()
    assert any("no pending reviews" in m for m in _messages(resp))


def test_status_view_judge_forbidden(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    client.force_login(add_staff(tournament, "rescue.judge"))

    resp = client.get(_status_url(tournament, league))
    assert resp.status_code == 403


# ---------------------------------------------------------------------------
# ReviewQueueView / ReviewFormView -- adoption
# fallback + team scoping
# ---------------------------------------------------------------------------


def test_queue_no_league_wide_assignments_returns_none_for_any_reviewer(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    ReviewBlockFactory(league=league)  # exists, but nobody assigned anywhere yet
    reviewer_user = UserFactory()
    ReviewerFactory(league=league, user=reviewer_user)
    client.force_login(reviewer_user)

    resp = client.get(_queue_url(tournament, league))
    assert resp.status_code == 200
    assert resp.context["assigned_block_titles"] is None


def test_queue_assignment_exists_elsewhere_shows_empty_list_for_unassigned_reviewer(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    block = ReviewBlockFactory(league=league)
    other_reviewer = ReviewerFactory(league=league)
    ReviewAssignmentFactory(review_block=block, reviewer=other_reviewer)
    reviewer_user = UserFactory()
    ReviewerFactory(league=league, user=reviewer_user)
    client.force_login(reviewer_user)

    resp = client.get(_queue_url(tournament, league))
    assert resp.status_code == 200
    assert resp.context["assigned_block_titles"] == []
    # The Assignments screen is host-only: point the reviewer at a host
    # instead of linking them to a page that would 403.
    assert b"ask a host to assign you" in resp.content
    assignments = reviewers_path(tournament, document=DocumentFactory(league=league))
    assert assignments.encode() not in resp.content


def test_form_assignment_exists_elsewhere_unassigned_true_zero_questions_status_200(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    block = ReviewBlockFactory(league=league)
    ReviewQuestionFactory(review_block=block)
    other_reviewer = ReviewerFactory(league=league)
    ReviewAssignmentFactory(review_block=block, reviewer=other_reviewer)
    team = TeamFactory(league=league)
    reviewer_user = UserFactory()
    ReviewerFactory(league=league, user=reviewer_user)
    client.force_login(reviewer_user)

    resp = client.get(_form_url(tournament, league, team))
    assert resp.status_code == 200
    assert resp.context["unassigned"] is True
    assert resp.context["questions"] == []


def test_form_team_scoped_assignment_visible_only_for_that_team(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    team_a = TeamFactory(league=league)
    team_b = TeamFactory(league=league)
    block = ReviewBlockFactory(league=league)
    question = ReviewQuestionFactory(review_block=block)
    reviewer_user = UserFactory()
    reviewer = ReviewerFactory(league=league, user=reviewer_user)
    ReviewAssignmentFactory(review_block=block, reviewer=reviewer, team=team_a)
    client.force_login(reviewer_user)

    resp_a = client.get(_form_url(tournament, league, team_a))
    assert resp_a.context["unassigned"] is False
    assert [row["question"] for row in resp_a.context["questions"]] == [question]

    resp_b = client.get(_form_url(tournament, league, team_b))
    assert resp_b.context["unassigned"] is True
    assert resp_b.context["questions"] == []


def test_form_all_teams_assignment_visible_for_every_team(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    team_a = TeamFactory(league=league)
    team_b = TeamFactory(league=league)
    block = ReviewBlockFactory(league=league)
    question = ReviewQuestionFactory(review_block=block)
    reviewer_user = UserFactory()
    reviewer = ReviewerFactory(league=league, user=reviewer_user)
    ReviewAssignmentFactory(review_block=block, reviewer=reviewer, team=None)
    client.force_login(reviewer_user)

    for team in (team_a, team_b):
        resp = client.get(_form_url(tournament, league, team))
        assert resp.context["unassigned"] is False
        assert [row["question"] for row in resp.context["questions"]] == [question]


def test_form_host_sees_everything_regardless_of_assignment_state(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    team = TeamFactory(league=league)
    block = ReviewBlockFactory(league=league)
    question = ReviewQuestionFactory(review_block=block)
    other_reviewer = ReviewerFactory(league=league)
    ReviewAssignmentFactory(review_block=block, reviewer=other_reviewer)  # someone else only
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    resp = client.get(_form_url(tournament, league, team))
    assert resp.status_code == 200
    assert resp.context["unassigned"] is False
    assert [row["question"] for row in resp.context["questions"]] == [question]


def _archive(tournament):
    tournament.is_archived = True
    tournament.save()


def test_form_on_an_archived_tournament_shows_the_saved_review_and_inserts_nothing(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    team = TeamFactory(league=league)
    question = ReviewQuestionFactory(review_block=ReviewBlockFactory(league=league))
    reviewer_user = UserFactory()
    ReviewerFactory(league=league, user=reviewer_user)
    document = SubmissionFactory(portal=TeamPortalFactory(team=team))
    ReviewFactory(submission=document, reviewer=reviewer_user, scores={str(question.id): 3})
    newcomer = UserFactory()
    ReviewerFactory(league=league, user=newcomer)
    _archive(tournament)

    client.force_login(reviewer_user)
    resp = client.get(_form_url(tournament, league, team))
    assert resp.status_code == 200
    assert [row["value"] for row in resp.context["questions"]] == [3]

    client.force_login(newcomer)  # never opened it: a blank form, no review row
    resp = client.get(_form_url(tournament, league, team))
    assert resp.status_code == 200
    assert [row["value"] for row in resp.context["questions"]] == [""]
    assert Review.objects.filter(submission=document).count() == 1


def test_form_on_an_archived_tournament_404s_a_team_without_a_document(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    _archive(tournament)
    team = TeamFactory(league=league)
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    assert client.get(_form_url(tournament, league, team)).status_code == 404
    assert not TeamPortal.objects.filter(team=team).exists()


def test_queue_judge_without_reviewer_grant_forbidden(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    client.force_login(add_staff(tournament, "rescue.judge"))

    resp = client.get(_queue_url(tournament, league))
    assert resp.status_code == 403


# ---------------------------------------------------------------------------
# ReviewFormView -- POST scoring
# ---------------------------------------------------------------------------


def test_form_post_draft_saves_scores_keyed_by_question_id(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    team = TeamFactory(league=league)
    block = ReviewBlockFactory(league=league)
    question = ReviewQuestionFactory(
        review_block=block, scale_least=1, scale_most=6, required=False
    )
    reviewer_user = UserFactory()
    ReviewerFactory(league=league, user=reviewer_user)
    client.force_login(reviewer_user)

    resp = client.post(
        _form_url(tournament, league, team), {"action": "draft", str(question.id): "4"}
    )
    assert resp.status_code in (302, 303)
    review = Review.objects.get(submission__portal__team=team, reviewer=reviewer_user)
    assert review.scores == {str(question.id): 4}
    assert review.submitted_at is None


def test_form_post_submit_action_stamps_submitted_at(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    team = TeamFactory(league=league)
    block = ReviewBlockFactory(league=league)
    question = ReviewQuestionFactory(review_block=block, scale_least=1, scale_most=6, required=True)
    reviewer_user = UserFactory()
    ReviewerFactory(league=league, user=reviewer_user)
    client.force_login(reviewer_user)

    resp = client.post(
        _form_url(tournament, league, team), {"action": "submit", str(question.id): "5"}
    )
    assert resp.status_code in (302, 303)
    review = Review.objects.get(submission__portal__team=team, reviewer=reviewer_user)
    assert review.scores == {str(question.id): 5}
    assert review.submitted_at is not None


def test_form_post_out_of_range_value_returns_400_with_inline_error(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    team = TeamFactory(league=league)
    block = ReviewBlockFactory(league=league)
    question = ReviewQuestionFactory(
        review_block=block, scale_least=1, scale_most=6, required=False
    )
    reviewer_user = UserFactory()
    ReviewerFactory(league=league, user=reviewer_user)
    client.force_login(reviewer_user)

    resp = client.post(
        _form_url(tournament, league, team), {"action": "draft", str(question.id): "9"}
    )
    assert resp.status_code == 400
    row = next(r for r in resp.context["questions"] if r["question"] == question)
    assert any("between 1 and 6" in e for e in row["errors"])
    review = Review.objects.get(submission__portal__team=team, reviewer=reviewer_user)
    assert review.scores == {}


def test_form_post_non_integer_value_returns_400_with_inline_error(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    team = TeamFactory(league=league)
    block = ReviewBlockFactory(league=league)
    question = ReviewQuestionFactory(
        review_block=block, scale_least=1, scale_most=6, required=False
    )
    reviewer_user = UserFactory()
    ReviewerFactory(league=league, user=reviewer_user)
    client.force_login(reviewer_user)

    resp = client.post(
        _form_url(tournament, league, team), {"action": "draft", str(question.id): "abc"}
    )
    assert resp.status_code == 400
    row = next(r for r in resp.context["questions"] if r["question"] == question)
    assert any("whole number" in e for e in row["errors"])


def test_form_post_required_question_blocks_submit_when_unscored(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    team = TeamFactory(league=league)
    block = ReviewBlockFactory(league=league)
    ReviewQuestionFactory(review_block=block, required=True)
    reviewer_user = UserFactory()
    ReviewerFactory(league=league, user=reviewer_user)
    client.force_login(reviewer_user)

    resp = client.post(_form_url(tournament, league, team), {"action": "submit"})
    assert resp.status_code == 400
    assert any("Every required question" in e for e in resp.context["form_errors"])
    review = Review.objects.get(submission__portal__team=team, reviewer=reviewer_user)
    assert review.submitted_at is None


def test_form_post_draft_allows_gaps_for_required_question(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    team = TeamFactory(league=league)
    block = ReviewBlockFactory(league=league)
    ReviewQuestionFactory(review_block=block, required=True)
    reviewer_user = UserFactory()
    ReviewerFactory(league=league, user=reviewer_user)
    client.force_login(reviewer_user)

    resp = client.post(_form_url(tournament, league, team), {"action": "draft"})
    assert resp.status_code in (302, 303)
    review = Review.objects.get(submission__portal__team=team, reviewer=reviewer_user)
    assert review.scores == {}
    assert review.submitted_at is None


# ---------------------------------------------------------------------------
# ReviewFormView -- overwrite confirmation (#262), notice
# styling and score ranges (#264)
# ---------------------------------------------------------------------------


def _review_form_setup(client):
    """A logged-in reviewer on a league with one required 1-6 question."""
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    team = TeamFactory(league=league)
    block = ReviewBlockFactory(league=league)
    question = ReviewQuestionFactory(review_block=block, scale_least=1, scale_most=6, required=True)
    reviewer_user = UserFactory()
    ReviewerFactory(league=league, user=reviewer_user)
    client.force_login(reviewer_user)
    return tournament, league, team, question, reviewer_user


def _existing_review(team, reviewer_user, **kwargs):
    profile = team.portal
    return ReviewFactory(
        submission=SubmissionFactory(portal=profile), reviewer=reviewer_user, **kwargs
    )


def _button_tag(html, action):
    """The opening ``<button>`` tag of the form's draft/submit button."""
    at = html.index(f'value="{action}"')
    return html[html.rindex("<button", 0, at) : html.index(">", at) + 1]


def test_form_first_submission_has_no_overwrite_confirm(client):
    tournament, league, team, _question, _user = _review_form_setup(client)

    html = client.get(_form_url(tournament, league, team)).content.decode()
    assert "confirm(" not in _button_tag(html, "submit")
    assert "confirm(" not in _button_tag(html, "draft")
    assert "Overwrite your scores?" not in html
    assert "data-review-submitted-state" not in html


def test_form_first_submit_saves(client):
    tournament, league, team, question, reviewer_user = _review_form_setup(client)

    resp = client.post(
        _form_url(tournament, league, team), {"action": "submit", str(question.id): "3"}
    )
    assert resp.status_code in (302, 303)
    review = Review.objects.get(submission__portal__team=team, reviewer=reviewer_user)
    assert review.scores == {str(question.id): 3}
    assert review.submitted_at is not None


def test_form_already_submitted_submit_button_confirms_with_date(client):
    tournament, league, team, question, reviewer_user = _review_form_setup(client)
    _existing_review(
        team,
        reviewer_user,
        scores={str(question.id): 2},
        submitted_at=datetime(2026, 10, 13, 9, 30, tzinfo=UTC),
    )

    html = client.get(_form_url(tournament, league, team)).content.decode()
    # Cancelling the browser's confirm() is what keeps the form from
    # posting; the test client cannot click a dialog, so pin the hook on
    # both buttons (a draft save keeps submitted_at but replaces the
    # counted scores).
    submit = _button_tag(html, "submit")
    assert 'onclick="return confirm(this.dataset.confirm)"' in submit
    assert (
        'data-confirm="You already submitted this review on 2026-10-13 10:30 '
        '(Europe/London). Overwrite your scores?"' in submit
    )
    draft = _button_tag(html, "draft")
    assert 'onclick="return confirm(this.dataset.confirm)"' in draft
    assert (
        'data-confirm="You already submitted this review on 2026-10-13 10:30 '
        "(Europe/London). Saving a draft replaces the submitted scores, and they "
        'still count. Continue?"' in draft
    )
    # The submitted state is repeated next to the buttons, inside the form.
    state_at = html.index("data-review-submitted-state")
    assert html.index("<form") < state_at < html.index('value="submit"')
    assert "2026-10-13 10:30" in html[state_at : html.index('value="submit"')]


def test_form_confirmed_resubmit_overwrites_scores_and_stamp(client):
    tournament, league, team, question, reviewer_user = _review_form_setup(client)
    first = timezone.now() - timedelta(days=1)
    _existing_review(team, reviewer_user, scores={str(question.id): 2}, submitted_at=first)

    # A confirmed dialog lets the browser send the ordinary submit POST.
    resp = client.post(
        _form_url(tournament, league, team), {"action": "submit", str(question.id): "6"}
    )
    assert resp.status_code in (302, 303)
    review = Review.objects.get(submission__portal__team=team, reviewer=reviewer_user)
    assert review.scores == {str(question.id): 6}
    assert review.submitted_at > first


def test_form_already_submitted_notice_is_neutral_not_alert_info(client):
    tournament, league, team, _question, reviewer_user = _review_form_setup(client)
    _existing_review(team, reviewer_user, submitted_at=timezone.now())

    html = client.get(_form_url(tournament, league, team)).content.decode()
    notice_at = html.index("You submitted this review on")
    notice_tag = html[html.rindex("<div", 0, notice_at) : notice_at]
    assert 'class="alert"' in notice_tag


def test_form_shows_score_range_next_to_each_box(client):
    tournament, league, team, question, _user = _review_form_setup(client)
    other = ReviewQuestionFactory(
        review_block=question.review_block, scale_least=0, scale_most=42, required=False
    )

    html = client.get(_form_url(tournament, league, team)).content.decode()
    for q, label in ((question, "1\u20136"), (other, "0\u201342")):
        assert f'aria-describedby="score-range-{q.id}"' in html
        assert f'id="score-range-{q.id}">{label}<' in html


# ---------------------------------------------------------------------------
# ReviewFormView -- read-only submission + file download
# (ReviewFileServeView)
# ---------------------------------------------------------------------------


def _submission(league, team):
    """An enabled document config with a text + pdf question and a team
    submission answering both."""
    DocumentFactory(
        league=league,
        blocks=[
            {
                "block_id": "b1",
                "title": "General",
                "questions": [
                    {"question_id": "q_text", "type": "input", "title": "Describe"},
                    {"question_id": "q_pdf", "type": "pdf", "title": "TDP"},
                ],
            }
        ],
    )
    document = SubmissionFactory(portal=team.portal, answers={"q_text": "<p>Our robot</p>"})
    return SubmissionFile.objects.create(
        submission=document,
        question_id="q_pdf",
        file=SimpleUploadedFile("tdp.pdf", b"%PDF-1.4 tdp"),
        original_name="tdp.pdf",
    )


def _file_url(tournament, league, team, document_file):
    return reverse(
        "documents:review_file",
        kwargs={
            "slug": tournament.slug,
            "abbrev": league.abbrev,
            "item": DocumentFactory(league=league).pk,
            "team_pk": team.pk,
            "file_pk": document_file.pk,
        },
    )


def _answers_by_qid(resp):
    return {
        q["question_id"]: q for block in resp.context["answer_blocks"] for q in block["questions"]
    }


def test_form_shows_submitted_answers_and_file_link_to_covering_reviewer(
    client, settings, tmp_path
):
    settings.MEDIA_ROOT = tmp_path
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    team = TeamFactory(league=league)
    document_file = _submission(league, team)
    block = ReviewBlockFactory(league=league)
    reviewer_user = UserFactory()
    reviewer = ReviewerFactory(league=league, user=reviewer_user)
    ReviewAssignmentFactory(review_block=block, reviewer=reviewer, team=team)
    client.force_login(reviewer_user)

    resp = client.get(_form_url(tournament, league, team))

    assert resp.status_code == 200
    answers = _answers_by_qid(resp)
    assert answers["q_text"]["answer"] == "<p>Our robot</p>"
    assert answers["q_pdf"]["file"] == document_file
    assert _file_url(tournament, league, team, document_file) in resp.content.decode()


def test_form_hides_submission_from_reviewer_not_covering_team(client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    team, other_team = TeamFactory(league=league), TeamFactory(league=league)
    _submission(league, team)
    block = ReviewBlockFactory(league=league)
    reviewer_user = UserFactory()
    reviewer = ReviewerFactory(league=league, user=reviewer_user)
    ReviewAssignmentFactory(review_block=block, reviewer=reviewer, team=other_team)
    client.force_login(reviewer_user)

    resp = client.get(_form_url(tournament, league, team))

    assert resp.status_code == 200
    assert resp.context["answer_blocks"] is None
    assert "Our robot" not in resp.content.decode()


def _file_access_setup():
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    team, other_team = TeamFactory(league=league), TeamFactory(league=league)
    document_file = _submission(league, team)
    return tournament, league, team, other_team, document_file


def test_file_serve_host_downloads_original_file(client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    tournament, league, team, _other, document_file = _file_access_setup()
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    resp = client.get(_file_url(tournament, league, team, document_file))

    assert resp.status_code == 200
    assert b"".join(resp.streaming_content) == b"%PDF-1.4 tdp"
    assert 'filename="tdp.pdf"' in resp["Content-Disposition"]
    resp.close()


@pytest.mark.parametrize("scope", ["unrestricted", "all_teams"])
def test_file_serve_reviewer_covering_team_allowed(client, settings, tmp_path, scope):
    settings.MEDIA_ROOT = tmp_path
    tournament, league, team, _other, document_file = _file_access_setup()
    reviewer_user = UserFactory()
    reviewer = ReviewerFactory(league=league, user=reviewer_user)
    if scope != "unrestricted":
        ReviewAssignmentFactory(
            review_block=ReviewBlockFactory(league=league),
            reviewer=reviewer,
            team=team if scope == "team" else None,
        )
    client.force_login(reviewer_user)

    resp = client.get(_file_url(tournament, league, team, document_file))

    assert resp.status_code == 200
    resp.close()


def test_file_serve_reviewer_assigned_to_other_team_404(client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    tournament, league, team, other_team, document_file = _file_access_setup()
    reviewer_user = UserFactory()
    reviewer = ReviewerFactory(league=league, user=reviewer_user)
    ReviewAssignmentFactory(
        review_block=ReviewBlockFactory(league=league), reviewer=reviewer, team=other_team
    )
    client.force_login(reviewer_user)

    resp = client.get(_file_url(tournament, league, team, document_file))

    assert resp.status_code == 404


def test_file_serve_wrong_team_or_league_in_url_404(client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    tournament, league, team, other_team, document_file = _file_access_setup()
    other_league = make_rescue_league(tournament, abbrev="OTHR")
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))

    assert client.get(_file_url(tournament, league, other_team, document_file)).status_code == 404
    assert client.get(_file_url(tournament, other_league, team, document_file)).status_code == 404


def test_file_serve_reviewer_of_other_league_or_judge_denied(client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    tournament, league, team, _other, document_file = _file_access_setup()
    url = _file_url(tournament, league, team, document_file)

    other_reviewer = UserFactory()
    other_league = make_rescue_league(tournament, abbrev="OTHR")
    ReviewerFactory(league=other_league, user=other_reviewer)
    client.force_login(other_reviewer)
    # A reviewer grant elsewhere in the tournament makes it visible, but not this file.
    assert client.get(url).status_code == 403

    client.force_login(add_staff(tournament, "rescue.judge"))
    assert client.get(url).status_code == 403

    client.logout()
    assert client.get(url).status_code == 404


def test_several_blocks_and_reviewers_give_one_assignment_each(client):
    tournament = TournamentFactory(is_public=False)
    league = make_rescue_league(tournament)
    blocks = [ReviewBlockFactory(league=league) for _ in range(2)]
    reviewers = [ReviewerFactory(league=league) for _ in range(2)]
    client.force_login(add_member(tournament, TournamentMembership.Role.HOST))
    payload = {
        "action": "add",
        "review_block": [b.pk for b in blocks],
        "reviewer": [r.pk for r in reviewers],
    }
    _assign(client, tournament, league, payload)
    assert ReviewAssignment.objects.filter(team__isnull=True).count() == 4
