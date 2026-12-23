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
from documents.graphs.rubric import scores_for_document
from documents.models import Review, Reviewer
from documents.review_changes import reopen_reviews
from documents.review_todo import rows_for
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
from tests.helpers import give_permission
from tests.world import module_world

pytestmark = pytest.mark.django_db


def build_world():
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


world = module_world(build_world)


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


def _save(client, world, value, team=None):
    return client.post(
        _url(world, "save", team),
        json.dumps({"kind": "score", "key": str(world["question"].id), "value": value}),
        content_type="application/json",
    )


def _scores(world):
    return scores_for_document(world["config"])


# -- reopen, ask to reopen ------------------------------------------------


def test_host_reopens_a_review_and_the_reviewer_edits_it_again(
    client, world, settings, django_capture_on_commit_callbacks
):
    """Slow: one world, then the reopen rule in every state it has (one login and a page per step)."""
    _assign(world)
    review = _review(world, reopen_requested_at=timezone.now())
    client.force_login(world["user"])
    assert _save(client, world, 5).status_code == 409, "a submitted review is locked"
    client.force_login(world["host"])

    with django_capture_on_commit_callbacks(execute=False) as callbacks:
        response = client.post(_url(world, "reopen"), {"reviewer": world["user"].pk}, follow=True)
    assert mail.outbox == []  # nothing is sent while the tournament lock is held
    for callback in callbacks:
        callback()

    review.refresh_from_db()
    assert review.submitted_at is None and review.reopened_at is not None
    assert review.reopen_requested_at is None, "reopening answers the ask"
    assert review.scores == {str(world["question"].id): 4}
    assert f"Review reopened. {world['user'].email} will be told." in _messages(response)
    (message,) = mail.outbox
    assert message.to == [world["user"].email]
    assert "Your review of Alpha (TDP) was reopened. You can change it and submit again." in (
        message.body
    )
    assert _url(world, "team") in message.body
    assert "Alpha" in message.subject
    entry = LogEntry.objects.filter(
        content_type__model="review", object_pk=str(review.pk), action=LogEntry.Action.UPDATE
    ).latest("timestamp")
    assert {"submitted_at", "reopened_at"} <= set(entry.changes)

    client.force_login(world["user"])
    assert _save(client, world, 5).status_code == 200, "editable again"
    assert post_review_submit(client, _url(world, "submit"), world["submission"]).status_code == 200

    # A review in the wrong state cannot be reopened, nor a conflict cleared that is not there.
    client.force_login(world["host"])
    draft = _review(world, submission=world["other_submission"], submitted_at=None)
    body = {"reviewer": world["user"].pk}
    other = world["other_team"]
    assert client.post(_url(world, "reopen", other), body).status_code == 409, "a draft"
    draft.submitted_at = timezone.now()
    draft.conflict_declared_at = timezone.now()
    draft.save()
    assert client.post(_url(world, "reopen", other), body).status_code == 409, "a conflict"
    draft.refresh_from_db()
    assert draft.submitted_at is not None and len(mail.outbox) == 1
    assert client.post(_url(world, "clear_conflict"), body).status_code == 409, "no conflict"

    settings.MAIL_TEST_MODE = True
    with django_capture_on_commit_callbacks(execute=True):
        client.post(_url(world, "reopen"), body)
    review.refresh_from_db()
    assert review.submitted_at is None and len(mail.outbox) == 1, "mail test mode sends nothing"

    world["tournament"].is_archived = True
    world["tournament"].save()
    review.submitted_at = timezone.now()
    review.save()
    assert client.post(_url(world, "reopen"), body).status_code == 423
    review.refresh_from_db()
    assert review.submitted_at is not None


