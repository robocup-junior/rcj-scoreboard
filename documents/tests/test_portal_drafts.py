"""A team's answers are a draft until Submit: per-question autosave, the Submit version reviewers
read, and the endpoints' gates."""

import json
import re
from datetime import timedelta

import pytest
from auditlog.models import LogEntry
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from core.models import TournamentMembership
from core.tests.factories import TeamFactory, TournamentFactory, UserFactory, make_rescue_league
from documents.models import Document, Submission, SubmissionFile
from documents.scoring import compute_document_scores
from documents.submissions import missing_documents, submission_rows
from documents.submit import status_of
from documents.tests.factories import (
    DocumentFactory,
    ReviewAssignmentFactory,
    ReviewBlockFactory,
    ReviewerFactory,
    ReviewFactory,
    ReviewQuestionFactory,
    SubmissionFactory,
    team_contact,
    team_document_url,
)

pytestmark = pytest.mark.django_db

BLOCKS = [
    {
        "block_id": "b1",
        "title": "Robot",
        "questions": [
            {
                "question_id": "q_text",
                "type": "input",
                "title": "Describe your robot",
                "required": True,
                "max_length": 40,
            },
            {
                "question_id": "q_scale",
                "type": "scale",
                "title": "Confidence",
                "required": True,
                "scale": {"least": 1, "most": 5},
            },
        ],
    },
    {
        "block_id": "b2",
        "title": "Extras",
        "questions": [
            {"question_id": "q_url", "type": "url", "title": "Video link"},
            {
                "question_id": "q_pdf",
                "type": "file",
                "formats": ["pdf"],
                "title": "Team description PDF",
                "required": True,
            },
        ],
    },
]
PDF = b"%PDF-1.4 fake"


@pytest.fixture
def team():
    tournament = TournamentFactory(is_public=False)
    team = TeamFactory(league=make_rescue_league(tournament), name="Alpha")
    DocumentFactory(league=team.league, name="TDP", blocks=BLOCKS, requirement="required")
    return team


@pytest.fixture
def config(team):
    return Document.objects.get(league=team.league)


@pytest.fixture
def contact(client, team):
    user = team_contact(team)
    client.force_login(user)
    return user


def _url(team, name):
    return team_document_url(team.league.tournament, team, None, name)


def _post(client, team, name, payload=None):
    return client.post(_url(team, name), json.dumps(payload or {}), content_type="application/json")


def _save(client, team, question_id, value, base=""):
    return _post(
        client,
        team,
        "answer",
        {"question_id": question_id, "value": value, "base_revision": base},
    )


def _upload(client, team, question_id="q_pdf", name="tdp.pdf", data=PDF, ctype="application/pdf"):
    return client.post(
        _url(team, "answer_file"),
        {"question_id": question_id, "file": SimpleUploadedFile(name, data, content_type=ctype)},
    )


def _fill(client, team):
    assert _save(client, team, "q_text", "<p>Fast robot</p>").status_code == 200
    assert _save(client, team, "q_scale", 4).status_code == 200
    assert _upload(client, team).status_code == 200


def _submission(team):
    return Submission.objects.get(team=team)


def test_autosave_keeps_draft_without_required_answers(client, team, contact):
    response = _save(client, team, "q_url", "https://example.org/v")

    assert response.status_code == 200
    body = response.json()
    assert body["conflict"] is False and body["current"] is None
    assert body["revision"] and body["saved_at"]
    submission = _submission(team)
    assert submission.answers == {"q_url": "https://example.org/v"}
    assert submission.submitted_at is None
    # Blanking an answer removes it; the draft is not "invalid" for lacking required answers.
    assert _save(client, team, "q_url", "  ", base=body["revision"]).status_code == 200
    assert _submission(team).answers == {}


def test_autosave_validates_only_the_shape_of_that_question(client, team, contact):
    for question_id, value in (
        ("q_text", "x" * 41),
        ("q_scale", 9),
        ("q_scale", "many"),
        ("q_url", "javascript:alert(1)"),
        ("q_pdf", "text"),
        ("q_missing", "x"),
    ):
        response = _save(client, team, question_id, value)
        assert response.status_code == 400, (question_id, value)
        assert response.json()["error"]
    assert _submission(team).answers == {}


def test_autosave_creates_no_version(client, team, contact):
    _fill(client, team)

    submission = _submission(team)
    assert submission.versions.count() == 0
    assert submission.submitted_at is None
    assert status_of(submission)["key"] == "draft"


