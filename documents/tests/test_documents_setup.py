"""#402 PR4: soccer materials hub, per-material config, link and file hand-ins."""

import datetime
import json
import zoneinfo
from decimal import Decimal

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from core.models import StaffGrant
from core.tests.factories import LeagueFactory, TeamFactory, UserFactory
from documents.forms import DocumentFileUploadForm
from documents.models import Document, DocumentType, validate_blocks_shape
from documents.rubric import validate_review_blocks_payload
from documents.tests.factories import (
    SITE_TYPE_NAMES,
    SubmissionFactory,
    ensure_site_library,
    item_pk,
    seed_item,
    seed_standard,
)
from documents.types import default_blocks

pytestmark = pytest.mark.django_db


def _key(document):
    return next(k for k, name in SITE_TYPE_NAMES.items() if name == document.type.name)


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
    types = _site_types()
    assert len(types) > 5
    for site in types.values():
        assert validate_review_blocks_payload(site.rubric) == []
        assert validate_blocks_shape(site.blocks) == []
        for hand_in in ("file", "link", "form"):
            assert validate_blocks_shape(default_blocks(hand_in, site.name)) == []


def test_site_types_carry_the_published_2026_rubric_items():
    types = _site_types()

    def titles(name):
        return [q["title"] for b in types[name].rubric for q in b["questions"]]

    assert titles("Team description paper")[:4] == [
        "Electrical",
        "Mechanical",
        "Software",
        "Presentation",
    ]
    assert titles("Poster") == [
        "Abstract",
        "Method, Production & Design",
        "Data, Results & Discussion",
        "Photos & Graphics",
        "Layout & Design",
        "Presentation",
    ]
    assert titles("Short-form video") == ["Short Form Video TDP"]
    for name in ("Team description paper", "Poster", "Short-form video"):
        questions = [
            q
            for b in types[name].rubric
            for q in b["questions"]
            if q["client_key"] not in ("bonus-hardware", "bonus-software")
        ]
        assert all(level["description"] for q in questions for level in q["levels"])


def test_defaults_follow_the_decisions(league):
    assert seed_standard(league) == 3
    assert seed_standard(league) == 0  # idempotent
    configs = {_key(c): c for c in Document.objects.filter(league=league)}
    assert configs["tdp"].requirement == "required" and configs["tdp"].hand_in == "form"
    assert configs["poster"].requirement == "optional" and configs["poster"].hand_in == "file"
    assert configs["video"].requirement == "optional" and configs["video"].hand_in == "link"
    # The weights are the old points' share (7, 5 and 1 of 13), the last taking the rounding.
    assert [configs[k].ranking_weight for k in ("tdp", "poster", "video")] == [
        Decimal("53.85"),
        Decimal("38.46"),
        Decimal("7.69"),
    ]
    for config in configs.values():
        assert config.late_policy == "accept_late" and config.score_mode == "absolute"
    tdp = configs["tdp"]
    questions = [q for b in tdp.review_blocks.all() for q in b.questions.all()]
    assert len(questions) == 6
    assert all(q.levels for q in questions)
    assert tdp.scoring == {"levels": [0, 1, 3, 5]}


def test_the_hub_lists_a_leagues_documents(client, host, tournament, league, hub_url):
    assert client.get(hub_url).status_code == 200
    assert not Document.objects.filter(league=league).exists()
    seed_standard(league)
    page = client.get(hub_url)
    assert Document.objects.filter(league=league).count() == 3
    html = page.content.decode()
    assert "Required" in html


def test_the_hub_counts_file_hand_ins_without_answers(client, host, tournament, league, hub_url):
    poster, _ = seed_item(league, "poster")
    SubmissionFactory(
        team=TeamFactory(league=league), document=poster, answers={}, submitted_at=timezone.now()
    )
    cells = [
        cell
        for row in client.get(hub_url).context["rows"]
        for cell in row["cells"]
        if cell["config"].type.name == SITE_TYPE_NAMES["poster"]
    ]
    assert cells[0]["handed_in"] == 1