def test_a_reviewer_asks_to_reopen_and_the_hosts_are_told_once(client, world):
    _assign(world)
    review = _review(world)
    client.force_login(world["user"])
    page = client.get(_url(world, "team")).content.decode()
    assert "Need a change? Ask an organizer to reopen it" in page

    response = client.post(_url(world, "ask_reopen"), follow=True)
    client.post(_url(world, "ask_reopen"))

    review.refresh_from_db()
    assert review.reopen_requested_at is not None
    assert "Organizers were told." in _messages(response)
    (toast,) = PendingToast.objects.filter(recipient=world["host"])
    assert toast.text == (f"{world['user'].email} asks to reopen their review of Alpha (TDP).")
    assert not PendingToast.objects.filter(recipient=world["user"]).exists()
    assert mail.outbox == [], "no email"
    assert "Reopen requested" in client.get(_url(world, "team")).content.decode()
    client.force_login(world["host"])
    page = client.get(reverse("documents:submissions", kwargs={"slug": world["tournament"].slug}))
    assert "Reopen requested" in page.content.decode()

    # Only a submitted review of one's own can be reopened.
    draft = _review(world, submission=world["other_submission"], submitted_at=None)
    client.force_login(world["user"])
    response = client.post(_url(world, "ask_reopen", world["other_team"]), follow=True)
    draft.refresh_from_db()
    assert draft.reopen_requested_at is None
    assert PendingToast.objects.count() == 1
    assert "Only a submitted review can be reopened." in _messages(response)
    draft.delete()
    # No review at all: nothing to ask about.
    assert client.post(_url(world, "ask_reopen", world["other_team"])).status_code == 302
    assert not Review.objects.filter(submission=world["other_submission"]).exists()
    # An organizer who does not review cannot ask.
    client.force_login(world["host"])
    assert client.post(_url(world, "ask_reopen")).status_code == 403

    # The team resubmits: the review goes back to the reviewer, who can ask again after submitting.
    client.force_login(world["user"])
    world["submission"].record_version(late=False, at=timezone.now())
    reopen_reviews(world["submission"], world["submission"].submitted_version())
    review.refresh_from_db()
    assert review.submitted_at is None and review.reopen_requested_at is None
    assert post_review_submit(client, _url(world, "submit"), world["submission"]).status_code == 200
    page = client.get(_url(world, "team")).content.decode()
    assert "Reopen requested" not in page and "Need a change?" in page
    PendingToast.objects.all().delete()
    client.post(_url(world, "ask_reopen"))
    assert PendingToast.objects.filter(recipient=world["host"]).count() == 1


# -- declared conflict ----------------------------------------------------


def test_a_declared_conflict_takes_the_team_off_the_list_and_only_an_organizer_clears_it(
    client, world
):
    """Slow: one world, declare / block / status / clear walked in order (a login and a page each)."""
    _assign(world)
    _review(world)
    team = world["team"]
    assert rows_for(world["user"], world["config"])[0].team == team
    assert _scores(world)[team.pk]["reviewed"] is True
    client.force_login(world["user"])
    for reason in ("", "   ", "x" * 301):
        response = client.post(_url(world, "conflict"), {"reason": reason}, follow=True)
        assert not Review.objects.filter(conflict_declared_at__isnull=False).exists()
        assert response.redirect_chain

    response = client.post(
        _url(world, "conflict"), {"reason": "My cousin is on this team"}, follow=True
    )

    assert "Conflict declared. Alpha is off your list." in _messages(response)
    assert all(r.team != team for r in rows_for(world["user"], world["config"]))
    assert _scores(world)[team.pk]["reviewed"] is False
    review = Review.objects.get(submission=world["submission"], reviewer=world["user"])
    assert review.conflict_reason == "My cousin is on this team"
    assert review.conflict_declared_at is not None
    assert review.scores  # kept
    assert client.get(_url(world, "team")).status_code == 403
    assert _save(client, world, 3).status_code == 403
    file_url = reverse(
        "documents:review_file",
        kwargs={
            "slug": world["tournament"].slug,
            "abbrev": world["league"].abbrev,
            "pk": world["config"].pk,
            "team_pk": team.pk,
            "question_id": "q1",
        },
    )
    assert client.get(file_url).status_code == 403
    page = client.get(_url(world, "team"))
    assert "You declared a conflict with this team." in page.content.decode()
    assert (
        client.post(_url(world, "clear_conflict"), {"reviewer": world["user"].pk}).status_code
        == 403
    ), "a reviewer cannot clear it"

    rows = {
        r.team.pk: r
        for r in submission_rows(world["tournament"], [world["league"]], with_reviewers=True)
    }
    (progress,) = rows[team.pk].reviewers
    assert progress.state == "conflict_declared"
    assert progress.conflict_reason == "My cousin is on this team"
    assert not progress.expected and not progress.missing
    assert rows[team.pk].reviewers_expected == 0
    client.force_login(world["host"])
    status = client.get(
        reverse("documents:submissions", kwargs={"slug": world["tournament"].slug})
    ).content.decode()
    assert "Conflict declared" in status and "My cousin is on this team" in status
    assert "Clear conflict" in status

    response = client.post(
        _url(world, "clear_conflict"), {"reviewer": world["user"].pk}, follow=True
    )

    assert response.status_code == 200
    review.refresh_from_db()
    assert review.conflict_declared_at is None and review.conflict_reason == ""
    assert rows_for(world["user"], world["config"])[0].team == team
    assert _scores(world)[team.pk]["reviewed"] is True
    assert LogEntry.objects.filter(
        content_type__model="review", object_pk=str(review.pk), action=LogEntry.Action.UPDATE
    ).exists()

    # Declared again, the team resubmits meanwhile: clearing hands the review back for a new look.
    client.force_login(world["user"])
    client.post(_url(world, "conflict"), {"reason": "Again"})
    newer = world["submission"].record_version(late=False, at=timezone.now())
    client.force_login(world["host"])
    client.post(_url(world, "clear_conflict"), {"reviewer": world["user"].pk})
    review.refresh_from_db()
    assert review.submitted_at is None and review.changed_at is not None
    assert review.reviewed_version_id != newer.pk
    (row,) = [r for r in rows_for(world["user"], world["config"]) if r.team == team]
    assert row.state == "changed"
    client.force_login(world["user"])
    assert _save(client, world, 5).status_code == 200

    # A first conflict on a team without a review creates the review.
    client.post(_url(world, "conflict", world["other_team"]), {"reason": "Cousin"})
    assert Review.objects.get(submission=world["other_submission"]).conflict_declared_at

    # The rule binds a reviewer on the file, not a host (who gets past it to a team with no file).
    from unittest import mock

    with mock.patch("documents.review.is_conflicted", lambda *args: ["is a team contact"]):
        assert client.get(file_url).status_code == 403
        client.force_login(world["host"])
        assert client.get(file_url).status_code == 404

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


