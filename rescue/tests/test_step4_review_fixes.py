"""Regression tests for the step 4 (Materials) review findings, one section per finding."""

import json

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import TournamentMembership
from core.tests.factories import LeagueFactory, TeamFactory, TournamentFactory, UserFactory
from rescue.documents import DocumentConfig, TeamDocument
from rescue.materials import ensure_material
from rescue.portal import get_or_create_team_profile
from rescue.tests.factories import RescueDocumentFileFactory, item_pk
from tests.audit_guard import unlogged_writes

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


def _review_url(league, page, kind, **extra):
    pk = kind if isinstance(kind, int) else item_pk(league, kind)
    return reverse(
        f"materials:review_{page}",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev, "item": pk, **extra},
    )


# V4-4 ------------------------------------------------------------------------------------


def test_review_pages_of_a_material_that_is_not_set_up_create_no_config(
    client, host, tournament, league
):
    team = TeamFactory(league=league)
    form = _review_url(league, "team", 999999, team_pk=team.pk)
    assert client.get(form).status_code == 404
    config_url = _review_url(league, "config", 999999)
    assert client.post(config_url, {"blocks_json": "[]"}).status_code == 404
    assert not DocumentConfig.objects.filter(league=league).exists()
    # So the standard set-up still creates the poster with its published rubric.
    assert ensure_material(league, "poster")[1]
    poster = DocumentConfig.objects.get(league=league, template_key="poster")
    assert poster.review_blocks.exists()


# V4-1 ------------------------------------------------------------------------------------


def test_a_review_file_is_only_served_under_its_own_material_url(client, host, league):
    team = TeamFactory(league=league)
    tdp, _ = ensure_material(league, "tdp")
    ensure_material(league, "poster")
    document = TeamDocument.objects.create(profile=get_or_create_team_profile(team), config=tdp)
    stored = RescueDocumentFileFactory(document=document, question_id="q1")
    kwargs = {"team_pk": team.pk, "file_pk": stored.pk}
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
    config, _ = ensure_material(league, "poster")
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
        "requirement": "required",
        "hand_in": "link",
        "formats": "",
        "late_policy": "accept_late",
        "late_penalty_percent": "0",
        "blocks_json": json.dumps(visual),
        "counts_toward_ranking": "on",
        "ranking_points": "5",
        "scoring_max_points": "5",
        "scoring_bonus_points": "0",
    }
    url = reverse(
        "materials:config",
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
    poster, _ = ensure_material(league, "poster")
    team = TeamFactory(league=league)
    TeamDocument.objects.create(
        profile=get_or_create_team_profile(team),
        config=poster,
        answers={},
        submitted_at=timezone.now(),
    )
    page = client.get(reverse("materials:hub", kwargs={"slug": tournament.slug}))
    cells = [
        c
        for row in page.context["rows"]
        for c in row["cells"]
        if c["config"].template_key == "poster"
    ]
    assert cells[0]["handed_in"] == 1


# V4-11 -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "target",
    ["hub_rules", "config", "load_template", "review_config", "review_assignments", "review_form"],
)
def test_a_late_archive_refuses_the_material_writes_on_the_locked_row(
    client, host, tournament, league, monkeypatch, target
):
    from core.archive import TournamentArchived

    config, _ = ensure_material(league, "tdp")
    team = TeamFactory(league=league)
    kwargs = {"slug": tournament.slug, "abbrev": league.abbrev, "item": item_pk(league, "tdp")}
    cfg_kwargs = {"slug": kwargs["slug"], "abbrev": kwargs["abbrev"], "pk": kwargs["item"]}
    posts = {
        "hub_rules": (
            reverse("materials:hub", kwargs={"slug": tournament.slug}),
            {"action": "conflict_rules"},
        ),
        "config": (reverse("materials:config", kwargs=cfg_kwargs), {"requirement": "off"}),
        "load_template": (
            reverse("materials:config", kwargs=cfg_kwargs),
            {"action": "load_template"},
        ),
        "review_config": (_review_url(league, "config", "tdp"), {"blocks_json": "[]"}),
        "review_assignments": (
            _review_url(league, "assignments", "tdp"),
            {"action": "remove"},
        ),
        "review_form": (_review_url(league, "team", "tdp", team_pk=team.pk), {"action": "draft"}),
    }
    url, data = posts[target]

    def refuse(*args, **kwargs):
        raise TournamentArchived(tournament)

    monkeypatch.setattr("core.archive.lock_tournament", refuse)
    assert client.post(url, data).status_code == 423
    config.refresh_from_db()
    assert config.requirement == "required" and config.review_blocks.exists()
    assert tournament.materials_conflicts_off == []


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
    from rescue.review import validate_review_blocks_payload

    errors = validate_review_blocks_payload(
        _rubric([{"label": "No", "points": 0}, {"label": "Half", "points": points}])
    )
    assert any("whole numbers" in e for e in errors)


