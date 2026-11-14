"""The organizer side of reviewing: reopen a submitted review, a reviewer's ask to reopen, a
declared conflict (cleared only by an organizer), and what removing a reviewer does to scores."""

import json
from datetime import timedelta

import pytest
from auditlog.models import LogEntry
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from core.models import PendingToast, TournamentMembership
from core.tests.factories import TeamFactory, TournamentFactory, UserFactory, make_rescue_league
from documents.coverage import RemovalPreview, counting_reviews, sync_coverage
from documents.models import Review, Reviewer
from documents.review_todo import rows_for
from documents.scoring import compute_document_scores
from documents.submissions import submission_rows
from documents.tests.factories import (
    DocumentFactory,
    ReviewBlockFactory,
    ReviewerFactory,
    ReviewFactory,
    ReviewQuestionFactory,
    SubmissionFactory,
    assign_reviewer,
    post_review_submit,
    unassign_reviewer,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def world():
    tournament = TournamentFactory()
    league = make_rescue_league(tournament)
    config = DocumentFactory(league=league, name="TDP", requirement="required")
    block = ReviewBlockFactory(document=config, title="Design")
    question = ReviewQuestionFactory(review_block=block, scale_least=1, scale_most=6)
    team = TeamFactory(league=league, name="Alpha")
    other_team = TeamFactory(league=league, name="Bravo")
    now = timezone.now() - timedelta(hours=1)
    submission = SubmissionFactory(team=team, document=config, submitted_at=now)
    other_submission = SubmissionFactory(team=other_team, document=config, submitted_at=now)
    reviewer = ReviewerFactory(league=league)
    host = UserFactory()
    TournamentMembership.objects.create(user=host, tournament=tournament, role="host")
    return {
        "tournament": tournament,
        "league": league,
        "config": config,
        "block": block,
        "question": question,
        "team": team,
        "other_team": other_team,
        "submission": submission,
        "other_submission": other_submission,
        "reviewer": reviewer,
        "user": reviewer.user,
        "host": host,
    }


def _assign(world, reviewer=None, team=None):
    return assign_reviewer(world["block"], reviewer or world["reviewer"], team)


def _review(world, submission=None, user=None, **fields):
    submission = submission or world["submission"]
    fields.setdefault("scores", {str(world["question"].id): 4})
    fields.setdefault("submitted_at", timezone.now())
    fields.setdefault("reviewed_version", submission.submitted_version())
    return ReviewFactory(submission=submission, reviewer=user or world["user"], **fields)


def _url(world, page, team=None):
    return reverse(
        f"documents:review_{page}",
        kwargs={
            "slug": world["tournament"].slug,
            "abbrev": world["league"].abbrev,
            "pk": world["config"].pk,
            "team_pk": (team or world["team"]).pk,
        },
    )


def _messages(response):
    return [str(m) for m in response.context["messages"]]


def _save(client, world, value):
    return client.post(
        _url(world, "save"),
        json.dumps({"kind": "score", "key": str(world["question"].id), "value": value}),
        content_type="application/json",
    )


def _scores(world):
    return compute_document_scores(world["config"])


# -- reopen ---------------------------------------------------------------


def test_host_reopens_review_scores_kept_and_reviewer_emailed_after_commit(
    client, world, django_capture_on_commit_callbacks
):
    review = _review(world)
    client.force_login(world["host"])

    with django_capture_on_commit_callbacks(execute=False) as callbacks:
        response = client.post(_url(world, "reopen"), {"reviewer": world["user"].pk}, follow=True)
    assert mail.outbox == []  # nothing is sent while the tournament lock is held
    for callback in callbacks:
        callback()

    review.refresh_from_db()
    assert review.submitted_at is None and review.reopened_at is not None
    assert review.scores == {str(world["question"].id): 4}
    assert f"Review reopened. {world['user'].email} will be told." in _messages(response)
    (message,) = mail.outbox
    assert message.to == [world["user"].email]
    assert "Your review of Alpha (TDP) was reopened. You can change it and submit again." in (
        message.body
    )
    assert _url(world, "team") in message.body
    assert "Alpha" in message.subject


def test_reopen_in_mail_test_mode_reopens_without_sending(
    client, world, settings, django_capture_on_commit_callbacks
):
    settings.MAIL_TEST_MODE = True
    review = _review(world)
    client.force_login(world["host"])

    with django_capture_on_commit_callbacks(execute=True):
        client.post(_url(world, "reopen"), {"reviewer": world["user"].pk})

    review.refresh_from_db()
    assert review.submitted_at is None and review.reopened_at is not None
    assert mail.outbox == []


def test_reopen_is_logged(client, world):
    review = _review(world)
    client.force_login(world["host"])
    client.post(_url(world, "reopen"), {"reviewer": world["user"].pk})
    entry = LogEntry.objects.filter(
        content_type__model="review", object_pk=str(review.pk), action=LogEntry.Action.UPDATE
    ).latest("timestamp")
    assert {"submitted_at", "reopened_at"} <= set(entry.changes)


def test_reopen_refuses_a_review_in_the_wrong_state(client, world):
    draft = _review(world, submitted_at=None)
    client.force_login(world["host"])
    body = {"reviewer": world["user"].pk}
    assert client.post(_url(world, "reopen"), body).status_code == 409
    draft.submitted_at = timezone.now()
    draft.conflict_declared_at = timezone.now()
    draft.save()
    assert client.post(_url(world, "reopen"), body).status_code == 409
    draft.refresh_from_db()
    assert draft.submitted_at is not None and mail.outbox == []


def test_clear_conflict_refuses_a_review_without_one(client, world):
    _review(world)
    client.force_login(world["host"])
    response = client.post(_url(world, "clear_conflict"), {"reviewer": world["user"].pk})
    assert response.status_code == 409


def test_reviewer_cannot_reopen(client, world):
    review = _review(world)
    client.force_login(world["user"])
    assert client.post(_url(world, "reopen"), {"reviewer": world["user"].pk}).status_code == 403
    review.refresh_from_db()
    assert review.submitted_at is not None


def test_reopen_blocked_in_archived_tournament(client, world):
    review = _review(world)
    world["tournament"].is_archived = True
    world["tournament"].save()
    client.force_login(world["host"])
    response = client.post(_url(world, "reopen"), {"reviewer": world["user"].pk})
    assert response.status_code == 423
    review.refresh_from_db()
    assert review.submitted_at is not None


def test_reopened_review_editable_again(client, world):
    _assign(world)
    _review(world)
    client.force_login(world["user"])
    assert _save(client, world, 5).status_code == 409
    client.force_login(world["host"])
    client.post(_url(world, "reopen"), {"reviewer": world["user"].pk})
    client.force_login(world["user"])
    assert _save(client, world, 5).status_code == 200
    assert post_review_submit(client, _url(world, "submit"), world["submission"]).status_code == 200


def test_reopen_clears_reopen_requested(client, world):
    review = _review(world, reopen_requested_at=timezone.now())
    client.force_login(world["host"])
    client.post(_url(world, "reopen"), {"reviewer": world["user"].pk})
    review.refresh_from_db()
    assert review.reopen_requested_at is None


# -- ask to reopen --------------------------------------------------------


def test_ask_reopen_toasts_hosts_once_naming_team_and_document(client, world):
    _assign(world)
    review = _review(world)
    client.force_login(world["user"])

    response = client.post(_url(world, "ask_reopen"), follow=True)
    client.post(_url(world, "ask_reopen"))

    review.refresh_from_db()
    assert review.reopen_requested_at is not None
    assert "Organizers were told." in _messages(response)
    (toast,) = PendingToast.objects.filter(recipient=world["host"])
    assert toast.text == (f"{world['user'].email} asks to reopen their review of Alpha (TDP).")
    assert not PendingToast.objects.filter(recipient=world["user"]).exists()


def test_ask_reopen_shows_pill_and_sends_no_email(client, world):
    _assign(world)
    _review(world)
    client.force_login(world["user"])
    client.post(_url(world, "ask_reopen"))
    assert mail.outbox == []
    client.force_login(world["host"])
    page = client.get(reverse("documents:submissions", kwargs={"slug": world["tournament"].slug}))
    assert "Reopen requested" in page.content.decode()


def test_ask_reopen_only_for_own_submitted_review(client, world):
    _assign(world)
    draft = _review(world, submitted_at=None)
    client.force_login(world["user"])
    response = client.post(_url(world, "ask_reopen"), follow=True)
    draft.refresh_from_db()
    assert draft.reopen_requested_at is None
    assert not PendingToast.objects.exists()
    assert "Only a submitted review can be reopened." in _messages(response)
    # No review at all: nothing to ask about.
    assert client.post(_url(world, "ask_reopen", world["other_team"])).status_code == 302
    assert not Review.objects.filter(submission=world["other_submission"]).exists()
    # An organizer who does not review cannot ask.
    client.force_login(world["host"])
    assert client.post(_url(world, "ask_reopen")).status_code == 403


def test_review_page_offers_ask_to_reopen_when_submitted(client, world):
    _assign(world)
    _review(world)
    client.force_login(world["user"])
    page = client.get(_url(world, "team")).content.decode()
    assert "Need a change? Ask an organizer to reopen it" in page
    client.post(_url(world, "ask_reopen"))
    page = client.get(_url(world, "team")).content.decode()
    assert "Reopen requested" in page


# -- declared conflict ----------------------------------------------------


def _declare(client, world, reason="My cousin is on this team"):
    _assign(world)
    client.force_login(world["user"])
    return client.post(_url(world, "conflict"), {"reason": reason}, follow=True)


def test_declared_conflict_removes_team_from_list_and_scores(client, world):
    _assign(world)
    _review(world)
    assert rows_for(world["user"], world["config"])[0].team == world["team"]
    assert _scores(world)[world["team"].pk]["reviewed"] is True

    response = _declare(client, world)

    assert "Conflict declared. Alpha is off your list." in _messages(response)
    assert all(r.team != world["team"] for r in rows_for(world["user"], world["config"]))
    assert _scores(world)[world["team"].pk]["reviewed"] is False
    review = Review.objects.get(submission=world["submission"], reviewer=world["user"])
    assert review.conflict_reason == "My cousin is on this team"
    assert review.conflict_declared_at is not None
    assert review.scores  # kept


def test_declared_conflict_requires_reason(client, world):
    _assign(world)
    client.force_login(world["user"])
    for reason in ("", "   ", "x" * 301):
        response = client.post(_url(world, "conflict"), {"reason": reason}, follow=True)
        assert not Review.objects.filter(conflict_declared_at__isnull=False).exists()
        assert response.redirect_chain
    assert not Review.objects.filter(submission=world["submission"]).exists()


def test_declared_conflict_creates_review_on_first_save(client, world):
    _declare(client, world)
    assert Review.objects.get(submission=world["submission"]).conflict_declared_at


def test_declared_conflict_blocks_page_save_and_file(client, world):
    _declare(client, world)
    assert client.get(_url(world, "team")).status_code == 403
    assert _save(client, world, 3).status_code == 403
    file_url = reverse(
        "documents:review_file",
        kwargs={
            "slug": world["tournament"].slug,
            "abbrev": world["league"].abbrev,
            "pk": world["config"].pk,
            "team_pk": world["team"].pk,
            "question_id": "q1",
        },
    )
    assert client.get(file_url).status_code == 403
    page = client.get(_url(world, "team"))
    assert "You declared a conflict with this team." in page.content.decode()


def test_status_shows_conflict_declared_pill_with_reason(client, world):
    _assign(world)
    _declare(client, world, "Former teammate")
    client.force_login(world["host"])
    page = client.get(
        reverse("documents:submissions", kwargs={"slug": world["tournament"].slug})
    ).content.decode()
    assert "Conflict declared" in page and "Former teammate" in page
    assert "Clear conflict" in page


def test_reviewer_not_expected_after_conflict_declared(client, world):
    _assign(world)
    _declare(client, world)
    rows = {
        r.team.pk: r
        for r in submission_rows(world["tournament"], [world["league"]], with_reviewers=True)
    }
    (progress,) = rows[world["team"].pk].reviewers
    assert progress.state == "conflict_declared"
    assert progress.conflict_reason == "My cousin is on this team"
    assert not progress.expected and not progress.missing
    assert rows[world["team"].pk].reviewers_expected == 0


def test_reviewer_cannot_clear_conflict(client, world):
    _assign(world)
    _declare(client, world)
    assert (
        client.post(_url(world, "clear_conflict"), {"reviewer": world["user"].pk}).status_code
        == 403
    )
    assert Review.objects.get(submission=world["submission"]).conflict_declared_at


def test_organizer_clear_conflict_returns_team_with_scores(client, world):
    _assign(world)
    _review(world)
    _declare(client, world)
    client.force_login(world["host"])

    response = client.post(
        _url(world, "clear_conflict"), {"reviewer": world["user"].pk}, follow=True
    )

    assert response.status_code == 200
    review = Review.objects.get(submission=world["submission"])
    assert review.conflict_declared_at is None and review.conflict_reason == ""
    assert rows_for(world["user"], world["config"])[0].team == world["team"]
    assert _scores(world)[world["team"].pk]["reviewed"] is True
    assert LogEntry.objects.filter(
        content_type__model="review", object_pk=str(review.pk), action=LogEntry.Action.UPDATE
    ).exists()


def test_clear_conflict_reopens_when_team_resubmitted_meanwhile(client, world):
    _assign(world)
    review = _review(world)
    _declare(client, world)
    newer = world["submission"].record_version(late=False, at=timezone.now())
    client.force_login(world["host"])
    client.post(_url(world, "clear_conflict"), {"reviewer": world["user"].pk})
    review.refresh_from_db()
    assert review.submitted_at is None and review.changed_at is not None
    assert review.reviewed_version_id != newer.pk
    (row,) = [r for r in rows_for(world["user"], world["config"]) if r.team == world["team"]]
    assert row.state == "changed"
    client.force_login(world["user"])
    assert _save(client, world, 5).status_code == 200


def test_declare_dialog_text_states_only_organizer_clears(client, world):
    _assign(world)
    _review(world, submitted_at=None)
    client.force_login(world["user"])
    page = client.get(_url(world, "team")).content.decode()
    assert "I have a conflict with this team" in page
    assert (
        "You cannot undo this yourself. An organizer can clear it, and then this team "
        "returns to your list with your earlier scores." in page
    )


def test_conflict_declared_in_archived_tournament_refused(client, world):
    _assign(world)
    world["tournament"].is_archived = True
    world["tournament"].save()
    client.force_login(world["user"])
    assert client.post(_url(world, "conflict"), {"reason": "x"}).status_code == 423


# -- removal --------------------------------------------------------------


def test_revoked_reviewer_scores_do_not_count(world):
    _assign(world)
    _review(world)
    assert _scores(world)[world["team"].pk]["reviewed"] is True
    Reviewer.objects.filter(user=world["user"]).delete()
    assert _scores(world)[world["team"].pk]["reviewed"] is False


def test_counting_reviews_counts_submitted_only(world):
    _assign(world)
    _review(world)
    _review(world, submission=world["other_submission"], submitted_at=None)
    assert counting_reviews(world["user"], world["tournament"], "rescue") == 1
    other = _review(world, user=ReviewerFactory(league=world["league"]).user)
    assert counting_reviews(other.reviewer, world["tournament"], "rescue") == 1
    assert counting_reviews(world["host"], world["tournament"], "rescue") == 0
    assert counting_reviews(world["user"], world["tournament"], "soccer") == 0


def test_unassign_reviewer_from_team_drops_their_scores_for_that_team_only(world):
    mine = _assign(world, team=world["team"])
    _assign(world, team=world["other_team"])
    _review(world)
    _review(world, submission=world["other_submission"])

    assert RemovalPreview(world["config"]).dropped(world["reviewer"], world["team"]) == 1
    unassign_reviewer(mine)

    scores = _scores(world)
    assert scores[world["team"].pk]["reviewed"] is False
    assert scores[world["other_team"].pk]["reviewed"] is True
    assert Review.objects.get(submission=world["submission"]).unassigned_at is not None


def test_unassign_all_teams_assignment_drops_scores_of_teams_no_longer_covered(world):
    everything = _assign(world)
    _assign(world, reviewer=ReviewerFactory(league=world["league"]), team=world["other_team"])
    _review(world)
    _review(world, submission=world["other_submission"])
    unassign_reviewer(everything)
    scores = _scores(world)
    assert not scores[world["team"].pk]["reviewed"]
    assert not scores[world["other_team"].pk]["reviewed"]


def test_reassign_restores_scores(world):
    assignment = _assign(world, team=world["team"])
    _assign(world, team=world["other_team"])
    review = _review(world)
    unassign_reviewer(assignment)
    assert not _scores(world)[world["team"].pk]["reviewed"]
    _assign(world, team=world["team"])
    review.refresh_from_db()
    assert review.unassigned_at is None
    assert _scores(world)[world["team"].pk]["reviewed"] is True


def test_reassign_reopens_review_when_team_resubmitted_meanwhile(world):
    assignment = _assign(world, team=world["team"])
    _assign(world, team=world["other_team"])
    review = _review(world)
    unassign_reviewer(assignment)
    world["submission"].record_version(late=False, at=timezone.now())
    _assign(world, team=world["team"])
    review.refresh_from_db()
    assert review.submitted_at is None and review.changed_at is not None


def test_unassigned_review_kept_not_deleted(world):
    assignment = _assign(world, team=world["team"])
    _assign(world, team=world["other_team"])
    review = _review(world)
    unassign_reviewer(assignment)
    assert Review.objects.filter(pk=review.pk).exists()


def test_removal_preview_counts_everything_when_the_last_assignment_goes(world):
    _assign(world)
    _review(world)
    _review(world, submission=world["other_submission"])
    assert RemovalPreview(world["config"]).dropped(world["reviewer"], None) == 2


def test_reviewers_tab_remove_warns_with_count(client, world):
    assignment = _assign(world)
    _assign(world, reviewer=ReviewerFactory(league=world["league"]), team=world["other_team"])
    _review(world)
    _review(world, submission=world["other_submission"])
    other = ReviewerFactory(league=world["league"])
    client.force_login(world["host"])
    url = reverse("documents:reviewers", kwargs={"slug": world["tournament"].slug})
    page = client.get(url, {"document": world["config"].pk}).content.decode()
    assert "2 submitted reviews will no longer count" in page
    unassign_reviewer(assignment)
    page = client.get(url, {"document": world["config"].pk}).content.decode()
    assert "will no longer count" not in page
    assert other


def test_reviewers_tab_remove_syncs_coverage(client, world):
    first = _assign(world, team=world["team"])
    _assign(world, team=world["other_team"])
    _review(world)
    client.force_login(world["host"])
    client.post(
        reverse("documents:reviewers", kwargs={"slug": world["tournament"].slug}),
        {
            "action": "remove",
            "document": world["config"].pk,
            "reviewer": world["reviewer"].pk,
            "team": world["team"].pk,
        },
    )
    assert not _scores(world)[world["team"].pk]["reviewed"]
    assert first.pk


def test_reviewers_tab_add_syncs_coverage(client, world):
    _assign(world, team=world["other_team"])
    review = _review(world)
    sync_coverage(world["config"])
    review.refresh_from_db()
    assert review.unassigned_at is not None
    client.force_login(world["host"])
    client.post(
        reverse("documents:reviewers", kwargs={"slug": world["tournament"].slug}),
        {
            "action": "add",
            "document": world["config"].pk,
            "reviewer": [world["reviewer"].pk],
            "team": [world["team"].pk],
        },
    )
    review.refresh_from_db()
    assert review.unassigned_at is None


def test_role_regrant_then_assignment_reopens_review_when_team_resubmitted_meanwhile(world):
    from core.models import StaffGrant
    from documents.models import sync_reviewer_rows

    grant = StaffGrant.objects.create(
        tournament=world["tournament"], user=world["user"], role="rescue.reviewer"
    )
    review = _review(world)
    grant.delete()
    sync_reviewer_rows(world["tournament"], revoked=grant)
    assert not Reviewer.objects.filter(user=world["user"]).exists()
    world["submission"].record_version(late=False, at=timezone.now())
    StaffGrant.objects.create(
        tournament=world["tournament"], user=world["user"], role="rescue.reviewer"
    )
    sync_reviewer_rows(world["tournament"])
    review.refresh_from_db()
    # The revoke took the assignments with it: nothing comes back until they are assigned again.
    assert review.unassigned_at is not None and review.submitted_at is not None
    _assign(world, reviewer=Reviewer.objects.get(user=world["user"], league=world["league"]))
    review.refresh_from_db()
    assert review.unassigned_at is None
    assert review.submitted_at is None and review.changed_at is not None


# -- only assigned reviewers cover a document -------------------------------


def test_reviewer_without_assignment_does_not_see_opens_or_scores_the_document(client, world):
    review = _review(world)  # made before the reviewer stopped being assigned
    sync_coverage(world["config"])  # what removing the assignment does
    client.force_login(world["user"])

    assert rows_for(world["user"], world["config"]) == []
    assert (
        "TDP"
        not in client.get(
            reverse("documents:my_reviews", kwargs={"slug": world["tournament"].slug})
        ).content.decode()
    )
    assert client.get(_url(world, "team")).status_code == 403
    assert _save(client, world, 3).status_code == 403
    assert (
        client.post(_url(world, "conflict"), {"reason": "x"}).status_code == 403
        and client.post(_url(world, "ask_reopen")).status_code == 403
    )
    assert _scores(world)[world["team"].pk]["reviewed"] is False
    review.refresh_from_db()
    assert review.conflict_declared_at is None and review.reopen_requested_at is None


def test_status_says_no_reviewer_assigned_and_reviewers_tab_names_the_document(client, world):
    _review(world)
    client.force_login(world["host"])
    status = client.get(
        reverse("documents:submissions", kwargs={"slug": world["tournament"].slug})
    ).content.decode()
    assert "No reviewer assigned" in status and world["user"].email not in status
    tab = client.get(
        reverse("documents:reviewers", kwargs={"slug": world["tournament"].slug}),
        {"document": world["config"].pk},
    ).content.decode()
    assert "No reviewer is assigned to TDP" in tab


def test_ask_again_works_after_a_team_resubmission_reopened_the_review(client, world):
    _assign(world)
    review = _review(world)
    client.force_login(world["user"])
    client.post(_url(world, "ask_reopen"))
    world["submission"].record_version(late=False, at=timezone.now())
    from documents.review_changes import reopen_reviews

    reopen_reviews(world["submission"], world["submission"].submitted_version())
    review.refresh_from_db()
    assert review.submitted_at is None and review.reopen_requested_at is None
    assert post_review_submit(client, _url(world, "submit"), world["submission"]).status_code == 200
    page = client.get(_url(world, "team")).content.decode()
    assert "Reopen requested" not in page and "Need a change?" in page
    PendingToast.objects.all().delete()
    client.post(_url(world, "ask_reopen"))
    assert PendingToast.objects.filter(recipient=world["host"]).count() == 1


def test_deleting_a_rubric_block_syncs_coverage(world):
    from documents.rubric import sync_review_blocks

    _assign(world)
    review = _review(world)
    assert review.unassigned_at is None
    sync_review_blocks(world["config"], [])  # every block goes, assignments with them
    review.refresh_from_db()
    assert review.unassigned_at is not None


def test_the_conflict_rule_binds_reviewers_on_the_file_but_not_hosts(client, world, monkeypatch):
    _assign(world)
    monkeypatch.setattr("documents.review.is_conflicted", lambda *args: ["is a team contact"])
    file_url = reverse(
        "documents:review_file",
        kwargs={
            "slug": world["tournament"].slug,
            "abbrev": world["league"].abbrev,
            "pk": world["config"].pk,
            "team_pk": world["team"].pk,
            "question_id": "q1",
        },
    )
    client.force_login(world["user"])
    assert client.get(file_url).status_code == 403
    client.force_login(world["host"])
    assert client.get(file_url).status_code == 404  # past the conflict rule: this team has no file