def test_the_reviewers_tab_warns_and_keeps_coverage_in_step_with_adding_and_removing(client, world):
    assignment = _assign(world)
    _assign(world, reviewer=ReviewerFactory(league=world["league"]), team=world["other_team"])
    review = _review(world)
    _review(world, submission=world["other_submission"])
    client.force_login(world["host"])
    url = reverse("documents:reviewers", kwargs={"slug": world["tournament"].slug})
    page = client.get(url, {"document": world["config"].pk}).content.decode()
    assert "2 submitted reviews will no longer count" in page
    unassign_reviewer(assignment)
    page = client.get(url, {"document": world["config"].pk}).content.decode()
    assert "will no longer count" not in page
    review.refresh_from_db()
    assert review.unassigned_at is not None

    client.post(
        url,
        {
            "action": "add",
            "document": world["config"].pk,
            "reviewer": [world["reviewer"].pk],
            "team": [world["team"].pk],
        },
    )
    review.refresh_from_db()
    assert review.unassigned_at is None, "adding syncs coverage"
    assert _scores(world)[world["team"].pk]["reviewed"] is True

    client.post(
        url,
        {
            "action": "remove",
            "document": world["config"].pk,
            "reviewer": world["reviewer"].pk,
            "team": world["team"].pk,
        },
    )
    assert not _scores(world)[world["team"].pk]["reviewed"], "removing syncs coverage"


def test_role_regrant_then_assignment_reopens_review_when_team_resubmitted_meanwhile(world):
    from core.people.service import take_role

    grant = give_permission(world["user"], world["tournament"], "rescue.reviewer")
    review = _review(world)
    take_role(grant.person, grant.role)
    assert not Reviewer.objects.filter(user=world["user"]).exists()
    world["submission"].record_version(late=False, at=timezone.now())
    give_permission(world["user"], world["tournament"], "rescue.reviewer")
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


def test_deleting_a_rubric_block_syncs_coverage(world):
    from documents.rubric import sync_review_blocks

    _assign(world)
    review = _review(world)
    assert review.unassigned_at is None
    sync_review_blocks(world["config"], [])  # every block goes, assignments with them
    review.refresh_from_db()
    assert review.unassigned_at is not None