def test_hub_shows_deadlines_in_the_tournament_timezone(client, host, tournament, league, hub_url):
    """U009: an 18:00 Berlin deadline shows 18:00 on the hub, not the UTC 17:00."""
    tournament.timezone = "Europe/Berlin"
    tournament.save(update_fields=["timezone"])
    seed_standard(league)
    deadline = datetime.datetime(2027, 11, 20, 18, 0, tzinfo=zoneinfo.ZoneInfo("Europe/Berlin"))
    config = Document.objects.get(league=league, type__name=SITE_TYPE_NAMES["tdp"])
    config.default_deadline = deadline
    config.save()
    TeamFactory(league=league, name="Alpha")  # a team with nothing handed in: the to-do list
    html = client.get(hub_url).content.decode()
    assert "Sat 20 Nov 18:00 Europe/Berlin" in html


def test_hub_needs_the_documents_capability(client, tournament, league, hub_url):
    outsider = UserFactory()
    client.force_login(outsider)
    assert client.get(hub_url).status_code in (403, 404)
    StaffGrant.objects.create(user=outsider, tournament=tournament, role="soccer.committee")
    assert client.get(hub_url).status_code == 200
    reviewer = UserFactory()
    StaffGrant.objects.create(user=reviewer, tournament=tournament, role="soccer.reviewer")
    client.force_login(reviewer)
    assert client.get(hub_url).status_code == 403


def test_any_material_can_be_switched_off_including_video(client, host, league):
    config, _ = seed_item(league, "video")
    url = _config_url(league, "video")
    assert client.get(url).status_code == 200
    data = {
        "name": config.name,
        "requirement": "off",
        "hand_in": "link",
        "formats": "",
        "late_policy": "closed",
        "late_penalty_percent": "0",
        "score_mode": config.score_mode,
        "blocks_json": json.dumps(config.blocks),
        "blocks_editor": "json",
        "ranking_points": "1",
        "scoring_max_points": "1",
        "scoring_bonus_points": "0",
    }
    response = client.post(url, data)
    assert response.status_code == 302, response.content.decode()[:2000]
    config.refresh_from_db()
    assert config.requirement == "off"
    assert config.late_policy == "closed"


def test_changing_the_hand_in_swaps_the_questions(client, host, league):
    config, _ = seed_item(league, "poster")
    data = {
        "name": config.name,
        "requirement": "required",
        "hand_in": "link",
        "formats": "",
        "late_policy": "accept_late",
        "late_penalty_percent": "10",
        "score_mode": config.score_mode,
        "blocks_json": json.dumps(config.blocks),
        "blocks_editor": "json",
        "counts_toward_ranking": "on",
        "ranking_points": "5",
        "scoring_max_points": "5",
        "scoring_bonus_points": "0",
    }
    assert client.post(_config_url(league, "poster"), data).status_code == 302
    config.refresh_from_db()
    assert config.hand_in == "link" and config.late_penalty_percent == 10
    assert config.blocks[0]["questions"][0]["type"] == "url"


def test_switching_the_hand_in_swaps_the_questions_after_a_visual_save(client, host, league):
    """The builder serialises extra keys (weight, description, ...): that is not an edit."""
    config, _ = seed_item(league, "poster")
    visual = [
        {
            "block_id": block["block_id"],
            "title": block["title"],
            "weight": 1,
            "questions": [
                {**q, "description": "", "max_length": None, "teamvote_leagues": []}
                for q in block["questions"]
            ],
        }
        for block in config.blocks
    ]
    data = _form_data(client, _config_url(league, "poster")) | {
        "hand_in": "link",
        "formats": "",
        "blocks_json": json.dumps(visual),
    }
    del data["blocks_editor"]
    assert client.post(_config_url(league, "poster"), data).status_code == 302
    config.refresh_from_db()
    assert config.blocks[0]["questions"][0]["type"] == "url"


