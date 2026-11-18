"""Reviewing a team's files: PDF and video show inline in the document pane, everything else is a
download; inline serving only ever uses an allowlisted Content-Type."""

import re

import pytest
from django.urls import reverse
from django.utils import timezone

from core.tests.factories import TeamFactory, make_rescue_league
from documents.tests.factories import (
    DocumentFactory,
    ReviewAssignmentFactory,
    ReviewBlockFactory,
    ReviewerFactory,
    ReviewQuestionFactory,
    SubmissionFactory,
    SubmissionFileFactory,
    hand_in,
    set_mentor,
)

pytestmark = pytest.mark.django_db

PDF = b"%PDF-1.4 fake"
VIDEO = b"0123456789abcdef"
BLOCKS = [
    {
        "block_id": "b1",
        "title": "Files",
        "questions": [
            {"question_id": "q_pdf", "type": "pdf", "title": "Poster"},
            {"question_id": "q_movie", "type": "movie", "title": "Video"},
            {"question_id": "q_picture", "type": "picture", "title": "Photo"},
            {"question_id": "q_zip", "type": "zip", "title": "Code"},
            {"question_id": "q_file", "type": "file", "title": "Other"},
        ],
    }
]


@pytest.fixture
def world(tournament):
    league = make_rescue_league(tournament)
    config = DocumentFactory(league=league, name="TDP", requirement="required", blocks=BLOCKS)
    block = ReviewBlockFactory(document=config)
    ReviewQuestionFactory(review_block=block)
    team = TeamFactory(league=league, name="Alpha")
    submission = SubmissionFactory(team=team, document=config)
    reviewer = ReviewerFactory(league=league)
    ReviewAssignmentFactory(review_block=block, reviewer=reviewer)
    return {
        "tournament": tournament,
        "league": league,
        "config": config,
        "team": team,
        "submission": submission,
        "reviewer": reviewer,
    }


def _store(world, question_id, name, data):
    return SubmissionFileFactory(
        submission=world["submission"],
        question_id=question_id,
        original_name=name,
        file__filename=name,
        file__data=data,
    )


def _kwargs(world):
    return {
        "slug": world["tournament"].slug,
        "abbrev": world["league"].abbrev,
        "pk": world["config"].pk,
        "team_pk": world["team"].pk,
    }


def _file_url(world, question_id):
    return reverse("documents:review_file", kwargs={**_kwargs(world), "question_id": question_id})


def _body(response):
    return b"".join(response.streaming_content)


def test_pdf_inline_disposition_and_type(client, world):
    _store(world, "q_pdf", "poster.pdf", PDF)
    hand_in(world["submission"])
    client.force_login(world["reviewer"].user)

    inline = client.get(_file_url(world, "q_pdf") + "?inline=1")
    plain = client.get(_file_url(world, "q_pdf"))

    assert inline.status_code == 200 and _body(inline) == PDF
    assert inline["Content-Type"] == "application/pdf"
    assert inline["Content-Disposition"] == 'inline; filename="poster.pdf"'
    assert inline["X-Content-Type-Options"] == "nosniff"
    assert _body(plain) == PDF
    assert inline["X-Frame-Options"] == "SAMEORIGIN"  # the page embeds it; plain stays DENY
    assert plain["X-Frame-Options"] == "DENY"
    assert plain["Content-Disposition"].startswith("attachment")
    assert plain["X-Content-Type-Options"] == "nosniff"


def test_movie_inline_supports_range(client, world):
    _store(world, "q_movie", "demo.mp4", VIDEO)
    hand_in(world["submission"])
    client.force_login(world["reviewer"].user)
    url = _file_url(world, "q_movie") + "?inline=1"

    whole = client.get(url)
    part = client.get(url, HTTP_RANGE="bytes=0-3")
    tail = client.get(url, HTTP_RANGE="bytes=-4")
    open_ended = client.get(url, HTTP_RANGE="bytes=12-")
    beyond = client.get(url, HTTP_RANGE="bytes=99-")
    inverted = client.get(url, HTTP_RANGE="bytes=5-2")
    multi = client.get(url, HTTP_RANGE="bytes=0-1,4-5")
    head = client.head(url, HTTP_RANGE="bytes=0-3")

    assert _body(whole) == VIDEO
    assert whole["Content-Type"] == "video/mp4" and whole["Accept-Ranges"] == "bytes"
    assert whole["Content-Disposition"].startswith("inline")
    assert part.status_code == 206 and _body(part) == VIDEO[0:4]
    assert part["Content-Range"] == f"bytes 0-3/{len(VIDEO)}" and part["Content-Length"] == "4"
    assert tail.status_code == 206 and _body(tail) == VIDEO[-4:]
    assert open_ended.status_code == 206 and _body(open_ended) == VIDEO[12:]
    assert inverted.status_code == 200 and _body(inverted) == VIDEO
    assert multi.status_code == 200 and _body(multi) == VIDEO
    assert head.status_code == 206 and head["Content-Length"] == "4"
    head.close()
    assert beyond.status_code == 416 and beyond["Content-Range"] == f"bytes */{len(VIDEO)}"