def test_whole_level_points_are_valid_including_json_floats():
    from rescue.review import validate_review_blocks_payload

    levels = [{"label": "No", "points": 0}, {"label": "Yes", "points": 3.0}]
    assert validate_review_blocks_payload(_rubric(levels)) == []


# V4-21 -----------------------------------------------------------------------------------


@pytest.mark.parametrize("label", ["", "   "])
def test_a_level_needs_a_label(label):
    from rescue.review import validate_review_blocks_payload

    errors = validate_review_blocks_payload(
        _rubric([{"label": "No", "points": 0}, {"label": label, "points": 2}])
    )
    assert any("needs a label" in e for e in errors)


# V4-23 -----------------------------------------------------------------------------------


def test_saved_blocks_the_builder_cannot_load_open_in_the_raw_editor(client, host, league):
    config, _ = ensure_material(league, "tdp")
    with unlogged_writes("seeding blocks that fail validation, as an older save may have left"):
        DocumentConfig.objects.filter(pk=config.pk).update(
            blocks=[{"block_id": "main", "title": "T", "questions": [None]}]
        )
    url = reverse(
        "materials:config",
        kwargs={
            "slug": league.tournament.slug,
            "abbrev": league.abbrev,
            "pk": item_pk(league, "tdp"),
        },
    )
    response = client.get(url)
    assert response.context["raw_blocks_json"]
    assert "data-start-json" in response.content.decode()


def test_the_flat_builder_fallback_runs_even_when_the_seed_cannot_be_read():
    """No JS test runner here: guard the order in the source. The fallback must sit after the
    try/catch that swallows the seed error, or a bad seed leaves flat mode without its block."""
    from pathlib import Path

    source = (
        Path(__file__).resolve().parents[2] / "static/js/rescue_document_builder.js"
    ).read_text()
    assert source.index("if (flat && !blocks.length)") > source.index("} catch (e) {")


# V4-13 -----------------------------------------------------------------------------------


@pytest.mark.parametrize("posted", [{}, {"blocks_json": ""}, {"blocks_json": "  \n"}])
def test_a_blank_rubric_payload_deletes_nothing(client, host, league, posted):
    config, _ = ensure_material(league, "tdp")
    blocks = config.review_blocks.count()
    response = client.post(_review_url(league, "config", "tdp"), posted)
    assert response.status_code == 400
    assert "nothing was changed" in response.content.decode()
    assert config.review_blocks.count() == blocks > 0


# V4-18 -----------------------------------------------------------------------------------