def test_submit_refuses_missing_required_and_lists_them(client, team, contact):
    _save(client, team, "q_text", "<p>Fast robot</p>")

    response = _post(client, team, "submit", {"share": False})

    assert response.status_code == 400
    assert response.json()["missing"] == [
        {"question_id": "q_scale", "title": "Confidence", "block_title": "Robot"},
        {"question_id": "q_pdf", "title": "Team description PDF", "block_title": "Extras"},
    ]
    submission = _submission(team)
    assert submission.submitted_at is None and submission.versions.count() == 0


def test_submit_creates_version_and_sets_submitted_at(client, team, contact):
    _fill(client, team)

    response = _post(client, team, "submit", {"share": True})

    assert response.status_code == 200
    body = response.json()
    submission = _submission(team)
    version = submission.versions.get()
    assert body["version"] == version.pk and body["late"] is False
    assert submission.submitted_at is not None and not submission.late
    assert submission.public is True
    assert version.answers == {"q_text": "<p>Fast robot</p>", "q_scale": 4}
    assert [f["question_id"] for f in version.files] == ["q_pdf"]
    assert version.saved_by is None
    assert status_of(submission) == {"key": "submitted", "answered": 3, "required": 3, "total": 4}
    # A second click on the same draft adds no version.
    assert _post(client, team, "submit", {}).status_code == 200
    assert submission.versions.count() == 1


def test_a_blank_form_is_not_submitted(client, team, config, contact):
    config.blocks = [{"block_id": "b", "title": "B", "questions": [BLOCKS[1]["questions"][0]]}]
    config.save()

    response = _post(client, team, "submit", {})

    assert response.status_code == 400 and response.json()["error"]
    assert not Submission.objects.filter(team=team, submitted_at__isnull=False).exists()


def test_edit_after_submit_is_changes_not_submitted(client, team, contact):
    _fill(client, team)
    _post(client, team, "submit", {})
    first = _submission(team)
    submitted_at = first.submitted_at

    _save(client, team, "q_scale", 2)

    submission = _submission(team)
    assert status_of(submission)["key"] == "changed"
    assert submission.versions.count() == 1 and submission.submitted_at == submitted_at
    assert submission.versions.get().answers["q_scale"] == 4  # the kept version is untouched

    assert _post(client, team, "submit", {}).status_code == 200
    submission = _submission(team)
    assert submission.versions.count() == 2 and submission.submitted_at > submitted_at
    assert status_of(submission)["key"] == "submitted"


def test_a_replaced_file_is_changes_and_the_submitted_one_stays(client, team, contact):
    _fill(client, team)
    _post(client, team, "submit", {})
    kept = _submission(team).versions.get().files[0]

    assert _upload(client, team, name="new.pdf", data=PDF + b" more").status_code == 200

    submission = _submission(team)
    assert status_of(submission)["key"] == "changed"
    assert submission.files.get().original_name == "new.pdf"
    assert submission.versions.get().files[0] == kept
    from django.core.files.storage import default_storage

    assert default_storage.exists(kept["name"])


def _host(tournament):
    user = UserFactory()
    TournamentMembership.objects.create(user=user, tournament=tournament, role="host")
    return user


def _my_reviews_html(client, team, config):
    """The page a reviewer of ``team``'s league sees (the document gets a one-question rubric)."""
    block = ReviewBlockFactory(document=config)
    ReviewQuestionFactory(review_block=block)
    reviewer_row = ReviewerFactory(league=team.league)
    ReviewAssignmentFactory(review_block=block, reviewer=reviewer_row)
    reviewer = reviewer_row.user
    client.force_login(reviewer)
    url = reverse("documents:my_reviews", kwargs={"slug": team.league.tournament.slug})
    return client.get(url).content.decode()


def test_review_reads_last_submitted_version(client, team, config, contact):
    _fill(client, team)
    _post(client, team, "submit", {})
    _save(client, team, "q_text", "<p>DRAFT-ONLY</p>")
    assert _upload(client, team, name="draft.pdf", data=PDF + b"!").status_code == 200
    todo = _my_reviews_html(client, team, config)  # logs in an assigned reviewer
    kwargs = {
        "slug": team.league.tournament.slug,
        "abbrev": team.league.abbrev,
        "pk": config.pk,
    }

    page = client.get(reverse("documents:review_team", kwargs={**kwargs, "team_pk": team.pk}))

    html = page.content.decode()
    assert "Fast robot" in html and "DRAFT-ONLY" not in html
    assert "tdp.pdf" in html and "draft.pdf" not in html
    file_url = reverse(
        "documents:review_file", kwargs={**kwargs, "team_pk": team.pk, "question_id": "q_pdf"}
    )
    served = client.get(file_url)
    assert served.status_code == 200 and b"".join(served.streaming_content) == PDF
    # My reviews lists the team because of its submission.
    assert "Alpha" in todo


