"""#402 PR4: soccer materials hub, per-material config, link and file hand-ins."""

import datetime
import json
import zoneinfo

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory
from django.urls import reverse

from core.models import StaffGrant, TournamentMembership
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory, UserFactory
from rescue.documents import (
    DocumentConfig,
    TeamDocument,
    _validate_answers,
    validate_blocks_shape,
)
from rescue.forms import RescueDocumentFileUploadForm
from rescue.materials import ensure_material, ensure_soccer_materials, rubric_payload
from rescue.review import validate_review_blocks_payload
from rescue.tests.factories import RescueTeamProfileFactory, item_pk
from soccer.materials import KINDS, blocks_for, load_template

pytestmark = pytest.mark.django_db


@pytest.fixture
def tournament():
    return TournamentFactory()


@pytest.fixture
def league(tournament):
    return LeagueFactory(tournament=tournament, abbrev="SOC", league_type="soccer")


@pytest.fixture
def host(client, tournament):
    user = UserFactory()
    TournamentMembership.objects.create(user=user, tournament=tournament, role="host")
    client.force_login(user)
    return user


def _hub(tournament):
    return reverse("materials:hub", kwargs={"slug": tournament.slug})


def _config_url(league, kind):
    return reverse(
        "materials:config",
        kwargs={
            "slug": league.tournament.slug,
            "abbrev": league.abbrev,
            "pk": kind if isinstance(kind, int) else item_pk(league, kind),
        },
    )


def test_templates_and_catalogue_are_valid():
    for kind in KINDS:
        template = load_template(kind)
        assert template["version"] == 2 and template["kind"] == kind
        assert validate_review_blocks_payload(rubric_payload(template)) == []
        for hand_in in ("file", "link", "form"):
            assert validate_blocks_shape(blocks_for(kind, hand_in)) == []


def test_templates_carry_the_published_2026_rubric_items():
    def titles(kind):
        return [q["title"] for b in load_template(kind)["blocks"] for q in b["questions"]]

    assert titles("tdp")[:4] == ["Electrical", "Mechanical", "Software", "Presentation"]
    assert titles("poster") == [
        "Abstract",
        "Method, Production & Design",
        "Data, Results & Discussion",
        "Photos & Graphics",
        "Layout & Design",
        "Presentation",
    ]
    assert titles("video") == ["Short Form Video TDP"]
    for kind in ("tdp", "poster", "video"):
        template = load_template(kind)
        assert template["source"]["url"].startswith(
            "https://robocup-junior.github.io/soccer-rules/"
        )
        questions = [q for b in template["blocks"] for q in b["questions"] if not q["bonus"]]
        assert all(level["description"] for q in questions for level in q["levels"])
    # No engineering journal rubric is published: it stays a marked placeholder.
    journal = load_template("journal")
    assert journal["placeholder"] is True and journal["source"] is None
    assert "TODO: confirm with committee" in journal["notes"][0]


def test_defaults_follow_the_decisions(league):
    assert ensure_soccer_materials(league) == 4
    assert ensure_soccer_materials(league) == 0  # idempotent
    configs = {c.template_key: c for c in DocumentConfig.objects.filter(league=league)}
    assert configs["tdp"].requirement == "required" and configs["tdp"].hand_in == "form"
    assert configs["poster"].requirement == "required" and configs["poster"].hand_in == "file"
    assert configs["video"].requirement == "optional" and configs["video"].hand_in == "link"
    assert configs["journal"].requirement == "optional"
    assert not configs["journal"].counts_toward_ranking  # review-only
    assert [configs[k].ranking_points for k in ("tdp", "poster", "video")] == [7, 5, 1]
    for config in configs.values():
        assert config.late_policy == "accept_late" and config.score_mode == "absolute"
    tdp = configs["tdp"]
    questions = [q for b in tdp.review_blocks.all() for q in b.questions.all()]
    assert len(questions) == 6 and sum(q.bonus for q in questions) == 2
    assert all(q.levels for q in questions)
    assert tdp.scoring == {"max_points": 7, "bonus_points": 2, "levels": [0, 1, 3, 5]}


def test_the_standard_items_button_seeds_them_and_the_hub_lists_them(
    client, host, tournament, league
):
    LeagueFactory(tournament=tournament, abbrev="RES", league_type="rescue")
    assert client.get(_hub(tournament)).status_code == 200
    assert not DocumentConfig.objects.filter(league=league).exists()
    client.post(
        reverse("materials:use_standard", kwargs={"slug": tournament.slug}), {"league": league.pk}
    )
    page = client.get(_hub(tournament))
    assert DocumentConfig.objects.filter(league=league).count() == 4
    assert not DocumentConfig.objects.filter(league__league_type="rescue").exists()
    html = page.content.decode()
    assert "Required" in html and "Unscored (reviewed only)" in html


