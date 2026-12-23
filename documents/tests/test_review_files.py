"""Reviewing a team's files: PDF and video show inline in the document pane, everything else is a
download; inline serving only ever uses an allowlisted Content-Type."""

import re

import pytest
from django.urls import reverse
from django.utils import timezone

from core.tests.factories import TeamFactory, TournamentFactory, make_rescue_league
from documents.file_serving import _parse_range, file_kind
from documents.tests.factories import (
    DocumentFactory,
    ReviewAssignmentFactory,
    ReviewBlockFactory,
    ReviewerFactory,
    ReviewQuestionFactory,
    SubmissionFactory,
    SubmissionFileFactory,
    hand_in,
    login_host,
    set_mentor,
)
from tests.world import module_world

pytestmark = pytest.mark.django_db

PDF = b"%PDF-1.4 fake"
VIDEO = b"0123456789abcdef"
PNG = b"\x89PNG\r\n\x1a\nfake"
BLOCKS = [
    {
        "block_id": "b1",
        "title": "Files",
        "questions": [
            {"question_id": qid, "type": "file", "formats": ["pdf"], "title": qid}
            for qid in (
                "q_pdf",
                "q_movie",
                "q_picture",
                "q_zip",
                "q_file",
                "q_two",
                "q_html",
                "q_svg",
                "q_gz",
            )
        ],
    }
]


def build_world():
    tournament = TournamentFactory()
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


world = module_world(build_world)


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


def test_files_are_served_inline_only_when_safe_and_every_file_gets_a_link(client, world):
    """Slow: one team with a file of every kind, handed in once, then each serving rule."""
    reviewer_user = world["reviewer"].user
    client.force_login(reviewer_user)
    _store(world, "q_pdf", "poster.pdf", PDF)
    url = _file_url(world, "q_pdf") + "?inline=1"
    assert client.get(url).status_code == 404, "never submitted: only a draft"
    _store(world, "q_pdf", "second.pdf", PDF)
    _store(world, "q_movie", "demo.mp4", VIDEO)
    _store(world, "q_picture", "photo.png", PNG)
    _store(world, "q_zip", "code.zip", b"PK")
    _store(world, "q_file", "notes.html", b"<script>alert(1)</script>")
    _store(world, "q_html", "evil.html", b"<script>alert(1)</script>")
    _store(world, "q_svg", "clip.svg", b"<script>alert(1)</script>")
    _store(world, "q_gz", "poster.pdf.gz", b"<script>alert(1)</script>")
    _store(world, "q_two", "a.pdf", PDF + b"a")
    _store(world, "q_two", "b.pdf", PDF + b"b")
    hand_in(world["submission"])

    inline = client.get(url)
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

    movie_url = _file_url(world, "q_movie") + "?inline=1"
    whole = client.get(movie_url)
    part = client.get(movie_url, HTTP_RANGE="bytes=0-3")
    tail = client.get(movie_url, HTTP_RANGE="bytes=-4")
    open_ended = client.get(movie_url, HTTP_RANGE="bytes=12-")
    beyond = client.get(movie_url, HTTP_RANGE="bytes=99-")
    inverted = client.get(movie_url, HTTP_RANGE="bytes=5-2")
    multi = client.get(movie_url, HTTP_RANGE="bytes=0-1,4-5")
    head = client.head(movie_url, HTTP_RANGE="bytes=0-3")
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
    for closer in head._resource_closers:  # not ``close()``: it closes the test's connection
        closer()
    assert beyond.status_code == 416 and beyond["Content-Range"] == f"bytes */{len(VIDEO)}"

    picture = client.get(_file_url(world, "q_picture") + "?inline=1")
    assert _body(picture) == PNG and picture["Content-Type"] == "image/png"
    assert picture["Content-Disposition"].startswith("inline")
    assert picture["X-Content-Type-Options"] == "nosniff"

    for question_id in ("q_zip", "q_file", "q_html", "q_svg", "q_gz"):
        response = client.get(_file_url(world, question_id) + "?inline=1")
        assert response.status_code == 200 and _body(response), question_id
        assert response["Content-Disposition"].startswith("attachment"), question_id
        assert response["X-Content-Type-Options"] == "nosniff"

    two = _file_url(world, "q_two")
    assert _body(client.get(two)) == PDF + b"a"
    assert _body(client.get(two + "?i=1")) == PDF + b"b"
    for bad in ("2", "-1", "x"):
        assert client.get(f"{two}?i={bad}").status_code == 404

    html = client.get(reverse("documents:review_team", kwargs=_kwargs(world))).content.decode()
    base = _file_url(world, "q_pdf")
    assert f'href="{base}?i=0"' in html and f'href="{base}?i=1"' in html
    assert f"{base}?i=1&inline=1" in html
    pdf = f"{base}?i=0&inline=1"
    movie = f"{_file_url(world, 'q_movie')}?i=0&inline=1"
    assert re.search(rf'<object[^>]*data="{re.escape(pdf)}"[^>]*type="application/pdf"', html)
    assert re.search(
        rf'<video[^>]*controls[^>]*preload="metadata"[^>]*src="{re.escape(movie)}"', html
    )
    assert "Your browser cannot show this file here." in html
    assert "inline=1" not in html.split("code.zip")[0].rsplit("<a ", 1)[-1]

    set_mentor(world["team"], reviewer_user.email)
    assert client.get(url).status_code == 403, "a conflicted reviewer"


@pytest.mark.sweep
def test_reviewer_sees_only_the_newest_version_and_a_file_only_under_its_own_document(
    client, world
):
    other = DocumentFactory(league=world["league"], name="Poster", requirement="required")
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

    login_host(client, world["tournament"])
    served = client.get(url)
    assert served.status_code == 200
    # Close only the streamed file handle: ``served.close()`` fires request_finished, which closes
    # the test's database connection (PostgreSQL then fails the next request).
    for closer in served._resource_closers:
        closer()
    wrong = url.replace(f"/{world['config'].pk}/", f"/{other.pk}/")
    assert wrong != url and client.get(wrong).status_code == 404


@pytest.mark.parametrize(
    ("header", "span"),
    [
        ("bytes=2-5", (2, 5)),
        ("bytes=-4", (12, 15)),
        ("bytes=99-", False),
        # A number too long to be a size is a malformed header: the whole file is sent, no 500.
        ("bytes=" + "9" * 400 + "-", None),
        ("bytes=0-" + "9" * 400, None),
    ],
)
def test_a_range_header_never_raises(header, span):
    assert _parse_range(header, len(VIDEO)) == span


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        ("a.PNG", "image"),
        ("a.jpeg", "image"),
        ("a.mp4", "video"),
        ("a.pdf", "pdf"),
        ("a.svg", ""),
        ("a.zip", ""),
        ("a.pdf.gz", ""),
    ],
)
def test_file_kind_names_what_a_page_can_show(name, kind):
    assert file_kind(name) == kind