def test_a_draft_only_team_is_not_on_my_reviews_nor_its_files_served(client, team, config, contact):
    _upload(client, team)
    _save(client, team, "q_text", "<p>DRAFT-ONLY</p>")
    kwargs = {
        "slug": team.league.tournament.slug,
        "abbrev": team.league.abbrev,
        "pk": config.pk,
    }

    todo = _my_reviews_html(client, team, config)
    client.force_login(_host(team.league.tournament))
    served = client.get(
        reverse(
            "documents:review_file",
            kwargs={**kwargs, "team_pk": team.pk, "question_id": "q_pdf"},
        )
    )
    review = client.get(reverse("documents:review_team", kwargs={**kwargs, "team_pk": team.pk}))

    assert "Alpha" not in todo
    assert served.status_code == 404
    assert "DRAFT-ONLY" not in review.content.decode()


def test_score_and_status_ignore_drafts(client, team, config, contact):
    other = TeamFactory(league=team.league, name="Bravo")
    config.counts_toward_ranking = True
    config.ranking_weight = 100
    config.save()
    block = ReviewBlockFactory(document=config, weight=1)
    question = ReviewQuestionFactory(review_block=block, scale_least=0, scale_most=10)
    reviewer = ReviewerFactory(league=team.league)
    ReviewAssignmentFactory(review_block=block, reviewer=reviewer)
    # Alpha submits; Bravo only has a draft that a reviewer nevertheless scored.
    _fill(client, team)
    _post(client, team, "submit", {})
    submission = _submission(team)
    drafting = SubmissionFactory(team=other, document=config, answers={"q_text": "<p>x</p>"})
    for scored in (submission, drafting):
        ReviewFactory(
            submission=scored,
            reviewer=reviewer.user,
            scores={str(question.id): 10},
            submitted_at=timezone.now(),
        )

    scores = compute_document_scores(config)
    rows = {r.team.name: r for r in submission_rows(team.league.tournament, [team.league])}

    assert scores[team.pk]["reviewed"] is True and scores[other.pk]["reviewed"] is False
    assert scores[other.pk]["score"] == 0
    assert rows["Alpha"].status == "reviewed" and rows["Bravo"].status == "draft"
    assert rows["Bravo"].handed_in_at is None
    missing = missing_documents(team.league.tournament)
    assert missing[other.pk] == [config.name] and missing[team.pk] == []


def test_concurrent_saves_keep_other_questions(client, team, contact):
    other_contact = team_contact(team, kind="member")
    second = client.__class__()
    second.force_login(other_contact)

    # Both tabs opened the page before either saved: each one's base revision is empty.
    assert _save(client, team, "q_text", "<p>One</p>").status_code == 200
    assert _save(second, team, "q_url", "https://example.org/b").status_code == 200
    assert _save(client, team, "q_scale", 3).status_code == 200

    assert _submission(team).answers == {
        "q_text": "<p>One</p>",
        "q_url": "https://example.org/b",
        "q_scale": 3,
    }


def test_same_question_conflict_reports_current_value(client, team, contact):
    second = client.__class__()
    second.force_login(team_contact(team, kind="member"))
    first = _save(client, team, "q_text", "<p>A</p>").json()

    # The other tab still holds the empty revision: its save wins and says it replaced A's.
    later = _save(second, team, "q_text", "<p>B</p>").json()

    assert later["conflict"] is True and later["current"] == "<p>A</p>"
    assert _submission(team).answers["q_text"] == "<p>B</p>"
    # The first tab saves again on its old revision: it sees B's answer.
    again = _save(client, team, "q_text", "<p>C</p>", base=first["revision"]).json()
    assert again["conflict"] is True and again["current"] == "<p>B</p>"
    # Saving on the current revision, or the same value again, is no conflict.
    fresh = _save(client, team, "q_text", "<p>D</p>", base=again["revision"]).json()
    assert fresh["conflict"] is False and fresh["current"] is None
    same = _save(second, team, "q_text", "<p>D</p>").json()
    assert same["conflict"] is False