def test_config_page_rejects_unknown_kind_and_rescue_leagues(client, host, tournament, league):
    seed_item(league, "tdp")
    assert client.get(_config_url(league, 999999)).status_code == 404
    rescue = LeagueFactory(tournament=tournament, abbrev="RES", league_type="rescue")
    url = reverse(
        "documents:settings",
        kwargs={"slug": tournament.slug, "abbrev": rescue.abbrev, "pk": item_pk(league, "tdp")},
    )
    assert client.get(url).status_code == 404


def test_file_hand_in_follows_the_configured_formats_and_size(league):
    config, _ = seed_item(league, "poster")

    def check(name, content_type, size=10, **kwargs):
        upload = SimpleUploadedFile(name, b"x" * size, content_type=content_type)
        form = DocumentFileUploadForm(files={"file": upload}, question_type="file", **kwargs)
        return form.is_valid()

    kwargs = {"formats": ["pdf", "png", "jpg"], "max_mb": config.max_file_mb}
    assert check("poster.pdf", "application/pdf", **kwargs)
    assert check("poster.png", "image/png", **kwargs)
    assert check("poster.jpeg", "image/jpeg", **kwargs)
    assert not check("poster.gif", "image/gif", **kwargs)
    assert not check("poster.pdf", "image/png", **kwargs)  # extension and type must agree
    assert not check(
        "poster.pdf", "application/pdf", size=2 * 1024 * 1024, formats=["pdf"], max_mb=1
    )
    assert not check("poster.png", "image/png", formats=["pdf"], max_mb=None)


def test_saving_an_item_keeps_one_row_and_renames_it(client, host, tournament, league):
    """P-M1: the settings page edits the existing row; a new name must be unique."""
    config, _ = seed_item(league, "tdp")
    seed_item(league, "poster")
    url = _config_url(league, "tdp")
    data = {
        "name": "Paper",
        "requirement": "required",
        "hand_in": "form",
        "formats": "",
        "late_policy": "accept_late",
        "late_penalty_percent": "0",
        "score_mode": config.score_mode,
        "blocks_json": json.dumps(config.blocks),
        "blocks_editor": "json",
        "counts_toward_ranking": "on",
        "ranking_points": "7",
        "scoring_max_points": "7",
        "scoring_bonus_points": "2",
    }
    assert client.post(url, data).status_code == 302
    config.refresh_from_db()
    assert config.name == "Paper" and Document.objects.filter(league=league).count() == 2
    assert client.post(url, {**data, "name": "poster (pdf upload)"}).status_code == 400


def _form_data(client, url):
    """The settings form as the page renders it, ready to post back."""
    form = client.get(url).context["form"]
    data = {name: form[name].value() for name in form.fields}
    return {k: ("" if v is None else v) for k, v in data.items()} | {"blocks_editor": "json"}


def test_the_score_mode_and_max_length_are_edited_on_a_document(client, host, league):
    config, _ = seed_item(league, "poster")
    url = _config_url(league, "poster")
    data = _form_data(client, url) | {"score_mode": "normalized", "max_length": "300"}
    assert client.post(url, data).status_code == 302
    config.refresh_from_db()
    assert config.score_mode == "normalized" and config.max_length == 300


def test_an_unknown_file_format_is_refused_on_a_document(client, host, league):
    seed_item(league, "poster")
    url = _config_url(league, "poster")
    response = client.post(url, _form_data(client, url) | {"formats": "pdf, exe"})
    assert response.status_code == 400 and "formats" in response.context["form"].errors


def test_a_file_hand_in_needs_a_named_format(client, host, league):
    config, _ = seed_item(league, "poster")
    url = _config_url(league, "poster")
    data = _form_data(client, url) | {"hand_in": "file"}
    response = client.post(url, data | {"formats": " , "})
    assert response.status_code == 400
    assert "at least one file format" in response.content.decode()
    assert client.post(url, data | {"formats": "pdf, png"}).status_code == 302
    config.refresh_from_db()
    assert config.file_formats == ["pdf", "png"]
