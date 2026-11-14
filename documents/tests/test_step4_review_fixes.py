"""Regression tests for the step 4 (Materials) review findings, one section per finding."""

import json

import pytest
from django.urls import reverse
from django.utils import timezone

from core.tests.factories import TeamFactory, UserFactory
from documents.models import Document, Submission
from documents.tests.factories import (
    SITE_TYPE_NAMES,
    ReviewAssignmentFactory,
    ReviewerFactory,
    SubmissionFactory,
    SubmissionFileFactory,
    item_pk,
    seed_item,
    team_contact,
    team_document_url,
)

pytestmark = pytest.mark.django_db


def _review_url(league, page, kind, **extra):
    pk = kind if isinstance(kind, int) else item_pk(league, kind)
    return reverse(
        f"documents:review_{page}",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev, "pk": pk, **extra},
    )


# V4-4 ------------------------------------------------------------------------------------


def test_review_pages_of_a_material_that_is_not_set_up_create_no_config(
    client, host, tournament, league
):
    team = TeamFactory(league=league)
    # The host is no assigned reviewer: refused (403) before the material is even looked up.
    form = _review_url(league, "team", 999999, team_pk=team.pk)
    assert client.get(form).status_code in (403, 404)
    save_url = _review_url(league, "save", 999999, team_pk=team.pk)
    body = json.dumps({"kind": "score", "key": "1", "value": 1})
    assert client.post(save_url, body, content_type="application/json").status_code in (403, 404)
    assert not Document.objects.filter(league=league).exists()
    # So the standard set-up still creates the poster with its published rubric.
    assert seed_item(league, "poster")[1]
    poster = Document.objects.get(league=league, type__name=SITE_TYPE_NAMES["poster"])
    assert poster.review_blocks.exists()


# V4-1 ------------------------------------------------------------------------------------


def test_a_review_file_is_only_served_under_its_own_material_url(client, host, league):
    team = TeamFactory(league=league)
    tdp, _ = seed_item(league, "tdp")
    seed_item(league, "poster")
    document = Submission.objects.create(team=team, document=tdp, submitted_at=timezone.now())
    stored = SubmissionFileFactory(submission=document, question_id="q1")
    document.record_version()
    kwargs = {"team_pk": team.pk, "question_id": stored.question_id}
    served = client.get(_review_url(league, "file", "tdp", **kwargs))
    assert served.status_code == 200
    # Close only the streamed file handle: ``served.close()`` fires request_finished, which closes
    # the test's database connection (PostgreSQL then fails the next request).
    for closer in served._resource_closers:
        closer()
    assert client.get(_review_url(league, "file", "poster", **kwargs)).status_code == 404


# V4-2 ------------------------------------------------------------------------------------


def test_switching_the_hand_in_swaps_the_questions_after_a_visual_save(client, host, league):
    """The builder serialises extra keys (weight, description, ...): that is not an edit."""
    config, _ = seed_item(league, "poster")
    visual = [
        {
            "block_id": block["block_id"],
            "title": block["title"],
            "weight": 1,
            "questions": [
                {
                    **q,
                    "description": "",
                    "max_length": None,
                    "teamvote_leagues": [],
                }
                for q in block["questions"]
            ],
        }
        for block in config.blocks
    ]
    data = {
        "name": config.name,
        "requirement": "required",
        "hand_in": "link",
        "formats": "",
        "late_policy": "accept_late",
        "late_penalty_percent": "0",
        "score_mode": config.score_mode,
        "blocks_json": json.dumps(visual),
        "counts_toward_ranking": "on",
        "ranking_points": "5",
        "scoring_max_points": "5",
        "scoring_bonus_points": "0",
    }
    url = reverse(
        "documents:settings",
        kwargs={
            "slug": league.tournament.slug,
            "abbrev": league.abbrev,
            "pk": item_pk(league, "poster"),
        },
    )
    assert client.post(url, data).status_code == 302
    config.refresh_from_db()
    assert config.blocks[0]["questions"][0]["type"] == "url"


# V4-5 ------------------------------------------------------------------------------------


def test_the_hub_counts_file_hand_ins_without_answers(client, host, tournament, league):
    poster, _ = seed_item(league, "poster")
    team = TeamFactory(league=league)
    Submission.objects.create(
        team=team,
        document=poster,
        answers={},
        submitted_at=timezone.now(),
    )
    page = client.get(reverse("documents:hub", kwargs={"slug": tournament.slug}))
    cells = [
        c
        for row in page.context["rows"]
        for c in row["cells"]
        if c["config"].type.name == SITE_TYPE_NAMES["poster"]
    ]
    assert cells[0]["handed_in"] == 1


# V4-11 -----------------------------------------------------------------------------------


# V4-10 -----------------------------------------------------------------------------------