def test_save_after_closed_deadline_is_refused(client, team, config, contact):
    _save(client, team, "q_text", "<p>Before</p>")
    config.default_deadline = timezone.now() - timedelta(minutes=1)
    config.late_policy = Document.LatePolicy.CLOSED
    config.save()

    for response in (
        _save(client, team, "q_text", "<p>After</p>"),
        _upload(client, team),
        _post(client, team, "submit", {}),
        _post(client, team, "answer_file_remove", {"question_id": "q_pdf", "file_id": 1}),
    ):
        assert response.status_code == 409
        assert "deadline" in response.json()["error"]
    submission = _submission(team)
    assert submission.answers == {"q_text": "<p>Before</p>"}
    assert not submission.files.exists() and submission.versions.count() == 0
    page = client.get(_url(team, "document")).content.decode()
    assert "Submissions closed on" in page and "<textarea" not in page


def test_a_team_switched_off_is_refused(client, team, config, contact):
    Submission.objects.create(team=team, document=config, enabled=False)

    response = _save(client, team, "q_text", "<p>x</p>")

    assert response.status_code == 409 and "not open" in response.json()["error"]


def test_accept_late_submit_marks_late_with_penalty(client, team, config, contact):
    _fill(client, team)
    config.default_deadline = timezone.now() - timedelta(hours=1)
    config.late_policy = Document.LatePolicy.ACCEPT_LATE
    config.late_penalty_percent = 20
    config.save()

    response = _post(client, team, "submit", {})

    assert response.status_code == 200 and response.json()["late"] is True
    submission = _submission(team)
    assert submission.late and submission.penalty_percent == 20
    assert submission.versions.get().late is True
    assert status_of(submission)["key"] == "late"


def test_upload_rejects_wrong_format_and_size(client, team, config, contact):
    wrong = _upload(client, team, name="notes.txt", data=b"hello", ctype="text/plain")
    assert wrong.status_code == 400 and "extension" in wrong.json()["error"]

    config.blocks[1]["questions"][1]["max_file_mb"] = 1
    config.save()
    big = _upload(client, team, data=PDF + b"x" * 1024 * 1024)
    assert big.status_code == 400 and "too large" in big.json()["error"]

    not_a_file = _upload(client, team, question_id="q_text")
    assert not_a_file.status_code == 400
    assert not SubmissionFile.objects.exists()


def test_a_file_can_be_replaced_removed_and_downloaded_by_the_team(client, team, contact):
    first = _upload(client, team).json()
    assert first["name"] == "tdp.pdf" and first["size"] == len(PDF) and first["url"]
    assert b"".join(client.get(first["url"]).streaming_content) == PDF

    replaced = _upload(client, team, name="v2.pdf", data=PDF + b"2").json()
    assert replaced["name"] == "v2.pdf" and SubmissionFile.objects.count() == 1
    assert client.get(first["url"]).status_code == 404  # the replaced file is gone

    removed = _post(
        client, team, "answer_file_remove", {"question_id": "q_pdf", "file_id": replaced["id"]}
    )
    assert removed.status_code == 200 and removed.json()["revision"]
    assert not SubmissionFile.objects.exists()


def test_a_question_with_max_files_keeps_several_refuses_one_more_and_removes_by_id(
    client, team, config, contact
):
    config.blocks[1]["questions"][1]["max_files"] = 3
    config.save()
    ids = [_upload(client, team, name=f"{n}.pdf").json()["id"] for n in "abc"]

    fourth = _upload(client, team, name="d.pdf")
    assert fourth.status_code == 400 and "at most 3 files" in fourth.json()["error"]

    removed = _post(client, team, "answer_file_remove", {"question_id": "q_pdf", "file_id": ids[1]})
    assert removed.status_code == 200
    assert list(SubmissionFile.objects.values_list("pk", flat=True)) == [ids[0], ids[2]]
    assert _upload(client, team, name="d.pdf").status_code == 200


def test_the_page_shows_the_draft_and_has_no_form_post(client, team, contact):
    _save(client, team, "q_text", "<p>Fast robot</p>")

    page = client.get(_url(team, "document"))

    assert page.status_code == 200 and "Fast robot" in page.content.decode()
    assert "multipart/form-data" not in page.content.decode()
    assert client.post(_url(team, "document"), {"q_text": "x"}).status_code == 405