def test_hub_shows_deadlines_in_the_tournament_timezone(client, host, tournament, league):
    """U009: an 18:00 Berlin deadline shows 18:00 on the hub, not the UTC 17:00."""
    tournament.timezone = "Europe/Berlin"
    tournament.save(update_fields=["timezone"])
    ensure_soccer_materials(league)
    deadline = datetime.datetime(2027, 11, 20, 18, 0, tzinfo=zoneinfo.ZoneInfo("Europe/Berlin"))
    config = DocumentConfig.objects.get(league=league, template_key="tdp")
    config.default_deadline = deadline
    config.save()
    TeamFactory(league=league, name="Alpha")  # a team with nothing handed in: the to-do list
    html = client.get(_hub(tournament)).content.decode()
    assert "Sat 20 Nov 18:00 Europe/Berlin" in html
    assert "Sat 20 Nov 18:00 Europe/Berlin" in html


def test_hub_needs_the_documents_capability(client, tournament, league):
    outsider = UserFactory()
    client.force_login(outsider)
    assert client.get(_hub(tournament)).status_code in (403, 404)
    StaffGrant.objects.create(user=outsider, tournament=tournament, role="soccer.committee")
    assert client.get(_hub(tournament)).status_code == 200
    reviewer = UserFactory()
    StaffGrant.objects.create(user=reviewer, tournament=tournament, role="soccer.reviewer")
    client.force_login(reviewer)
    assert client.get(_hub(tournament)).status_code == 403


def test_any_material_can_be_switched_off_including_video(client, host, league):
    config, _ = ensure_material(league, "video")
    url = _config_url(league, "video")
    assert client.get(url).status_code == 200
    data = {
        "requirement": "off",
        "hand_in": "link",
        "formats": "",
        "late_policy": "closed",
        "late_penalty_percent": "0",
        "blocks_json": json.dumps(config.blocks),
        "blocks_editor": "json",
        "ranking_points": "1",
        "scoring_max_points": "1",
        "scoring_bonus_points": "0",
    }
    response = client.post(url, data)
    assert response.status_code == 302, response.content.decode()[:2000]
    config.refresh_from_db()
    assert config.requirement == "off" and not config.enabled
    assert config.late_policy == "closed"


def test_changing_the_hand_in_swaps_the_questions(client, host, league):
    config, _ = ensure_material(league, "poster")
    data = {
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
    }
    assert client.post(_config_url(league, "poster"), data).status_code == 302
    config.refresh_from_db()
    assert config.hand_in == "link" and config.late_penalty_percent == 10
    assert config.blocks[0]["questions"][0]["type"] == "url"


def test_config_page_rejects_unknown_kind_and_rescue_leagues(client, host, tournament, league):
    ensure_material(league, "tdp")
    assert client.get(_config_url(league, 999999)).status_code == 404
    rescue = LeagueFactory(tournament=tournament, abbrev="RES", league_type="rescue")
    url = reverse(
        "materials:config",
        kwargs={"slug": tournament.slug, "abbrev": rescue.abbrev, "pk": item_pk(league, "tdp")},
    )
    assert client.get(url).status_code == 404


def test_an_archived_tournament_shows_an_item_read_only_and_seeds_nothing(
    client, host, tournament, league
):
    ensure_material(league, "tdp")
    tournament.is_archived = True
    tournament.save()
    response = client.get(_config_url(league, "tdp"))
    assert response.status_code == 200 and response.context["read_only"]
    other = LeagueFactory(tournament=tournament, abbrev="OTH", league_type="soccer")
    client.get(_hub(tournament))
    assert not DocumentConfig.objects.filter(league=other).exists()


def _answers(config, **post):
    profile = RescueTeamProfileFactory(team=TeamFactory(league=config.league))
    document = TeamDocument.objects.create(profile=profile, config=config)
    request = RequestFactory().post("/", post)
    return _validate_answers(config, document, request)


def test_link_hand_in_accepts_http_and_https_only(league):
    config, _ = ensure_material(league, "video")
    for good in ("https://youtu.be/abc", "http://example.org/v.mp4"):
        answers, _, errors = _answers(config, link=good)
        assert not errors and answers["link"] == good
    for bad in ("javascript:alert(1)", "ftp://example.org/x", "not a link"):
        _, _, errors = _answers(config, link=bad)
        assert "link" in errors


def test_file_hand_in_follows_the_configured_formats_and_size(league):
    config, _ = ensure_material(league, "poster")

    def check(name, content_type, size=10, **kwargs):
        upload = SimpleUploadedFile(name, b"x" * size, content_type=content_type)
        form = RescueDocumentFileUploadForm(files={"file": upload}, question_type="file", **kwargs)
        return form.is_valid()

    kwargs = {"formats": config.file_formats, "max_mb": config.max_file_mb}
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
    config, _ = ensure_material(league, "tdp")
    ensure_material(league, "poster")
    url = _config_url(league, "tdp")
    data = {
        "name": "Paper",
        "requirement": "required",
        "hand_in": "form",
        "formats": "",
        "late_policy": "accept_late",
        "late_penalty_percent": "0",
        "blocks_json": json.dumps(config.blocks),
        "blocks_editor": "json",
        "counts_toward_ranking": "on",
        "ranking_points": "7",
        "scoring_max_points": "7",
        "scoring_bonus_points": "2",
    }
    assert client.post(url, data).status_code == 302
    config.refresh_from_db()
    assert config.name == "Paper" and DocumentConfig.objects.filter(league=league).count() == 2
    assert client.post(url, {**data, "name": "poster"}).status_code == 400