def _rubric(levels):
    return [
        {
            "client_key": "b1",
            "title": "Block",
            "questions": [
                {
                    "client_key": "q1",
                    "title": "Question",
                    "scale_least": 0,
                    "scale_most": 5,
                    "levels": levels,
                }
            ],
        }
    ]


@pytest.mark.parametrize("points", [0.5, float("nan"), float("inf")])
def test_fractional_or_non_finite_level_points_are_refused(points):
    from documents.rubric import validate_review_blocks_payload

    errors = validate_review_blocks_payload(
        _rubric([{"label": "No", "points": 0}, {"label": "Half", "points": points}])
    )
    assert any("whole numbers" in e for e in errors)


def test_whole_level_points_are_valid_including_json_floats():
    from documents.rubric import validate_review_blocks_payload

    levels = [{"label": "No", "points": 0}, {"label": "Yes", "points": 3.0}]
    assert validate_review_blocks_payload(_rubric(levels)) == []


# V4-23 -----------------------------------------------------------------------------------


# V4-13 -----------------------------------------------------------------------------------


@pytest.mark.parametrize("posted", [{}, {"rubric_json": ""}, {"rubric_json": "  \n"}])
def test_a_blank_rubric_payload_deletes_nothing(client, host, league, posted):
    config, _ = seed_item(league, "tdp")
    blocks = config.review_blocks.count()
    url = reverse(
        "documents:settings",
        kwargs={
            "slug": league.tournament.slug,
            "abbrev": league.abbrev,
            "pk": item_pk(league, "tdp"),
        },
    )
    data = {
        "name": config.name,
        "requirement": config.requirement,
        "hand_in": config.hand_in,
        "formats": ", ".join(config.file_formats),
        "late_policy": "accept_late",
        "late_penalty_percent": "0",
        "score_mode": config.score_mode,
        "blocks_json": json.dumps(config.blocks),
        "blocks_editor": "json",
        "counts_toward_ranking": "on",
        "ranking_points": "5",
    }
    response = client.post(url, data | posted)
    assert response.status_code == 302
    assert config.review_blocks.count() == blocks > 0


# V4-18 -----------------------------------------------------------------------------------


def test_updating_from_the_template_says_which_assignments_went(client, host, league):
    from documents.models import ReviewAssignment, ReviewBlock, Reviewer

    config, _ = seed_item(league, "tdp")
    custom = ReviewBlock.objects.create(
        league=league, document=config, client_key="custom", title="Custom", order=99
    )
    reviewer = Reviewer.objects.create(user=UserFactory(), league=league)
    ReviewAssignment.objects.create(review_block=custom, reviewer=reviewer)
    url = reverse(
        "documents:settings",
        kwargs={
            "slug": league.tournament.slug,
            "abbrev": league.abbrev,
            "pk": item_pk(league, "tdp"),
        },
    )
    response = client.post(url, {"action": "update_from_template", "part": "rubric"}, follow=True)
    text = " ".join(str(m) for m in response.context["messages"])
    assert "1 reviewer assignment(s)" in text
    assert not ReviewAssignment.objects.exists()
    assert "reviewer assignments of rubric blocks the template does not have" in (
        response.content.decode()
    )


def test_an_on_time_hand_in_is_not_called_overdue_after_the_deadline(client, tournament, league):
    from datetime import timedelta

    seed_item(league, "video")
    team = TeamFactory(league=league)
    config = Document.objects.get(league=league, type__name=SITE_TYPE_NAMES["video"])
    Submission.objects.create(
        team=team,
        document=config,
        answers={"link": "https://x.org"},
        submitted_at=timezone.now() - timedelta(days=2),
    )
    config.default_deadline = timezone.now() - timedelta(days=1)
    config.save()
    client.force_login(team_contact(team))
    page = client.get(
        reverse("portal:documents", kwargs={"slug": tournament.slug, "team_pk": team.pk})
    ).content.decode()
    assert "Handed in" in page
    assert "late hand-ins are accepted" not in page
    assert "changes are marked late" in page


# V4-22 -----------------------------------------------------------------------------------


def test_an_optional_leveled_question_can_be_cleared(client, host, league):
    from documents.models import Review, ReviewQuestion

    config, _ = seed_item(league, "tdp")
    team = TeamFactory(league=league)
    question = ReviewQuestion.objects.filter(review_block__document=config).first()
    question.required = False
    question.save()
    SubmissionFactory(team=team, document=config, submitted_at=timezone.now())
    # Only assigned reviewers score: the host is assigned to the questions' section here.
    reviewer = ReviewerFactory(user=host, league=league)
    ReviewAssignmentFactory(review_block=question.review_block, reviewer=reviewer)
    url = _review_url(league, "save", "tdp", team_pk=team.pk)
    picked = max(level["points"] for level in question.levels)

    def save(value):
        body = json.dumps({"kind": "score", "key": str(question.pk), "value": value})
        return client.post(url, body, content_type="application/json")

    assert save(picked).status_code == 200
    review = Review.objects.get()
    assert review.scores[str(question.pk)] == picked
    assert save("").status_code == 200
    review.refresh_from_db()
    assert str(question.pk) not in review.scores