def test_reloading_the_rubric_says_which_assignments_went(client, host, league):
    from rescue.documents import DocumentReviewer
    from rescue.review import ReviewAssignment, ReviewBlock

    config, _ = ensure_material(league, "tdp")
    custom = ReviewBlock.objects.create(
        league=league, config=config, client_key="custom", title="Custom", order=99
    )
    reviewer = DocumentReviewer.objects.create(user=UserFactory(), league=league)
    ReviewAssignment.objects.create(review_block=custom, reviewer=reviewer)
    url = reverse(
        "materials:config",
        kwargs={
            "slug": league.tournament.slug,
            "abbrev": league.abbrev,
            "pk": item_pk(league, "tdp"),
        },
    )
    response = client.post(url, {"action": "load_template"}, follow=True)
    text = " ".join(str(m) for m in response.context["messages"])
    assert "1 reviewer assignment(s)" in text
    assert not ReviewAssignment.objects.exists()
    assert "reviewer assignments of blocks that go" in response.content.decode()


# V4-19 -----------------------------------------------------------------------------------


def test_an_on_time_hand_in_is_not_called_overdue_after_the_deadline(client, tournament, league):
    from datetime import timedelta

    ensure_material(league, "video")
    team = TeamFactory(league=league)
    profile = get_or_create_team_profile(team)
    config = DocumentConfig.objects.get(league=league, template_key="video")
    TeamDocument.objects.create(
        profile=profile,
        config=config,
        answers={"link": "https://x.org"},
        submitted_at=timezone.now() - timedelta(days=2),
    )
    config.default_deadline = timezone.now() - timedelta(days=1)
    config.save()
    page = client.get(
        reverse(
            "materials:team_portal_home",
            kwargs={"slug": tournament.slug, "team_pk": team.pk, "token": profile.access_token},
        )
    ).content.decode()
    assert "Handed in" in page
    assert "late hand-ins are accepted" not in page
    assert "changes are marked late" in page


# V4-22 -----------------------------------------------------------------------------------


def test_an_optional_leveled_question_can_be_cleared(client, host, league):
    from rescue.review import DocumentReview, ReviewQuestion

    config, _ = ensure_material(league, "tdp")
    team = TeamFactory(league=league)
    question = ReviewQuestion.objects.filter(review_block__config=config, bonus=False).first()
    question.required = False
    question.save()
    url = _review_url(league, "team", "tdp", team_pk=team.pk)
    picked = max(level["points"] for level in question.levels)
    assert client.post(url, {str(question.pk): str(picked), "action": "draft"}).status_code == 302
    review = DocumentReview.objects.get()
    assert review.scores[str(question.pk)] == picked
    assert "No score" in client.get(url).content.decode()
    assert client.post(url, {str(question.pk): "", "action": "draft"}).status_code == 302
    review.refresh_from_db()
    assert str(question.pk) not in review.scores


# V4-24 -----------------------------------------------------------------------------------