@pytest.mark.parametrize(
    ("question_id", "name"),
    [
        ("q_picture", "photo.png"),
        ("q_zip", "code.zip"),
        ("q_file", "notes.html"),
        ("q_pdf", "evil.html"),
        ("q_movie", "clip.svg"),
        ("q_pdf", "poster.pdf.gz"),
    ],
)
def test_picture_zip_file_stay_attachment_even_with_inline(client, world, question_id, name):
    _store(world, question_id, name, b"<script>alert(1)</script>")
    hand_in(world["submission"])
    client.force_login(world["reviewer"].user)

    response = client.get(_file_url(world, question_id) + "?inline=1")

    assert response.status_code == 200 and _body(response)
    assert response["Content-Disposition"].startswith("attachment")
    assert response["X-Content-Type-Options"] == "nosniff"


def test_download_link_kept_for_pdf(client, world):
    _store(world, "q_pdf", "poster.pdf", PDF)
    hand_in(world["submission"])
    client.force_login(world["reviewer"].user)

    html = client.get(reverse("documents:review_team", kwargs=_kwargs(world))).content.decode()

    base = _file_url(world, "q_pdf")
    assert f'href="{base}"' in html and ">Download<" in html
    assert f"{base}?inline=1" in html


def test_inline_still_refuses_draft_only_team_and_conflicted_reviewer(client, world):
    _store(world, "q_pdf", "poster.pdf", PDF)
    client.force_login(world["reviewer"].user)
    url = _file_url(world, "q_pdf") + "?inline=1"
    assert client.get(url).status_code == 404  # never submitted: only a draft

    hand_in(world["submission"])
    set_mentor(world["team"], world["reviewer"].user.email)
    assert client.get(url).status_code == 403


def test_page_embeds_pdf_in_object_and_video_in_player(client, world):
    _store(world, "q_pdf", "poster.pdf", PDF)
    _store(world, "q_movie", "demo.mp4", VIDEO)
    _store(world, "q_zip", "code.zip", b"PK")
    hand_in(world["submission"])
    client.force_login(world["reviewer"].user)

    html = client.get(reverse("documents:review_team", kwargs=_kwargs(world))).content.decode()

    pdf = f"{_file_url(world, 'q_pdf')}?inline=1"
    movie = f"{_file_url(world, 'q_movie')}?inline=1"
    assert re.search(rf'<object[^>]*data="{re.escape(pdf)}"[^>]*type="application/pdf"', html)
    assert re.search(
        rf'<video[^>]*controls[^>]*preload="metadata"[^>]*src="{re.escape(movie)}"', html
    )
    assert "Your browser cannot show this file here." in html
    assert "?inline=1" not in html.split("code.zip")[0].rsplit("<a ", 1)[-1]


def test_a_file_question_with_a_pdf_is_embedded_too(client, world):
    _store(world, "q_file", "poster.pdf", PDF)
    hand_in(world["submission"])
    client.force_login(world["reviewer"].user)

    html = client.get(reverse("documents:review_team", kwargs=_kwargs(world))).content.decode()

    assert (
        f'<object class="review-file-viewer" data="{_file_url(world, "q_file")}?inline=1"' in html
    )


def test_reviewer_sees_only_the_newest_version(client, world):
    _store(world, "q_pdf", "old.pdf", PDF + b"-old")
    hand_in(world["submission"])
    first = world["submission"].versions.get()
    world["submission"].files.all().delete()
    _store(world, "q_pdf", "new.pdf", PDF + b"-new")
    world["submission"].record_version(at=timezone.now())
    client.force_login(world["reviewer"].user)
    url = _file_url(world, "q_pdf")

    served = client.get(f"{url}?inline=1&version={first.pk}")
    html = client.get(
        reverse("documents:review_team", kwargs=_kwargs(world)) + f"?version={first.pk}"
    ).content.decode()

    assert _body(served) == PDF + b"-new"
    assert "old.pdf" not in html and "new.pdf" in html
    assert "?version=" not in html and "&version=" not in html and "Versions (" not in html


def test_a_review_file_is_only_served_under_its_own_document_url(client, world, host):
    other = DocumentFactory(league=world["league"], name="Poster", requirement="required")
    _store(world, "q_pdf", "poster.pdf", PDF)
    hand_in(world["submission"])
    client.force_login(host)
    url = _file_url(world, "q_pdf")
    served = client.get(url)
    assert served.status_code == 200
    # Close only the streamed file handle: ``served.close()`` fires request_finished, which closes
    # the test's database connection (PostgreSQL then fails the next request).
    for closer in served._resource_closers:
        closer()
    wrong = url.replace(f"/{world['config'].pk}/", f"/{other.pk}/")
    assert wrong != url and client.get(wrong).status_code == 404