# V4-24 -----------------------------------------------------------------------------------


def test_a_file_hand_in_needs_a_named_format(client, host, league):
    config, _ = seed_item(league, "poster")
    url = reverse(
        "documents:settings",
        kwargs={
            "slug": league.tournament.slug,
            "abbrev": league.abbrev,
            "pk": item_pk(league, "poster"),
        },
    )
    data = {
        "name": config.name,
        "requirement": "required",
        "hand_in": "file",
        "formats": " , ",
        "late_policy": "accept_late",
        "late_penalty_percent": "0",
        "score_mode": config.score_mode,
        "blocks_json": json.dumps(config.blocks),
        "blocks_editor": "json",
        "counts_toward_ranking": "on",
        "ranking_points": "5",
        "scoring_max_points": "5",
        "scoring_bonus_points": "0",
    }
    response = client.post(url, data)
    assert response.status_code == 400
    assert "at least one file format" in response.content.decode()
    assert client.post(url, {**data, "formats": "pdf, png"}).status_code == 302
    config.refresh_from_db()
    assert config.file_formats == ["pdf", "png"]


# V4-25 -----------------------------------------------------------------------------------


def test_the_hand_in_labels_are_tied_to_their_inputs(client, tournament, league):
    seed_item(league, "video")
    team = TeamFactory(league=league)
    client.force_login(team_contact(team))
    config = Document.objects.get(league=league, type__name=SITE_TYPE_NAMES["video"])
    page = client.get(team_document_url(tournament, team, config)).content.decode()
    assert 'for="q-link"' in page and 'id="q-link"' in page


# V4-9 and V4-26 --------------------------------------------------------------------------


def _portal(client, league, team, kind):
    """The team's hand-in page for the document ``kind``, with the team's contact signed in."""
    client.force_login(team_contact(team))
    config = Document.objects.get(league=league, type__name=SITE_TYPE_NAMES[kind])
    return team_document_url(league.tournament, team, config)


def _pdf(content=b"%PDF-1.4 one"):
    from django.core.files.uploadedfile import SimpleUploadedFile

    return SimpleUploadedFile("poster.pdf", content, content_type="application/pdf")


def _answer(client, url, value):
    return client.post(
        url + "answer/",
        json.dumps({"question_id": "link", "value": value}),
        content_type="application/json",
    )


def _submit(client, url):
    return client.post(url + "submit/", "{}", content_type="application/json")


def test_a_double_submit_of_a_link_keeps_one_version(client, league):
    seed_item(league, "video")
    team = TeamFactory(league=league)
    url = _portal(client, league, team, "video")
    assert _answer(client, url, "https://example.org/v").status_code == 200
    first, second = _submit(client, url), _submit(client, url)
    assert first.status_code == second.status_code == 200
    document = Submission.objects.get(
        document__league=league, document__type__name=SITE_TYPE_NAMES["video"]
    )
    assert document.versions.count() == 1
    _answer(client, url, "https://example.org/other")
    _submit(client, url)
    assert document.versions.count() == 2  # a real change is still a new version


def test_a_double_submit_of_an_upload_neither_errors_nor_duplicates(client, league):
    seed_item(league, "poster")
    team = TeamFactory(league=league)
    url = _portal(client, league, team, "poster")
    upload = url + "answer-file/"
    assert client.post(upload, {"question_id": "file", "file": _pdf()}).status_code == 200
    assert _submit(client, url).status_code == _submit(client, url).status_code == 200
    document = Submission.objects.get(
        document__league=league, document__type__name=SITE_TYPE_NAMES["poster"]
    )
    assert document.versions.count() == 1 and document.files.count() == 1
    # A different file under the same name is a change: kept as a new version.
    two = {"question_id": "file", "file": _pdf(b"%PDF-1.4 two")}
    assert client.post(upload, two).status_code == 200
    assert _submit(client, url).status_code == 200
    assert document.versions.count() == 2 and document.files.count() == 1
    with document.files.get().file.open("rb") as handle:
        assert handle.read() == b"%PDF-1.4 two"


def test_a_contacts_submit_stays_anonymous(client, league):
    seed_item(league, "video")
    team = TeamFactory(league=league)
    url = _portal(client, league, team, "video")
    _answer(client, url, "https://example.org/v")
    _submit(client, url)
    assert Submission.objects.get(document__league=league).versions.get().saved_by is None