def test_contact_of_other_team_gets_404_on_endpoints(client, team, contact):
    stranger = TeamFactory(league=team.league, name="Other")
    pages = {
        name: _url(stranger, name)
        for name in ("answer", "answer_file", "answer_file_remove", "submit")
    }

    for name, url in pages.items():
        response = client.post(url, "{}", content_type="application/json")
        assert response.status_code == 404, name
    assert client.get(pages["answer_file"] + "?question_id=q_pdf&file=1").status_code == 404
    assert not Submission.objects.filter(team=stranger).exists()
    # A visitor who is not signed in is sent to sign in, before any lookup.
    client.logout()
    for name, url in pages.items():
        assert client.post(url, "{}", content_type="application/json").status_code == 302, name


def test_view_as_team_save_is_audited_as_staff(client, team):
    host = _host(team.league.tournament)
    client.force_login(host)

    assert _save(client, team, "q_text", "<p>Fast robot</p>").status_code == 200
    assert _save(client, team, "q_scale", 4).status_code == 200
    assert _upload(client, team).status_code == 200
    assert _post(client, team, "submit", {}).status_code == 200

    entries = LogEntry.objects.filter(additional_data__as_team=True)
    assert entries.exists()
    for entry in entries:
        assert entry.actor == host
        assert entry.additional_data["team"] == team.pk
        assert entry.additional_data["source"] == "portal"
    assert _submission(team).versions.get().saved_by == host


def test_a_contacts_save_is_not_marked_as_team(client, team, contact):
    _save(client, team, "q_text", "<p>x</p>")

    assert not LogEntry.objects.filter(additional_data__as_team=True).exists()
    entry = LogEntry.objects.filter(additional_data__source="portal").first()
    assert entry is not None and entry.actor == contact


def test_a_save_without_a_value_is_refused_and_keeps_the_answer(client, team, contact):
    _save(client, team, "q_url", "https://example.org/v")

    response = _post(client, team, "answer", {"question_id": "q_url"})

    assert response.status_code == 400
    assert _submission(team).answers == {"q_url": "https://example.org/v"}


def test_resaving_an_unchanged_value_keeps_the_revision(client, team, contact):
    first = _save(client, team, "q_url", "https://example.org/v").json()

    again = _save(client, team, "q_url", "https://example.org/v", base=first["revision"]).json()

    assert again["revision"] == first["revision"] and again["conflict"] is False
    assert _submission(team).answer_revisions == {"q_url": first["revision"]}
    # Another tab that holds the revision still saves without a conflict.
    other = _save(client, team, "q_url", "https://example.org/w", base=first["revision"]).json()
    assert other["conflict"] is False


def test_autosave_audits_the_answers_but_not_the_revision_stamps(client, team, contact):
    _save(client, team, "q_url", "https://example.org/v")

    entry = LogEntry.objects.filter(
        content_type__model="submission", action=LogEntry.Action.UPDATE
    ).latest("pk")

    assert "answers" in entry.changes_dict
    assert "answer_revisions" not in entry.changes_dict


def test_share_toggle_after_deadline(client, team, config, contact):
    _fill(client, team)
    assert _post(client, team, "submit", {}).status_code == 200
    config.default_deadline = timezone.now() - timedelta(hours=1)
    config.late_policy = Document.LatePolicy.CLOSED
    config.save()
    before = _submission(team)
    versions, submitted_at = before.versions.count(), before.submitted_at

    on = _post(client, team, "share", {"public": True})
    off = _post(client, team, "share", {"public": False})
    on_again = _post(client, team, "share", {"public": True})

    assert (on.status_code, off.status_code, on_again.status_code) == (200, 200, 200)
    assert on_again.json() == {"public": True}
    after = _submission(team)
    assert after.public is True and after.late is False
    assert after.versions.count() == versions and after.submitted_at == submitted_at
    assert _save(client, team, "q_text", "<p>x</p>").status_code == 409  # still read-only


def test_share_refuses_a_bad_body_and_a_team_switched_off(client, team, config, contact):
    assert _post(client, team, "share", {"public": "yes"}).status_code == 400
    assert _post(client, team, "share", {}).status_code == 400
    row = Submission.objects.get(team=team, document=config)
    row.enabled = False
    row.save()
    assert _post(client, team, "share", {"public": True}).status_code == 409


def test_share_by_staff_is_audited_as_the_team(client, team):
    client.force_login(_host(team.league.tournament))
    assert _post(client, team, "share", {"public": True}).status_code == 200
    entry = LogEntry.objects.filter(object_pk=str(_submission(team).pk)).latest("timestamp")
    assert entry.additional_data["as_team"] is True


