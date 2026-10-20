"""Regression tests for the Document Submission slice (rescue/documents.py).

Scope: the team-facing submission form + host config builder only. The
reviewer scoring half is a separate, deferred sub-slice -- see
rescue/documents.py's module docstring.
"""

import copy
import html
import io
import json
import pathlib
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

import pytest
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from core.models import League, TournamentMembership
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory, UserFactory
from rescue.documents import (
    RescueDocumentAnswerImage,
    validate_blocks_shape,
)
from rescue.forms import RescueDocumentAnswerImageUploadForm, RescueDocumentFileUploadForm
from rescue.models import (
    RescueDocumentConfig,
    RescueDocumentFile,
    RescueDocumentReviewer,
    RescueTeamDocument,
)
from rescue.portal import get_or_create_team_profile
from rescue.tests.factories import (
    RescueDocumentConfigFactory,
    RescueDocumentReviewerFactory,
    RescueDocumentReviewFactory,
    RescueTeamDocumentFactory,
)
from rescue.tests.test_views import _member, _rescue_league
from soccer.tests.factories import RefereeFactory

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


REQUIRED_TEXT_QUESTION = {
    "question_id": "q_text",
    "type": "input",
    "title": "Describe your robot",
    "required": True,
    "max_length": 10,
}
SCALE_QUESTION = {
    "question_id": "q_scale",
    "type": "scale",
    "title": "Confidence",
    "required": True,
    "scale": {"least": 1, "most": 5},
}
SELECT_QUESTION = {
    "question_id": "q_select",
    "type": "select",
    "title": "Team category",
    "required": True,
    "options": [{"key": "junior", "label": "Junior"}, {"key": "senior", "label": "Senior"}],
}
PDF_QUESTION = {
    "question_id": "q_pdf",
    "type": "pdf",
    "title": "Team description PDF",
    "required": True,
}


def _full_blocks():
    return [
        {
            "block_id": "b1",
            "title": "General",
            "questions": [
                {"question_id": "q_explain", "type": "explanationOnly", "title": "Read this first"},
                copy.deepcopy(REQUIRED_TEXT_QUESTION),
                copy.deepcopy(SELECT_QUESTION),
                copy.deepcopy(SCALE_QUESTION),
                copy.deepcopy(PDF_QUESTION),
            ],
        }
    ]


def _pdf_upload(name="doc.pdf"):
    return SimpleUploadedFile(name, b"%PDF-1.4 fake pdf bytes", content_type="application/pdf")


def _admin_hub_url(tournament):
    return reverse("rescue:document_admin", kwargs={"slug": tournament.slug})


def _config_url(tournament, league):
    return reverse(
        "rescue:document_config", kwargs={"slug": tournament.slug, "abbrev": league.abbrev}
    )


def _teams_url(tournament, *, league=None, q=None):
    url = reverse("rescue:document_config_teams", kwargs={"slug": tournament.slug})
    params = {}
    if league is not None:
        params["league"] = league.abbrev
    if q is not None:
        params["q"] = q
    return f"{url}?{urlencode(params)}" if params else url


def _reviewers_url(tournament, league):
    return reverse(
        "rescue:document_reviewers", kwargs={"slug": tournament.slug, "abbrev": league.abbrev}
    )


def _team_document_url(tournament, team, token):
    return reverse(
        "rescue:team_document",
        kwargs={"slug": tournament.slug, "team_pk": team.pk, "token": token},
    )


def _portal_home_url(tournament, team, token):
    return reverse(
        "rescue:team_portal_home",
        kwargs={"slug": tournament.slug, "team_pk": team.pk, "token": token},
    )


def _league_url(tournament, league):
    return reverse("rescue:league", kwargs={"slug": tournament.slug, "abbrev": league.abbrev})


def _setup(question, document_kwargs=None):
    """One league with a single-question enabled config, one team with a
    portal profile, and (optionally) a pre-created RescueTeamDocument."""
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    blocks = [{"block_id": "b1", "title": "Block", "questions": [copy.deepcopy(question)]}]
    RescueDocumentConfigFactory(league=league, enabled=True, blocks=blocks)
    team = TeamFactory(league=league)
    profile = get_or_create_team_profile(team)
    if document_kwargs is not None:
        RescueTeamDocumentFactory(profile=profile, **document_kwargs)
    return tournament, team, profile


def _upload_image_url(tournament, team, token):
    return reverse(
        "rescue:team_document_upload_image",
        kwargs={"slug": tournament.slug, "team_pk": team.pk, "token": token},
    )


def _png_upload(name="image.png"):
    buf = io.BytesIO()
    Image.new("RGB", (10, 10), "red").save(buf, format="PNG")
    buf.seek(0)
    return SimpleUploadedFile(name, buf.read(), content_type="image/png")


def _tiff_upload(name="payload.tiff"):
    """A genuine image Django's own ``ImageField`` extension validator
    accepts (TIFF is in ``get_available_image_extensions()``) but
    ``RescueDocumentAnswerImageUploadForm``'s narrower allowlist rejects
    -- exercises ``clean_file``'s own extension check rather than
    Django's built-in one."""
    buf = io.BytesIO()
    Image.new("RGB", (10, 10), "red").save(buf, format="TIFF")
    buf.seek(0)
    return SimpleUploadedFile(name, buf.read(), content_type="image/tiff")


def _setup_mixed_types(document_kwargs=None):
    """One league with an enabled config mixing an ``input`` question
    (``q_text``) alongside non-``input`` questions (``q_select``,
    ``q_scale``) -- for exercising the upload view's question_id/type
    gate, which only ``_setup``'s single-question config can't cover."""
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    blocks = [
        {
            "block_id": "b1",
            "title": "Block",
            "questions": [
                copy.deepcopy(REQUIRED_TEXT_QUESTION),
                copy.deepcopy(SELECT_QUESTION),
                copy.deepcopy(SCALE_QUESTION),
            ],
        }
    ]
    RescueDocumentConfigFactory(league=league, enabled=True, blocks=blocks)
    team = TeamFactory(league=league)
    profile = get_or_create_team_profile(team)
    if document_kwargs is not None:
        RescueTeamDocumentFactory(profile=profile, **document_kwargs)
    return tournament, team, profile


# ---------------------------------------------------------------------------
# validate_blocks_shape / model-layer invariant
# ---------------------------------------------------------------------------


