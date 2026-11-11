"""The first replacement preserves pre-version Rescue rows, including null submitted_at."""

import datetime as dt

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory
from rescue.documents import DocumentFile, TeamDocument, get_or_create_document_config
from rescue.portal import get_or_create_team_profile

pytestmark = pytest.mark.django_db


def pdf(name, text):
    return SimpleUploadedFile(name, b"%PDF-1.4 " + text, content_type="application/pdf")


@pytest.mark.parametrize("prior", ["answers", "file", "both", "timestamped", "empty"])
def test_first_replacement_keeps_legacy_answers_and_storage(
    client, settings, tmp_path, django_capture_on_commit_callbacks, prior
):
    settings.MEDIA_ROOT = str(tmp_path)
    tournament = TournamentFactory(timezone="UTC")
    team = TeamFactory(league=LeagueFactory(tournament=tournament, league_type="rescue"))
    profile = get_or_create_team_profile(team)
    config = get_or_create_document_config(team.league)
    config.enabled = True
    config.blocks = [
        {
            "block_id": "legacy",
            "title": "Rescue form",
            "questions": [
                {"question_id": "notes", "type": "input", "title": "Notes", "required": False},
                {"question_id": "paper", "type": "pdf", "title": "Paper", "required": False},
            ],
        }
    ]
    config.save()
    old_answers = (
        {"notes": "<p>Original Rescue answer</p>"}
        if prior in ("answers", "both", "timestamped")
        else {}
    )
    old_at = timezone.now() - dt.timedelta(days=1) if prior == "timestamped" else None
    document = TeamDocument.objects.create(
        profile=profile, config=config, answers=old_answers, submitted_at=old_at
    )
    old_file = None
    if prior in ("file", "both", "timestamped"):
        old_file = DocumentFile.objects.create(
            document=document,
            question_id="paper",
            file=pdf("original.pdf", b"original bytes"),
            original_name="original.pdf",
        )
    assert not document.versions.exists()
    url = reverse(
        "rescue:team_document",
        kwargs={"slug": tournament.slug, "team_pk": team.pk, "token": profile.access_token},
    )
    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(
            url,
            {
                "notes": "<p>Replacement answer</p>",
                "paper": pdf("replacement.pdf", b"replacement bytes"),
            },
        )
    assert response.status_code == 302
    document.refresh_from_db()
    versions = list(document.versions.order_by("saved_at", "pk"))
    old_names = [old_file.file.name] if old_file else []
    legacy = [
        version
        for version in versions
        if version.answers == old_answers
        and [entry["name"] for entry in version.files] == old_names
    ]
    observed = {
        "version_count": len(versions),
        "legacy_kept": bool(legacy),
        "old_storage_kept": old_file.file.storage.exists(old_file.file.name) if old_file else True,
    }
    assert observed == {
        "version_count": 1 if prior == "empty" else 2,
        "legacy_kept": prior != "empty",
        "old_storage_kept": True,
    }
    assert document.answers == {"notes": "<p>Replacement answer</p>"}
    assert document.files.get().original_name == "replacement.pdf"
    if old_file:
        with old_file.file.storage.open(old_file.file.name, "rb") as handle:
            assert handle.read().endswith(b"original bytes")
    if legacy:
        assert legacy[0].saved_at <= versions[-1].saved_at
        if old_at is not None:
            assert legacy[0].saved_at == old_at