def test_a_file_hand_in_needs_a_named_format(client, host, league):
    config, _ = ensure_material(league, "poster")
    url = reverse(
        "materials:config",
        kwargs={
            "slug": league.tournament.slug,
            "abbrev": league.abbrev,
            "pk": item_pk(league, "poster"),
        },
    )
    data = {
        "requirement": "required",
        "hand_in": "file",
        "formats": " , ",
        "late_policy": "accept_late",
        "late_penalty_percent": "0",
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
    ensure_material(league, "video")
    team = TeamFactory(league=league)
    profile = get_or_create_team_profile(team)
    page = client.get(
        reverse(
            "materials:team_material",
            kwargs={
                "slug": tournament.slug,
                "team_pk": team.pk,
                "token": profile.access_token,
                "item": item_pk(league, "video"),
            },
        )
    ).content.decode()
    assert 'for="q-link"' in page and 'id="q-link"' in page


# V4-27 -----------------------------------------------------------------------------------


def test_the_reverse_guard_names_the_migrations_it_belongs_to():
    import importlib

    migration = importlib.import_module("rescue.migrations.0006_document_config_required")
    source = importlib.import_module("inspect").getsource(migration.refuse_if_soccer_materials)
    assert "rescue.0004-0006" in source and "rescue.0003" not in source


# V4-9 and V4-26 --------------------------------------------------------------------------


def _portal(league, team, kind, token=None):
    profile = get_or_create_team_profile(team)
    return reverse(
        "materials:team_material",
        kwargs={
            "slug": league.tournament.slug,
            "team_pk": team.pk,
            "token": token or profile.access_token,
            "item": item_pk(league, kind),
        },
    )


def _pdf(content=b"%PDF-1.4 one"):
    from django.core.files.uploadedfile import SimpleUploadedFile

    return SimpleUploadedFile("poster.pdf", content, content_type="application/pdf")


def test_a_double_submit_of_a_link_keeps_one_version(client, league):
    ensure_material(league, "video")
    team = TeamFactory(league=league)
    url = _portal(league, team, "video")
    first = client.post(url, {"link": "https://example.org/v"})
    second = client.post(url, {"link": "https://example.org/v"})
    assert first.status_code == second.status_code == 302
    document = TeamDocument.objects.get(config__league=league, config__template_key="video")
    assert document.versions.count() == 1
    client.post(url, {"link": "https://example.org/other"})
    assert document.versions.count() == 2  # a real change is still a new version


def test_a_double_submit_of_an_upload_neither_errors_nor_duplicates(client, league):
    ensure_material(league, "poster")
    team = TeamFactory(league=league)
    url = _portal(league, team, "poster")
    assert client.post(url, {"file": _pdf()}).status_code == 302
    assert client.post(url, {"file": _pdf()}).status_code == 302
    document = TeamDocument.objects.get(config__league=league, config__template_key="poster")
    assert document.versions.count() == 1 and document.files.count() == 1
    # A different file under the same name is a change: kept as a new version.
    assert client.post(url, {"file": _pdf(b"%PDF-1.4 two")}).status_code == 302
    assert document.versions.count() == 2 and document.files.count() == 1
    with document.files.get().file.open("rb") as handle:
        assert handle.read() == b"%PDF-1.4 two"


def test_the_legacy_first_version_is_backfilled_once(client, league):
    ensure_material(league, "video")
    team = TeamFactory(league=league)
    config = DocumentConfig.objects.get(league=league, template_key="video")
    document = TeamDocument.objects.create(
        profile=get_or_create_team_profile(team),
        config=config,
        answers={"link": "https://old.example.org"},
        submitted_at=timezone.now(),
    )
    url = _portal(league, team, "video")
    client.post(url, {"link": "https://new.example.org"})
    client.post(url, {"link": "https://new.example.org"})
    assert document.versions.count() == 2  # the legacy hand-in, then the new one


def test_a_late_archive_refuses_a_team_hand_in(client, league, monkeypatch):
    from core.archive import TournamentArchived

    ensure_material(league, "video")
    team = TeamFactory(league=league)

    def refuse(*args, **kwargs):
        raise TournamentArchived(league.tournament)

    monkeypatch.setattr("rescue.documents.lock_tournament", refuse)
    response = client.post(_portal(league, team, "video"), {"link": "https://example.org/v"})
    assert response.status_code == 423
    assert not TeamDocument.objects.filter(submitted_at__isnull=False).exists()


def test_the_version_names_the_signed_in_contact_in_account_mode(client, league):
    ensure_material(league, "video")
    team = TeamFactory(league=league)
    contact = UserFactory()
    team.contacts.create(email=contact.email, kind="mentor")
    client.force_login(contact)
    assert (
        client.post(
            _portal(league, team, "video", token="account"), {"link": "https://example.org/v"}
        ).status_code
        == 302
    )
    version = TeamDocument.objects.get(config__league=league).versions.get()
    assert version.saved_by == contact


def test_a_private_link_save_stays_anonymous(client, league):
    ensure_material(league, "video")
    team = TeamFactory(league=league)
    client.post(_portal(league, team, "video"), {"link": "https://example.org/v"})
    assert TeamDocument.objects.get(config__league=league).versions.get().saved_by is None