def test_validate_blocks_shape_accepts_valid_blocks():
    assert validate_blocks_shape(_full_blocks()) == []


def test_validate_blocks_shape_rejects_missing_question_id():
    blocks = _full_blocks()
    del blocks[0]["questions"][1]["question_id"]
    errors = validate_blocks_shape(blocks)
    assert any("question_id" in e for e in errors)


def test_validate_blocks_shape_rejects_invalid_type():
    blocks = _full_blocks()
    blocks[0]["questions"][1]["type"] = "run"
    errors = validate_blocks_shape(blocks)
    assert any("invalid 'type'" in e for e in errors)


def test_validate_blocks_shape_rejects_duplicate_question_ids():
    blocks = _full_blocks()
    blocks[0]["questions"][1]["question_id"] = blocks[0]["questions"][2]["question_id"]
    errors = validate_blocks_shape(blocks)
    assert any("duplicate question_id" in e for e in errors)


def test_validate_blocks_shape_rejects_scale_without_valid_range():
    blocks = [
        {
            "block_id": "b1",
            "title": "T",
            "questions": [{**SCALE_QUESTION, "scale": {"least": 5, "most": 1}}],
        }
    ]
    errors = validate_blocks_shape(blocks)
    assert any("scale" in e for e in errors)


def test_validate_blocks_shape_rejects_select_without_options():
    blocks = [{"block_id": "b1", "title": "T", "questions": [{**SELECT_QUESTION, "options": []}]}]
    errors = validate_blocks_shape(blocks)
    assert any("options" in e for e in errors)


def test_validate_blocks_shape_rejects_non_list():
    assert validate_blocks_shape({"not": "a list"}) == ["blocks must be a JSON array."]


def test_validate_blocks_shape_question_id_length_boundary():
    blocks = _full_blocks()
    blocks[0]["questions"][1]["question_id"] = "q" * 64
    assert validate_blocks_shape(blocks) == []

    blocks[0]["questions"][1]["question_id"] = "q" * 65
    errors = validate_blocks_shape(blocks)
    assert any("question_id" in e for e in errors)


def test_post_upload_for_64_char_question_id_fits_file_field(client, settings, tmp_path):
    """A max-length question id must not push the storage name past
    FileField's 100-char max_length (SuspiciousFileOperation / DataError)."""
    settings.MEDIA_ROOT = tmp_path
    qid = "q" * 64
    tournament, team, profile = _setup({**PDF_QUESTION, "question_id": qid})

    resp = client.post(
        _team_document_url(tournament, team, profile.access_token),
        {qid: _pdf_upload("a-rather-long-original-file-name-for-the-team-description.pdf")},
    )

    assert resp.status_code == 302
    stored = RescueDocumentFile.objects.get(question_id=qid)
    assert len(stored.file.name) <= RescueDocumentFile._meta.get_field("file").max_length
    assert stored.file.name.endswith(".pdf")
    assert stored.original_name.startswith("a-rather-long")


def test_upload_image_for_64_char_question_id_fits_image_field(client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    qid = "q" * 64
    tournament, team, profile = _setup({**REQUIRED_TEXT_QUESTION, "question_id": qid})

    resp = client.post(
        _upload_image_url(tournament, team, profile.access_token),
        {"question_id": qid, "file": _png_upload("a-long-pasted-screenshot-name.png")},
    )

    assert resp.status_code == 200
    image = RescueDocumentAnswerImage.objects.get(question_id=qid)
    assert len(image.file.name) <= RescueDocumentAnswerImage._meta.get_field("file").max_length


def test_config_save_rejects_invalid_blocks_at_model_layer():
    tournament = TournamentFactory()
    league = _rescue_league(tournament)
    config = RescueDocumentConfig(tournament=tournament, league=league, blocks=[{"title": "no id"}])
    with pytest.raises(ValidationError):
        config.save()
    assert not RescueDocumentConfig.objects.filter(league=league).exists()


# ---------------------------------------------------------------------------
# Host: config builder
# ---------------------------------------------------------------------------


def test_host_get_creates_config_lazily_with_defaults(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))
    assert not RescueDocumentConfig.objects.filter(league=league).exists()

    resp = client.get(_config_url(tournament, league))
    assert resp.status_code == 200
    config = RescueDocumentConfig.objects.get(league=league)
    assert config.enabled is False
    assert config.blocks == []


def test_config_get_renders_visual_builder_seeded_with_existing_blocks(client):
    """The v1 raw-JSON-only editor was replaced with a visual block/
    question builder (add/remove/reorder, per-type fields) that still
    posts the same `blocks_json` field underneath -- assert the builder
    scaffolding is present and the existing config's blocks are seeded
    into it via json_script, not just the fallback textarea."""
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    RescueDocumentConfigFactory(league=league, blocks=_full_blocks())
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.get(_config_url(tournament, league))
    html = resp.content.decode()
    assert "data-block-builder" in html
    assert "data-add-block" in html
    assert '"block_id": "b1"' in html or '"block_id":"b1"' in html
    assert "rescue_document_builder.js" in html


def test_host_can_save_valid_blocks_json(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        _config_url(tournament, league),
        {"enabled": "on", "max_length": "500", "blocks_json": json.dumps(_full_blocks())},
        follow=True,
    )
    assert resp.status_code == 200
    config = RescueDocumentConfig.objects.get(league=league)
    assert config.enabled is True
    assert config.max_length == 500
    assert config.blocks[0]["block_id"] == "b1"


def test_host_gets_clear_error_for_malformed_json(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        _config_url(tournament, league), {"enabled": "on", "blocks_json": "{not valid"}
    )
    assert resp.status_code == 400
    assert b"Invalid JSON" in resp.content
    assert b'<a href="#id_blocks_json" class="alert-link">' in resp.content
    assert b'id="id_blocks_json"' in resp.content
    config = RescueDocumentConfig.objects.get(league=league)
    assert config.enabled is False
    assert config.blocks == []


def test_host_gets_clear_error_for_missing_question_id(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))
    blocks = _full_blocks()
    del blocks[0]["questions"][1]["question_id"]

    resp = client.post(
        _config_url(tournament, league), {"enabled": "on", "blocks_json": json.dumps(blocks)}
    )
    assert resp.status_code == 400
    assert b"question_id" in resp.content
    config = RescueDocumentConfig.objects.get(league=league)
    assert config.blocks == []


