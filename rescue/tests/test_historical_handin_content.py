"""A retained version remains readable after the current hand-in questions change."""

import json

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory
from rescue.documents import DocumentConfig, DocumentFile, TeamDocument
from rescue.materials import seed_item
from rescue.portal import get_or_create_team_profile
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db


def setup_item(client, settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)
    tournament = TournamentFactory(timezone="UTC")
    team = TeamFactory(league=LeagueFactory(tournament=tournament, league_type="soccer"))
    config, _ = seed_item(team.league, "poster")
    profile = get_or_create_team_profile(team)
    submit = reverse(
        "materials:team_material",
        kwargs={
            "slug": tournament.slug,
            "team_pk": team.pk,
            "token": profile.access_token,
            "item": config.pk,
        },
    )
    review = reverse(
        "materials:review_team",
        kwargs={
            "slug": tournament.slug,
            "abbrev": team.league.abbrev,
            "team_pk": team.pk,
            "item": config.pk,
        },
    )
    return tournament, team, config, submit, review


def test_file_version_still_opens_and_downloads_after_real_file_to_link_mode_change(
    client, settings, tmp_path
):
    tournament, team, config, submit, review = setup_item(client, settings, tmp_path)
    upload = SimpleUploadedFile(
        "original-poster.pdf", b"%PDF-1.4 original poster bytes", content_type="application/pdf"
    )
    assert client.post(submit, {"file": upload}).status_code == 302
    document = TeamDocument.objects.get(config=config)
    version = document.versions.get()
    file = DocumentFile.objects.get(document=document)
    host = make_caller("host", tournament)
    client.force_login(host)
    edit = reverse(
        "materials:config",
        kwargs={"slug": tournament.slug, "abbrev": team.league.abbrev, "pk": config.pk},
    )
    changed = client.post(
        edit,
        {
            "requirement": "required",
            "hand_in": "link",
            "formats": "",
            "late_policy": "accept_late",
            "late_penalty_percent": "10",
            "blocks_json": json.dumps(config.blocks),
            "blocks_editor": "json",
            "counts_toward_ranking": "on",
            "ranking_points": "5",
            "scoring_max_points": "5",
            "scoring_bonus_points": "0",
        },
    )
    assert changed.status_code == 302
    config.refresh_from_db()
    assert config.hand_in == "link" and config.blocks[0]["questions"][0]["question_id"] == "link"
    client.logout()
    assert client.post(submit, {"link": "https://example.test/new-poster"}).status_code == 302
    assert document.versions.count() == 2
    client.force_login(host)
    response = client.get(review, {"version": version.pk})
    assert response.status_code == 200
    download = reverse(
        "materials:review_file",
        kwargs={
            "slug": tournament.slug,
            "abbrev": team.league.abbrev,
            "team_pk": team.pk,
            "item": config.pk,
            "file_pk": file.pk,
        },
    )
    assert b"original-poster.pdf" in response.content
    assert f"{download}?version={version.pk}".encode() in response.content
    kept = client.get(download, {"version": version.pk})
    assert kept.status_code == 200 and b"".join(kept.streaming_content).endswith(
        b"original poster bytes"
    )


def test_removed_question_answers_are_shown_by_saved_ids_without_invented_old_labels(
    client, settings, tmp_path
):
    tournament, _team, config, submit, review = setup_item(client, settings, tmp_path)
    config.hand_in = DocumentConfig.HandIn.FORM
    config.blocks = [
        {
            "block_id": "old",
            "title": "Old form",
            "questions": [
                {
                    "question_id": "retired_note",
                    "type": "input",
                    "title": "Old question label",
                    "required": False,
                },
                {
                    "question_id": "retired_choice",
                    "type": "select",
                    "title": "Old choice label",
                    "options": [{"key": "agreed", "label": "Old option label"}],
                    "required": False,
                },
            ],
        }
    ]
    config.save()
    assert (
        client.post(
            submit, {"retired_note": "<p>Original submitted words</p>", "retired_choice": "agreed"}
        ).status_code
        == 302
    )
    document = TeamDocument.objects.get(config=config)
    version = document.versions.get()
    config.blocks = [
        {
            "block_id": "new",
            "title": "Current form",
            "questions": [
                {
                    "question_id": "current_note",
                    "type": "input",
                    "title": "Current question",
                    "required": False,
                }
            ],
        }
    ]
    config.save(update_fields=["blocks"])
    assert client.post(submit, {"current_note": "<p>New submitted words</p>"}).status_code == 302
    client.force_login(make_caller("host", tournament))
    response = client.get(review, {"version": version.pk})
    assert response.status_code == 200
    for text in ("Original submitted words", "retired_note", "retired_choice", "agreed"):
        assert text.encode() in response.content
    assert b"Old option label" not in response.content
    assert b"&lt;p&gt;Original submitted words&lt;/p&gt;" in response.content


@pytest.mark.parametrize("keep_option", [False, True])
def test_historical_select_value_remains_visible_after_an_option_is_removed(
    client, settings, tmp_path, keep_option
):
    tournament, _team, config, submit, review = setup_item(client, settings, tmp_path)
    config.hand_in = DocumentConfig.HandIn.FORM
    question = {
        "question_id": "retained_pick",
        "type": "select",
        "title": "Current choice",
        "required": False,
        "options": [
            {"key": "retired-key", "label": "Original option label"},
            {"key": "kept-key", "label": "Kept option"},
        ],
    }
    config.blocks = [{"block_id": "choices", "title": "Choices", "questions": [question]}]
    config.save()
    assert client.post(submit, {"retained_pick": "retired-key"}).status_code == 302
    document = TeamDocument.objects.get(config=config)
    version = document.versions.get()
    if not keep_option:
        config.blocks[0]["questions"][0]["options"] = [question["options"][1]]
        config.save(update_fields=["blocks"])
    assert client.post(submit, {"retained_pick": "kept-key"}).status_code == 302
    client.force_login(make_caller("host", tournament))
    response = client.get(review, {"version": version.pk})
    assert response.status_code == 200
    if keep_option:
        assert b"Original option label" in response.content
    else:
        assert b"retired-key" in response.content
        assert b"Original option label" not in response.content