def test_submit_check_lists_missing_without_submitting(client, team, contact):
    _save(client, team, "q_url", "https://example.org")

    check = _post(client, team, "submit", {"check": True})

    assert check.status_code == 200
    assert [m["question_id"] for m in check.json()["missing"]] == ["q_text", "q_scale", "q_pdf"]
    assert check.json()["missing"][0] == {
        "question_id": "q_text",
        "title": "Describe your robot",
        "block_title": "Robot",
    }
    submission = _submission(team)
    assert submission.submitted_at is None and submission.versions.count() == 0
    _fill(client, team)
    assert _post(client, team, "submit", {"check": True}).json() == {"missing": []}
    assert _submission(team).versions.count() == 0


def test_the_page_carries_what_the_submit_script_needs(client, team, config, contact):
    deadline = timezone.now() + timedelta(minutes=30)
    config.default_deadline = deadline
    config.late_policy = Document.LatePolicy.ACCEPT_LATE
    config.late_penalty_percent = 15
    config.save()

    page = client.get(_url(team, "document")).content.decode()

    assert f'data-deadline="{deadline.isoformat()}"' in page
    assert 'data-late-policy="accept_late"' in page and 'data-penalty="15"' in page
    assert 'data-closes-at-deadline="0"' in page and "data-server-now=" in page
    assert _url(team, "submit") in page and _url(team, "share") in page
    assert "data-share" in page and "portal_submit.js" in page

    config.late_policy = Document.LatePolicy.CLOSED
    config.save()
    page = client.get(_url(team, "document")).content.decode()
    assert 'data-closes-at-deadline="1"' in page


def test_a_read_only_page_still_has_the_share_switch(client, team, config, contact):
    config.default_deadline = timezone.now() - timedelta(minutes=1)
    config.late_policy = Document.LatePolicy.CLOSED
    config.save()
    Submission.objects.update_or_create(team=team, document=config, defaults={"public": True})

    page = client.get(_url(team, "document")).content.decode()

    assert "<textarea" not in page
    assert re.search(r"data-share(?![-\w])[^>]* checked", page)
    assert re.search(r"data-submit-button[^>]* disabled", page)


def test_status_page_shows_drafts_and_keeps_them_out_of_hand_ins(client, team, contact):
    other = TeamFactory(league=team.league, name="Bravo")
    config = team.league.documents.get()
    SubmissionFactory(team=other, document=config, answers={"q_text": "<p>x</p>"})
    _fill(client, team)
    _post(client, team, "submit", {})
    tournament = team.league.tournament
    host = UserFactory()
    TournamentMembership.objects.create(user=host, tournament=tournament, role="host")
    client.force_login(host)

    page = client.get(reverse("documents:submissions", kwargs={"slug": tournament.slug}))
    html = page.content.decode()
    assert "Draft &middot; 1 of 4 answered" in html

    handed = client.get(
        reverse("documents:submissions", kwargs={"slug": tournament.slug}) + "?status=submitted"
    )
    assert [r.team.name for r in handed.context["rows"]] == ["Alpha"]
    drafts = client.get(
        reverse("documents:submissions", kwargs={"slug": tournament.slug}) + "?status=draft"
    )
    assert [r.team.name for r in drafts.context["rows"]] == ["Bravo"]


def test_hub_count_excludes_drafts(client, team):
    other = TeamFactory(league=team.league, name="Bravo")
    config = team.league.documents.get()
    SubmissionFactory(team=other, document=config, answers={"q_text": "<p>x</p>"})
    tournament = team.league.tournament
    host = UserFactory()
    TournamentMembership.objects.create(user=host, tournament=tournament, role="host")
    client.force_login(host)

    page = client.get(reverse("documents:hub", kwargs={"slug": tournament.slug}))
    cells = [c for row in page.context["rows"] for c in row["cells"]]
    assert [c["handed_in"] for c in cells] == [0]


def test_answer_file_download_is_404_when_the_document_is_off_for_the_team(client, team, contact):
    client.force_login(contact)
    stored = _upload(client, team).json()
    url = _url(team, "answer_file") + f"?question_id=q_pdf&file={stored['id']}"
    served = client.get(url)
    assert served.status_code == 200
    for closer in served._resource_closers:  # not served.close(): it closes the test's connection
        closer()
    for document in Document.objects.filter(league=team.league):
        document.requirement = "off"
        document.save()
    assert client.get(url).status_code == 404