def test_host_gets_clear_error_for_invalid_question_type(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))
    blocks = _full_blocks()
    blocks[0]["questions"][1]["type"] = "run"

    resp = client.post(
        _config_url(tournament, league), {"enabled": "on", "blocks_json": json.dumps(blocks)}
    )
    assert resp.status_code == 400
    assert b"invalid &#x27;type&#x27;" in resp.content or b"invalid 'type'" in resp.content


def test_invalid_post_reseeds_builder_with_submitted_blocks(client):
    """A failed save must not throw away the host's unsaved edits: the
    builder seeds from `blocks-data`, so on an invalid POST that must
    carry the submitted blocks, not the last saved `config.blocks`."""
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    RescueDocumentConfigFactory(league=league, blocks=_full_blocks())
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))
    blocks = _full_blocks()
    blocks[0]["title"] = "Unsaved block title"
    blocks[0]["questions"][1]["type"] = "run"

    resp = client.post(
        _config_url(tournament, league), {"enabled": "on", "blocks_json": json.dumps(blocks)}
    )
    assert resp.status_code == 400
    seeded = json.loads(
        resp.content.decode()
        .split('id="blocks-data" type="application/json">', 1)[1]
        .split("</script>", 1)[0]
    )
    assert seeded == blocks
    assert b"data-start-json" not in resp.content


@pytest.mark.parametrize(
    "blocks_json",
    [
        "[",
        "{}",
        "[null]",
        '[{"block_id": "b", "title": "B", "questions": [null]}]',
        '[{"block_id": "b", "title": "B", "questions": "x"}]',
        '[{"block_id": "b", "title": "B"}]',
    ],
    ids=[
        "unparseable",
        "not-a-list",
        "null-block",
        "null-question",
        "questions-not-a-list",
        "questions-missing",
    ],
)
def test_invalid_post_keeps_saved_blocks_when_builder_cannot_load(client, blocks_json):
    """The builder starts empty on JSON it cannot load, and saving that
    empty builder writes `[]`. Such a POST must seed the saved blocks and
    reopen the submitted text in the raw JSON editor."""
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    saved = RescueDocumentConfigFactory(league=league, blocks=_full_blocks())
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        _config_url(tournament, league), {"enabled": "on", "blocks_json": blocks_json}
    )
    assert resp.status_code == 400
    seeded = json.loads(
        resp.content.decode()
        .split('id="blocks-data" type="application/json">', 1)[1]
        .split("</script>", 1)[0]
    )
    assert seeded == saved.blocks
    assert b"data-start-json" in resp.content
    textarea = resp.content.decode().split("data-json-textarea>", 1)[1].split("</textarea>", 1)[0]
    assert html.unescape(textarea) == "\n" + blocks_json


def test_invalid_post_with_blank_blocks_stays_in_visual_builder(client):
    """Blank ``blocks_json`` is a valid ``[]`` to the form, so a save that
    fails on another field seeds an empty builder, not the raw editor."""
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    RescueDocumentConfigFactory(league=league, blocks=_full_blocks())
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        _config_url(tournament, league),
        {"enabled": "on", "max_length": "not-a-number", "blocks_json": "  \n "},
    )
    assert resp.status_code == 400
    seeded = json.loads(
        resp.content.decode()
        .split('id="blocks-data" type="application/json">', 1)[1]
        .split("</script>", 1)[0]
    )
    assert seeded == []
    assert b"data-start-json" not in resp.content


def test_invalid_raw_editor_post_stays_in_raw_editor(client):
    """A failed save from the raw JSON editor reopens there even when the
    builder could load it: the builder keeps only the keys it models, so
    seeding it would drop the host's extra keys on the next save."""
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    saved = RescueDocumentConfigFactory(league=league, blocks=_full_blocks())
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))
    blocks = _full_blocks()
    blocks[0]["custom_note"] = "kept only in raw JSON"
    blocks[0]["questions"][0]["hint"] = "also not modelled by the builder"
    blocks_json = json.dumps(blocks, indent=2)

    resp = client.post(
        _config_url(tournament, league),
        {
            "enabled": "on",
            "max_length": "not-a-number",
            "blocks_json": blocks_json,
            "blocks_editor": "json",
        },
    )
    assert resp.status_code == 400
    seeded = json.loads(
        resp.content.decode()
        .split('id="blocks-data" type="application/json">', 1)[1]
        .split("</script>", 1)[0]
    )
    assert seeded == saved.blocks
    assert b"data-start-json" in resp.content
    textarea = resp.content.decode().split("data-json-textarea>", 1)[1].split("</textarea>", 1)[0]
    assert html.unescape(textarea) == "\n" + blocks_json


def test_invalid_visual_editor_post_reseeds_builder(client):
    """``blocks_editor=visual`` keeps the builder-reseed path: its JSON came
    from the builder, so loading it back is lossless."""
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    RescueDocumentConfigFactory(league=league, blocks=_full_blocks())
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))
    blocks = _full_blocks()
    blocks[0]["title"] = "Unsaved block title"

    resp = client.post(
        _config_url(tournament, league),
        {
            "enabled": "on",
            "max_length": "not-a-number",
            "blocks_json": json.dumps(blocks),
            "blocks_editor": "visual",
        },
    )
    assert resp.status_code == 400
    seeded = json.loads(
        resp.content.decode()
        .split('id="blocks-data" type="application/json">', 1)[1]
        .split("</script>", 1)[0]
    )
    assert seeded == blocks
    assert b"data-start-json" not in resp.content


