"""Soccer documents hub, per-document config, link and file hand-ins."""

import json

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from core.tests.factories import TeamFactory
from documents.forms import DocumentFileUploadForm
from documents.library import import_bundled
from documents.models import Document, DocumentType, validate_blocks_shape
from documents.rubric import validate_review_blocks_payload
from documents.tests.factories import (
    SubmissionFactory,
    ensure_site_library,
    item_pk,
    key_of,
    seed_standard,
)

pytestmark = pytest.mark.django_db


def _config_url(league, kind):
    return reverse(
        "documents:settings",
        kwargs={
            "slug": league.tournament.slug,
            "abbrev": league.abbrev,
            "pk": kind if isinstance(kind, int) else item_pk(league, kind),
        },
    )


def _site_types():
    ensure_site_library()
    return {t.name: t for t in DocumentType.objects.filter(tournament__isnull=True)}


def test_site_types_are_valid():
    import_bundled()
    for site in _site_types().values():
        assert validate_review_blocks_payload(site.rubric) == []
        assert validate_blocks_shape(site.blocks) == []


@pytest.mark.parametrize(
    ("name", "size", "question", "ok"),
    [
        ("a.pdf", 10, {"formats": ["pdf", "jpg"]}, True),
        ("a.jpeg", 10, {"formats": ["pdf", "jpg"]}, True),  # jpg and jpeg are one format
        ("a.jpg", 10, {"formats": ["jpeg"]}, True),
        ("a.gif", 10, {"formats": ["pdf", "jpg"]}, False),
        ("a.pdf", 2 * 1024 * 1024, {"formats": ["pdf"], "max_file_mb": 1}, False),
        ("a.pdf", 2 * 1024 * 1024, {"formats": ["pdf"], "max_file_mb": 3}, True),
        ("a.pdf", 21 * 1024 * 1024, {"formats": ["pdf"]}, False),  # default 20 MB
        ("a.pdf", 19 * 1024 * 1024, {"formats": ["pdf"]}, True),
    ],
)
def test_the_file_upload_follows_the_question_settings(name, size, question, ok):
    """Only extension and size count (the content type is ignored); 20 MB is big enough to be slow-ish."""
    upload = SimpleUploadedFile(name, b"x" * size, content_type="text/plain")
    form = DocumentFileUploadForm(files={"file": upload}, question={"type": "file", **question})
    assert form.is_valid() is ok


@pytest.mark.parametrize(
    ("question", "message"),
    [
        ({"type": "file"}, "formats"),
        ({"type": "file", "formats": []}, "formats"),
        ({"type": "file", "formats": [".pdf"]}, "formats"),
        ({"type": "file", "formats": ["PDF"]}, "formats"),
        ({"type": "file", "formats": "pdf"}, "formats"),
        ({"type": "file", "formats": ["pdf"], "max_file_mb": 0}, "max_file_mb"),
        ({"type": "file", "formats": ["pdf"], "max_file_mb": True}, "max_file_mb"),
        ({"type": "file", "formats": ["pdf"], "max_file_mb": "3"}, "max_file_mb"),
        ({"type": "file", "formats": ["pdf"], "max_files": 0}, "max_files"),
        ({"type": "file", "formats": ["pdf"], "max_files": True}, "max_files"),
        ({"type": "file", "formats": ["pdf"], "max_files": "2"}, "max_files"),
        ({"type": "choice", "options": [], "teams_as_options": "yes"}, "teams_as_options"),
        ({"type": "input", "hint": 5}, "hint"),
        ({"type": "url", "hint": ["x"]}, "hint"),
        ({"type": "choice", "options": [{"key": ["x"], "label": "X"}]}, "option 1"),
        ({"type": "scale", "scale": {"least": 0, "most": 101}}, "at most 100 points"),
        ({"type": "input", "question_id": "a&b/c"}, "question_id"),
        *(({"type": t}, "type") for t in ("picture", "movie", "pdf", "zip", "select", ["input"])),
    ],
)
def test_a_malformed_question_is_rejected(question, message):
    blocks = [
        {
            "block_id": "b",
            "title": "B",
            "questions": [{"question_id": "q", "title": "Q", **question}],
        }
    ]
    errors = validate_blocks_shape(blocks)
    assert message in " ".join(errors)


