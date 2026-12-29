"""Soccer documents hub, per-document config, link and file hand-ins."""

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from documents.forms import DocumentFileUploadForm
from documents.library import import_bundled
from documents.models import DocumentType, validate_blocks_shape
from documents.rubric import validate_review_blocks_payload
from documents.tests.factories import (
    ensure_site_library,
)

pytestmark = pytest.mark.django_db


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
        *(({"type": t}, "type") for t in ("picture", "movie", "pdf", "zip", "select")),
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