def test_editor_forbidden_from_document_config(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    client.force_login(_member(tournament, TournamentMembership.Role.EDITOR))

    resp = client.get(_config_url(tournament, league))
    assert resp.status_code == 403


def test_league_page_links_to_document_config_for_host(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.get(_league_url(tournament, league))
    assert resp.status_code == 200
    assert _config_url(tournament, league).encode() in resp.content


# ---------------------------------------------------------------------------
# Host: per-team document state
# ---------------------------------------------------------------------------


def test_host_can_view_team_document_list_with_portal_link(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    team = TeamFactory(league=league)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.get(_teams_url(tournament))
    assert resp.status_code == 200
    assert team.name.encode() in resp.content
    token = get_or_create_team_profile(team).access_token
    assert (
        _team_document_url(tournament, team, token).encode() not in resp.content
    )  # portal home, not doc form
    assert _portal_home_url(tournament, team, token).encode() in resp.content


def test_host_can_edit_team_document_row(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    team = TeamFactory(league=league)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        _teams_url(tournament),
        {"team_pk": team.pk, "public": "on", "penalty_percent": "10"},
        follow=True,
    )
    assert resp.status_code == 200
    document = RescueTeamDocument.objects.get(profile__team=team)
    assert document.enabled is False  # checkbox omitted from POST => False
    assert document.public is True
    assert document.penalty_percent == 10


def test_editor_forbidden_from_document_config_teams(client):
    tournament = TournamentFactory(is_public=False)
    client.force_login(_member(tournament, TournamentMembership.Role.EDITOR))

    resp = client.get(_teams_url(tournament))
    assert resp.status_code == 403


def test_team_document_list_always_lists_every_team_and_prefills_filter_controls(client):
    """Promoted from per-league to tournament-wide (see class docstring):
    ``rows`` always spans every Rescue league regardless of ``?league=``/
    ``?q=`` -- narrowing is entirely client-side
    (``static/js/rescue_team_access_filter.js``, live on every keystroke/
    select change, not a server round-trip). ``?league=``/``?q=`` only
    seed the filter controls' initial value, for a deep link and as a
    no-JS fallback (see the ``selected_league``/``q`` context keys)."""
    tournament = TournamentFactory(is_public=False)
    league_a = _rescue_league(tournament, abbrev="RSA")
    league_b = _rescue_league(tournament, abbrev="RSB")
    team_a1 = TeamFactory(league=league_a, name="Alpha Squad")
    team_a2 = TeamFactory(league=league_a, name="Beta Squad")
    team_b1 = TeamFactory(league=league_b, name="Alpha Rescuers")
    team_b2 = TeamFactory(league=league_b, name="Gamma Rescuers")
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.get(_teams_url(tournament))
    assert resp.status_code == 200
    all_teams = {team_a1, team_a2, team_b1, team_b2}
    assert {row["team"] for row in resp.context["rows"]} == all_teams
    assert resp.context["selected_league"] == ""
    assert resp.context["q"] == ""

    # ?league=/?q= still round-trip into context (to prefill the filter
    # controls) but never narrow `rows` -- the client-side script owns
    # narrowing, given every team is always present to filter among.
    resp = client.get(_teams_url(tournament, league=league_a, q="alpha"))
    assert resp.status_code == 200
    assert {row["team"] for row in resp.context["rows"]} == all_teams
    assert resp.context["selected_league"] == league_a.abbrev
    assert resp.context["q"] == "alpha"

    # Every row still carries the data-* attributes the live-filter script
    # reads to narrow client-side.
    html = resp.content.decode()
    assert f'data-league="{league_a.abbrev}"' in html
    assert f'data-league="{league_b.abbrev}"' in html
    assert 'data-search="alpha squad"' in html


# ---------------------------------------------------------------------------
# Team portal: GET (read-only vs editable rendering)
# ---------------------------------------------------------------------------


def test_team_portal_can_get_document_form(client):
    tournament, team, profile = _setup(REQUIRED_TEXT_QUESTION)

    resp = client.get(_team_document_url(tournament, team, profile.access_token))
    assert resp.status_code == 200
    assert b"Describe your robot" in resp.content
    assert b'name="q_text"' in resp.content


def test_wrong_token_gets_404(client):
    tournament, team, _profile = _setup(REQUIRED_TEXT_QUESTION)

    resp = client.get(_team_document_url(tournament, team, "totally-wrong-token"))
    assert resp.status_code == 404


def test_document_form_404_when_config_missing_or_disabled(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    team = TeamFactory(league=league)
    token = get_or_create_team_profile(team).access_token

    resp = client.get(_team_document_url(tournament, team, token))
    assert resp.status_code == 404

    RescueDocumentConfigFactory(league=league, enabled=False, blocks=[])
    resp = client.get(_team_document_url(tournament, team, token))
    assert resp.status_code == 404


def test_document_form_read_only_when_team_disabled(client):
    tournament, team, profile = _setup(REQUIRED_TEXT_QUESTION, document_kwargs={"enabled": False})

    resp = client.get(_team_document_url(tournament, team, profile.access_token))
    assert resp.status_code == 200
    assert b'name="q_text"' not in resp.content
    assert b"read-only" in resp.content


def test_document_form_read_only_after_deadline(client):
    tournament, team, profile = _setup(
        REQUIRED_TEXT_QUESTION, document_kwargs={"deadline": timezone.now() - timedelta(days=1)}
    )

    resp = client.get(_team_document_url(tournament, team, profile.access_token))
    assert resp.status_code == 200
    assert b'name="q_text"' not in resp.content


def test_host_bypasses_read_only_deadline_for_get(client):
    tournament, team, profile = _setup(
        REQUIRED_TEXT_QUESTION, document_kwargs={"deadline": timezone.now() - timedelta(days=1)}
    )
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.get(_team_document_url(tournament, team, profile.access_token))
    assert resp.status_code == 200
    assert b'name="q_text"' in resp.content


# ---------------------------------------------------------------------------
# Team portal: POST answer validation
# ---------------------------------------------------------------------------


def test_post_rejects_missing_required_answer(client):
    tournament, team, profile = _setup(REQUIRED_TEXT_QUESTION)

    resp = client.post(_team_document_url(tournament, team, profile.access_token), {})
    assert resp.status_code == 400
    assert b"This field is required" in resp.content
    document = RescueTeamDocument.objects.get(profile=profile)
    assert "q_text" not in document.answers


def test_post_enforces_max_length(client):
    tournament, team, profile = _setup(REQUIRED_TEXT_QUESTION)  # max_length 10

    resp = client.post(
        _team_document_url(tournament, team, profile.access_token),
        {"q_text": "this text is way past the limit"},
    )
    assert resp.status_code == 400
    assert b"Maximum length" in resp.content
    document = RescueTeamDocument.objects.get(profile=profile)
    assert "q_text" not in document.answers


def test_post_accepts_valid_text_answer_and_redirects(client):
    tournament, team, profile = _setup(REQUIRED_TEXT_QUESTION)

    resp = client.post(
        _team_document_url(tournament, team, profile.access_token), {"q_text": "short"}, follow=True
    )
    assert resp.status_code == 200
    document = RescueTeamDocument.objects.get(profile=profile)
    assert document.answers["q_text"] == "short"


def test_post_rejects_scale_out_of_range(client):
    tournament, team, profile = _setup(SCALE_QUESTION)

    resp = client.post(
        _team_document_url(tournament, team, profile.access_token), {"q_scale": "99"}
    )
    assert resp.status_code == 400
    assert b"between 1 and 5" in resp.content


def test_post_accepts_scale_in_range(client):
    tournament, team, profile = _setup(SCALE_QUESTION)

    resp = client.post(
        _team_document_url(tournament, team, profile.access_token), {"q_scale": "3"}, follow=True
    )
    assert resp.status_code == 200
    document = RescueTeamDocument.objects.get(profile=profile)
    assert document.answers["q_scale"] == 3


def test_post_rejects_select_invalid_option(client):
    tournament, team, profile = _setup(SELECT_QUESTION)

    resp = client.post(
        _team_document_url(tournament, team, profile.access_token), {"q_select": "bogus"}
    )
    assert resp.status_code == 400
    assert b"Select a valid option" in resp.content


def test_post_accepts_valid_select_option(client):
    tournament, team, profile = _setup(SELECT_QUESTION)

    resp = client.post(
        _team_document_url(tournament, team, profile.access_token),
        {"q_select": "junior"},
        follow=True,
    )
    assert resp.status_code == 200
    document = RescueTeamDocument.objects.get(profile=profile)
    assert document.answers["q_select"] == "junior"


# ---------------------------------------------------------------------------
# Team portal: file uploads
# ---------------------------------------------------------------------------


def test_post_upload_accepts_same_type_file(client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    tournament, team, profile = _setup(PDF_QUESTION)

    resp = client.post(
        _team_document_url(tournament, team, profile.access_token),
        {"q_pdf": _pdf_upload()},
        follow=True,
    )
    assert resp.status_code == 200
    document = RescueTeamDocument.objects.get(profile=profile)
    assert RescueDocumentFile.objects.filter(document=document, question_id="q_pdf").exists()


def test_post_upload_rejects_wrong_type_file(client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    tournament, team, profile = _setup(PDF_QUESTION)

    resp = client.post(
        _team_document_url(tournament, team, profile.access_token),
        {"q_pdf": SimpleUploadedFile("report.txt", b"not a pdf", content_type="text/plain")},
    )
    assert resp.status_code == 400
    assert b"Invalid file" in resp.content
    document = RescueTeamDocument.objects.get(profile=profile)
    assert not RescueDocumentFile.objects.filter(document=document, question_id="q_pdf").exists()


def test_post_upload_rejects_oversized_file(client, settings, tmp_path, monkeypatch):
    settings.MEDIA_ROOT = tmp_path
    # Shrink the cap rather than uploading >20 MB of real bytes, mirroring
    # soccer.tests.test_inspection_photos's RobotPhotoForm.MAX_IMAGE_BYTES
    # monkeypatch idiom.
    monkeypatch.setattr(RescueDocumentFileUploadForm, "MAX_PDF_BYTES", 5)
    tournament, team, profile = _setup(PDF_QUESTION)

    resp = client.post(
        _team_document_url(tournament, team, profile.access_token), {"q_pdf": _pdf_upload()}
    )
    assert resp.status_code == 400
    assert b"too large" in resp.content
    document = RescueTeamDocument.objects.get(profile=profile)
    assert not RescueDocumentFile.objects.filter(document=document, question_id="q_pdf").exists()


def test_post_upload_required_file_missing_is_rejected(client):
    tournament, team, profile = _setup(PDF_QUESTION)

    resp = client.post(_team_document_url(tournament, team, profile.access_token), {})
    assert resp.status_code == 400
    assert b"This file is required" in resp.content


def test_post_replaces_existing_file_on_reupload(
    client, settings, tmp_path, django_capture_on_commit_callbacks
):
    settings.MEDIA_ROOT = tmp_path
    tournament, team, profile = _setup(PDF_QUESTION)
    url = _team_document_url(tournament, team, profile.access_token)

    with django_capture_on_commit_callbacks(execute=True):
        client.post(url, {"q_pdf": _pdf_upload(name="first.pdf")})
    document = RescueTeamDocument.objects.get(profile=profile)
    first_file = RescueDocumentFile.objects.get(document=document, question_id="q_pdf")
    first_path = first_file.file.path
    assert pathlib.Path(first_path).exists()

    with django_capture_on_commit_callbacks(execute=True):
        client.post(url, {"q_pdf": _pdf_upload(name="second.pdf")})

    assert RescueDocumentFile.objects.filter(document=document, question_id="q_pdf").count() == 1
    second_file = RescueDocumentFile.objects.get(document=document, question_id="q_pdf")
    assert second_file.original_name == "second.pdf"
    assert not pathlib.Path(first_path).exists()


# ---------------------------------------------------------------------------
# Team portal: deadline enforcement
# ---------------------------------------------------------------------------


def test_post_past_deadline_rejected_for_team(client):
    tournament, team, profile = _setup(
        REQUIRED_TEXT_QUESTION, document_kwargs={"deadline": timezone.now() - timedelta(days=1)}
    )

    resp = client.post(
        _team_document_url(tournament, team, profile.access_token), {"q_text": "short"}
    )
    assert resp.status_code == 403
    document = RescueTeamDocument.objects.get(profile=profile)
    assert document.answers == {}


def test_post_past_deadline_allowed_for_host(client):
    tournament, team, profile = _setup(
        REQUIRED_TEXT_QUESTION, document_kwargs={"deadline": timezone.now() - timedelta(days=1)}
    )
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        _team_document_url(tournament, team, profile.access_token), {"q_text": "short"}, follow=True
    )
    assert resp.status_code == 200
    document = RescueTeamDocument.objects.get(profile=profile)
    assert document.answers["q_text"] == "short"


# ---------------------------------------------------------------------------
# Team portal: inline rich-text image upload
# (RescueDocumentAnswerImageUploadView)
# ---------------------------------------------------------------------------


def test_upload_image_accepts_valid_png_for_input_question(client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    tournament, team, profile = _setup(REQUIRED_TEXT_QUESTION)

    resp = client.post(
        _upload_image_url(tournament, team, profile.access_token),
        {"question_id": "q_text", "file": _png_upload()},
    )

    assert resp.status_code == 200
    url = resp.json()["url"]
    document = RescueTeamDocument.objects.get(profile=profile)
    image = RescueDocumentAnswerImage.objects.get(document=document, question_id="q_text")
    # A relative capability URL keyed by access_key: no portal token, no /media/.
    assert url == _answer_image_url(tournament, image.access_key)
    assert profile.access_token not in url


def _answer_image_url(tournament, key):
    return reverse("rescue:document_answer_image", kwargs={"slug": tournament.slug, "key": key})


def test_answer_image_url_returned_by_upload_serves_the_image_anonymously(
    client, settings, tmp_path
):
    """The capability URL works for anyone holding it (team, host, or a
    reviewer without tournament membership), even on a private tournament."""
    settings.MEDIA_ROOT = tmp_path
    tournament, team, profile = _setup(REQUIRED_TEXT_QUESTION)
    url = client.post(
        _upload_image_url(tournament, team, profile.access_token),
        {"question_id": "q_text", "file": _png_upload()},
    ).json()["url"]

    resp = client.get(url)

    assert resp.status_code == 200
    assert resp["Content-Type"] == "image/png"
    assert b"".join(resp.streaming_content).startswith(b"\x89PNG")
    resp.close()


def test_answer_image_unknown_key_or_other_tournament_404s(client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    tournament, team, profile = _setup(REQUIRED_TEXT_QUESTION)
    client.post(
        _upload_image_url(tournament, team, profile.access_token),
        {"question_id": "q_text", "file": _png_upload()},
    )
    image = RescueDocumentAnswerImage.objects.get()
    other = TournamentFactory(is_public=True)

    assert client.get(_answer_image_url(tournament, "x" * 43)).status_code == 404
    assert client.get(_answer_image_url(other, image.access_key)).status_code == 404


def test_answer_image_uploaded_url_survives_answer_sanitization(client, settings, tmp_path):
    """Round trip: the URL the upload endpoint returns is kept by the
    answer sanitizer when the team saves HTML embedding it, while an
    external image in the same answer is dropped."""
    settings.MEDIA_ROOT = tmp_path
    question = {**REQUIRED_TEXT_QUESTION, "max_length": None}
    tournament, team, profile = _setup(question)
    url = client.post(
        _upload_image_url(tournament, team, profile.access_token),
        {"question_id": "q_text", "file": _png_upload()},
    ).json()["url"]

    client.post(
        _team_document_url(tournament, team, profile.access_token),
        {"q_text": f'<p>hi<img src="{url}"><img src="https://evil.example/p.png"></p>'},
    )

    answer = RescueTeamDocument.objects.get(profile=profile).answers["q_text"]
    assert f'src="{url}"' in answer
    assert "evil.example" not in answer


def test_upload_image_rejects_unknown_question_id(client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    tournament, team, profile = _setup(REQUIRED_TEXT_QUESTION)

    resp = client.post(
        _upload_image_url(tournament, team, profile.access_token),
        {"question_id": "does_not_exist", "file": _png_upload()},
    )

    assert resp.status_code == 400
    assert not RescueDocumentAnswerImage.objects.exists()


def test_upload_image_rejects_non_input_question_type(client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    tournament, team, profile = _setup_mixed_types()

    resp = client.post(
        _upload_image_url(tournament, team, profile.access_token),
        {"question_id": "q_select", "file": _png_upload()},
    )

    assert resp.status_code == 400
    assert not RescueDocumentAnswerImage.objects.exists()


def test_upload_image_rejects_oversized_file(client, settings, tmp_path, monkeypatch):
    settings.MEDIA_ROOT = tmp_path
    # Shrink the cap rather than uploading >5 MB of real bytes, matching
    # test_post_upload_rejects_oversized_file's monkeypatch idiom above.
    monkeypatch.setattr(RescueDocumentAnswerImageUploadForm, "MAX_IMAGE_BYTES", 5)
    tournament, team, profile = _setup(REQUIRED_TEXT_QUESTION)

    resp = client.post(
        _upload_image_url(tournament, team, profile.access_token),
        {"question_id": "q_text", "file": _png_upload()},
    )

    assert resp.status_code == 400
    assert b"too large" in resp.content
    assert not RescueDocumentAnswerImage.objects.exists()


def test_upload_image_rejects_disallowed_extension(client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    tournament, team, profile = _setup(REQUIRED_TEXT_QUESTION)

    resp = client.post(
        _upload_image_url(tournament, team, profile.access_token),
        {"question_id": "q_text", "file": _tiff_upload()},
    )

    assert resp.status_code == 400
    assert b"Invalid image extension" in resp.content
    assert not RescueDocumentAnswerImage.objects.exists()


def test_upload_image_rejects_non_image_content(client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    tournament, team, profile = _setup(REQUIRED_TEXT_QUESTION)

    resp = client.post(
        _upload_image_url(tournament, team, profile.access_token),
        {
            "question_id": "q_text",
            "file": SimpleUploadedFile(
                "photo.png", b"not actually image bytes", content_type="image/png"
            ),
        },
    )

    assert resp.status_code == 400
    assert not RescueDocumentAnswerImage.objects.exists()


def test_upload_image_rejected_when_document_not_editable_for_team(client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    tournament, team, profile = _setup(REQUIRED_TEXT_QUESTION, document_kwargs={"enabled": False})

    resp = client.post(
        _upload_image_url(tournament, team, profile.access_token),
        {"question_id": "q_text", "file": _png_upload()},
    )

    assert resp.status_code == 403
    assert not RescueDocumentAnswerImage.objects.exists()


def test_upload_image_host_can_upload_when_not_editable_for_team(client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    tournament, team, profile = _setup(REQUIRED_TEXT_QUESTION, document_kwargs={"enabled": False})
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        _upload_image_url(tournament, team, profile.access_token),
        {"question_id": "q_text", "file": _png_upload()},
    )

    assert resp.status_code == 200
    document = RescueTeamDocument.objects.get(profile=profile)
    assert RescueDocumentAnswerImage.objects.filter(
        document=document, question_id="q_text"
    ).exists()


def test_upload_image_404_when_config_missing_or_disabled(client, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    team = TeamFactory(league=league)
    token = get_or_create_team_profile(team).access_token

    resp = client.post(
        _upload_image_url(tournament, team, token), {"question_id": "q_text", "file": _png_upload()}
    )
    assert resp.status_code == 404

    RescueDocumentConfigFactory(league=league, enabled=False, blocks=_full_blocks())
    resp = client.post(
        _upload_image_url(tournament, team, token), {"question_id": "q_text", "file": _png_upload()}
    )
    assert resp.status_code == 404
    assert not RescueDocumentAnswerImage.objects.exists()


# ---------------------------------------------------------------------------
# Portal home card (conditional render)
# ---------------------------------------------------------------------------


def test_portal_home_shows_document_card_when_config_enabled(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    RescueDocumentConfigFactory(league=league, enabled=True, blocks=[])
    team = TeamFactory(league=league)
    profile = get_or_create_team_profile(team)

    resp = client.get(_portal_home_url(tournament, team, profile.access_token))
    assert resp.status_code == 200
    assert b"Document Submission" in resp.content
    assert _team_document_url(tournament, team, profile.access_token).encode() in resp.content


def test_portal_home_hides_document_card_when_config_disabled(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    RescueDocumentConfigFactory(league=league, enabled=False, blocks=[])
    team = TeamFactory(league=league)
    profile = get_or_create_team_profile(team)

    resp = client.get(_portal_home_url(tournament, team, profile.access_token))
    assert resp.status_code == 200
    assert b"Document Submission" not in resp.content


def test_portal_home_hides_document_card_when_no_config(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    team = TeamFactory(league=league)
    profile = get_or_create_team_profile(team)

    resp = client.get(_portal_home_url(tournament, team, profile.access_token))
    assert resp.status_code == 200
    assert b"Document Submission" not in resp.content


# ---------------------------------------------------------------------------
# Host: tournament-wide document admin hub (RescueDocumentAdminHubView)
# ---------------------------------------------------------------------------


def test_admin_hub_editor_forbidden(client):
    tournament = TournamentFactory(is_public=False)
    client.force_login(_member(tournament, TournamentMembership.Role.EDITOR))

    resp = client.get(_admin_hub_url(tournament))
    assert resp.status_code == 403


def test_admin_hub_anonymous_get_denied(client):
    tournament = TournamentFactory(is_public=False)

    resp = client.get(_admin_hub_url(tournament))
    assert resp.status_code == 404


def test_admin_hub_empty_tournament_has_no_rows(client):
    tournament = TournamentFactory(is_public=False)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.get(_admin_hub_url(tournament))
    assert resp.status_code == 200
    assert resp.context["rows"] == []


def test_admin_hub_aggregates_status_per_rescue_league(client):
    tournament = TournamentFactory(is_public=False)
    league_a = _rescue_league(tournament, abbrev="RSA", name="Alpha", order=1)
    league_b = _rescue_league(tournament, abbrev="RSB", name="Bravo", order=2)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    config_a = RescueDocumentConfigFactory(league=league_a, enabled=True)
    team1 = TeamFactory(league=league_a)
    team2 = TeamFactory(league=league_a)
    team3 = TeamFactory(league=league_a)
    # League B never gets a RescueDocumentConfig and has no teams at all.

    document1 = RescueTeamDocumentFactory(
        profile=get_or_create_team_profile(team1), answers={"q1": "yes"}
    )
    document2 = RescueTeamDocumentFactory(
        profile=get_or_create_team_profile(team2), answers={"q1": "also yes"}
    )
    # Third team has a document row but with empty answers -- not "submitted".
    RescueTeamDocumentFactory(profile=get_or_create_team_profile(team3), answers={})

    RescueDocumentReviewerFactory(league=league_a, user=UserFactory())
    # Only a submitted (non-draft) review should count toward reviewed_count.
    RescueDocumentReviewFactory(
        document=document1, reviewer=UserFactory(), submitted_at=timezone.now()
    )
    RescueDocumentReviewFactory(document=document2, reviewer=UserFactory(), submitted_at=None)

    resp = client.get(_admin_hub_url(tournament))
    assert resp.status_code == 200
    rows = resp.context["rows"]
    assert [row["league"] for row in rows] == [league_a, league_b]

    row_a = rows[0]
    assert row_a["config"] == config_a
    assert row_a["team_count"] == 3
    assert row_a["submitted_count"] == 2
    assert row_a["reviewer_count"] == 1
    assert row_a["reviewed_count"] == 1

    row_b = rows[1]
    assert row_b["config"] is None
    assert row_b["team_count"] == 0
    assert row_b["submitted_count"] == 0
    assert row_b["reviewer_count"] == 0
    assert row_b["reviewed_count"] == 0


def test_admin_hub_excludes_non_rescue_leagues(client):
    tournament = TournamentFactory(is_public=False)
    rescue_league = _rescue_league(tournament)
    soccer_league = LeagueFactory(tournament=tournament, league_type=League.Type.SOCCER)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.get(_admin_hub_url(tournament))
    assert resp.status_code == 200
    leagues = [row["league"] for row in resp.context["rows"]]
    assert leagues == [rescue_league]
    assert soccer_league not in leagues


# ---------------------------------------------------------------------------
# Host: reviewer roster (RescueDocumentReviewerListView)
# ---------------------------------------------------------------------------


def test_reviewer_roster_lists_every_membership_with_role_and_reviewer_state(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    host_user = _member(tournament, TournamentMembership.Role.HOST)
    editor_user = _member(tournament, TournamentMembership.Role.EDITOR)
    editor_grant = RescueDocumentReviewerFactory(league=league, user=editor_user)
    client.force_login(host_user)

    resp = client.get(_reviewers_url(tournament, league))
    assert resp.status_code == 200
    roster_by_user = {row["user"]: row for row in resp.context["roster"]}

    host_row = roster_by_user[host_user]
    assert host_row["role_label"] == "Host"
    assert host_row["reviewer"] is None

    editor_row = roster_by_user[editor_user]
    assert editor_row["role_label"] == "Editor"
    assert editor_row["reviewer"] == editor_grant


def test_reviewer_roster_includes_external_reviewer_without_membership(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    host_user = _member(tournament, TournamentMembership.Role.HOST)
    external_user = UserFactory()
    external_grant = RescueDocumentReviewerFactory(league=league, user=external_user)
    client.force_login(host_user)

    resp = client.get(_reviewers_url(tournament, league))
    assert resp.status_code == 200
    roster_by_user = {row["user"]: row for row in resp.context["roster"]}

    external_row = roster_by_user[external_user]
    assert not external_row["role_label"]
    assert external_row["reviewer"] == external_grant


def test_reviewer_roster_checkbox_sync_grants_checked_candidate(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    host_user = _member(tournament, TournamentMembership.Role.HOST)
    member = _member(tournament, TournamentMembership.Role.EDITOR)
    client.force_login(host_user)

    resp = client.post(_reviewers_url(tournament, league), {"reviewer": [str(member.pk)]})
    assert resp.status_code in (302, 303)
    assert RescueDocumentReviewer.objects.filter(user=member, league=league).exists()


def test_reviewer_roster_toggle_revokes_existing_reviewer(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    host_user = _member(tournament, TournamentMembership.Role.HOST)
    member = _member(tournament, TournamentMembership.Role.EDITOR)
    grant = RescueDocumentReviewerFactory(league=league, user=member)
    client.force_login(host_user)

    resp = client.post(
        _reviewers_url(tournament, league), {"action": "toggle", "user_pk": member.pk}
    )
    assert resp.status_code in (302, 303)
    assert not RescueDocumentReviewer.objects.filter(pk=grant.pk).exists()


def test_reviewer_roster_editor_forbidden(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    client.force_login(_member(tournament, TournamentMembership.Role.EDITOR))

    resp = client.get(_reviewers_url(tournament, league))
    assert resp.status_code == 403


def test_reviewer_roster_editor_forbidden_post_toggle(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    member = _member(tournament, TournamentMembership.Role.EDITOR)
    client.force_login(member)

    resp = client.post(
        _reviewers_url(tournament, league), {"action": "toggle", "user_pk": member.pk}
    )
    assert resp.status_code == 403
    assert not RescueDocumentReviewer.objects.filter(user=member, league=league).exists()


def test_reviewer_roster_anonymous_get_denied(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)

    resp = client.get(_reviewers_url(tournament, league))
    assert resp.status_code == 404


def test_reviewer_roster_checkbox_sync_grants_referee_candidate(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    host_user = _member(tournament, TournamentMembership.Role.HOST)
    referee_user = UserFactory()
    RefereeFactory(tournament=tournament, user=referee_user)
    client.force_login(host_user)

    resp = client.post(_reviewers_url(tournament, league), {"reviewer": [str(referee_user.pk)]})
    assert resp.status_code in (302, 303)
    assert RescueDocumentReviewer.objects.filter(user=referee_user, league=league).exists()


def test_reviewer_roster_revoke_action_removes_reviewer(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    host_user = _member(tournament, TournamentMembership.Role.HOST)
    grant = RescueDocumentReviewerFactory(league=league)
    client.force_login(host_user)

    resp = client.post(
        _reviewers_url(tournament, league), {"action": "revoke", "reviewer_pk": grant.pk}
    )
    assert resp.status_code in (302, 303)
    assert not RescueDocumentReviewer.objects.filter(pk=grant.pk).exists()


# ---------------------------------------------------------------------------
# Rejected submission keeps the posted answers (RAV-RUN3-R1-F012)
# ---------------------------------------------------------------------------


def test_rejected_post_rerenders_posted_sanitized_text_not_saved_answer(client):
    tournament, team, profile = _setup_mixed_types(
        document_kwargs={"answers": {"q_text": "<p>old</p>"}}
    )

    resp = client.post(
        _team_document_url(tournament, team, profile.access_token),
        # q_select left blank -> 400; q_text is valid and must survive.
        {"q_text": "<p>New text</p><script>alert(1)</script>", "q_scale": "3"},
    )

    assert resp.status_code == 400
    body = resp.content.decode()
    assert "This field is required" in body
    assert "&lt;p&gt;New text" in body  # escaped into the editor textarea
    assert "&lt;p&gt;old" not in body
    assert "&lt;script" not in body  # the sanitized value, not raw POST
    assert 'value="3"' in body
    document = RescueTeamDocument.objects.get(profile=profile)
    assert document.answers == {"q_text": "<p>old</p>"}


def test_rejected_post_keeps_the_answer_that_failed_its_own_check(client):
    tournament, team, profile = _setup(REQUIRED_TEXT_QUESTION)  # max_length 10

    resp = client.post(
        _team_document_url(tournament, team, profile.access_token),
        {"q_text": "<p>this text is way past the limit</p>"},
    )

    assert resp.status_code == 400
    assert b"Maximum length" in resp.content
    assert b"this text is way past the limit" in resp.content
    assert "q_text" not in RescueTeamDocument.objects.get(profile=profile).answers


# ---------------------------------------------------------------------------
# Deadlines are entered and shown in the tournament timezone (RAV-RUN3-R1-F009)
# ---------------------------------------------------------------------------


def test_team_document_deadline_round_trips_in_tournament_timezone(client):
    tournament = TournamentFactory(is_public=False, timezone="Asia/Tokyo")
    league = _rescue_league(tournament)
    team = TeamFactory(league=league)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        _teams_url(tournament),
        {
            "team_pk": team.pk,
            "enabled": "on",
            "deadline": "2026-07-01T23:59",
            "penalty_percent": "0",
        },
    )
    assert resp.status_code in (302, 303)
    document = RescueTeamDocument.objects.get(profile__team=team)
    assert document.deadline == datetime(2026, 7, 1, 14, 59, tzinfo=UTC)

    body = client.get(_teams_url(tournament)).content.decode()
    assert 'value="2026-07-01T23:59"' in body
    assert "Deadline (Asia/Tokyo)" in body


def test_config_default_deadline_round_trips_in_tournament_timezone(client):
    tournament = TournamentFactory(is_public=False, timezone="Asia/Tokyo")
    league = _rescue_league(tournament)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        _config_url(tournament, league),
        {"enabled": "on", "default_deadline": "2026-07-01T23:59", "blocks_json": "[]"},
    )
    assert resp.status_code in (302, 303)
    config = RescueDocumentConfig.objects.get(league=league)
    assert config.default_deadline == datetime(2026, 7, 1, 14, 59, tzinfo=UTC)

    body = client.get(_config_url(tournament, league)).content.decode()
    assert 'value="2026-07-01T23:59"' in body
    assert "Time zone: Asia/Tokyo." in body


def test_portal_shows_deadline_in_tournament_timezone_with_label(client):
    tournament, team, profile = _setup(
        REQUIRED_TEXT_QUESTION,
        document_kwargs={"deadline": datetime(2099, 7, 1, 14, 59, tzinfo=UTC)},
    )
    tournament.timezone = "Asia/Tokyo"
    tournament.save(update_fields=["timezone"])

    resp = client.get(_team_document_url(tournament, team, profile.access_token))

    assert resp.status_code == 200
    assert b"Deadline: 2099-07-01 23:59 (Asia/Tokyo)" in resp.content