@pytest.mark.sweep
@pytest.mark.parametrize(
    "question",
    [
        {"type": "file", "formats": ["pdf", "png"], "max_file_mb": 5, "max_files": 3},
        {"type": "file", "formats": ["pdf"]},
        {"type": "choice", "options": [], "teams_as_options": True},
        {"type": "input", "hint": "Your idea"},
        {"type": "url", "hint": "https://youtu.be/..."},
    ],
)
def test_a_wellformed_new_question_is_accepted(question):
    blocks = [
        {
            "block_id": "b",
            "title": "B",
            "questions": [{"question_id": "q", "title": "Q", **question}],
        }
    ]
    assert validate_blocks_shape(blocks) == []


@pytest.mark.sweep
def test_the_host_seeds_lists_edits_and_switches_off_a_leagues_documents(
    client, host, tournament, league, hub_url
):
    """One host session on one league: slow because every step is a request on the same seeded
    documents."""
    assert client.get(hub_url).status_code == 200
    assert not Document.objects.filter(league=league).exists()
    assert seed_standard(league) == 3
    assert seed_standard(league) == 0  # idempotent
    configs = {key_of(c): c for c in Document.objects.filter(league=league)}
    assert configs["tdp"].requirement == "required"
    assert configs["poster"].requirement == "optional"
    assert configs["video"].requirement == "optional"
    for config in configs.values():
        assert config.late_policy == "accept_late"
    tdp = configs["tdp"]
    questions = [q for b in tdp.review_blocks.all() for q in b.questions.all()]
    assert len(questions) == 6
    assert all(q.levels for q in questions)
    assert tdp.scoring == {"levels": [0, 1, 3, 5]}

    poster = configs["poster"]
    SubmissionFactory(
        team=TeamFactory(league=league), document=poster, answers={}, submitted_at=timezone.now()
    )
    cells = [
        cell
        for row in client.get(hub_url).context["rows"]
        for cell in row["cells"]
        if key_of(cell["config"]) == "poster"
    ]
    assert cells[0]["handed_in"] == 1, "a file hand-in counts without answers"

    video = configs["video"]
    url = _config_url(league, "video")
    assert client.get(url).status_code == 200
    data = {
        "name": video.name,
        "requirement": "off",
        "late_policy": "closed",
        "late_penalty_percent": "0",
        "blocks_json": json.dumps(video.blocks),
        "blocks_editor": "json",
        "ranking_points": "1",
        "scoring_max_points": "1",
        "scoring_bonus_points": "0",
    }
    response = client.post(url, data)
    assert response.status_code == 302, response.content.decode()[:2000]
    video.refresh_from_db()
    assert video.requirement == "off"
    assert video.late_policy == "closed"

    assert client.get(_config_url(league, 999999)).status_code == 404

    # The settings page edits the existing row; a new name must be unique.
    url = _config_url(league, "tdp")
    data = {
        "name": "Paper",
        "requirement": "required",
        "late_policy": "accept_late",
        "late_penalty_percent": "0",
        "blocks_json": json.dumps(tdp.blocks),
        "blocks_editor": "json",
        "counts_toward_ranking": "on",
        "ranking_points": "7",
        "scoring_max_points": "7",
        "scoring_bonus_points": "2",
    }
    assert client.post(url, data).status_code == 302
    tdp.refresh_from_db()
    assert tdp.name == "Paper" and Document.objects.filter(league=league).count() == 3
    assert client.post(url, {**data, "name": "poster (pdf upload)"}).status_code == 400
