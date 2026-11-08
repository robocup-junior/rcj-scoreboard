"""The editable document type library: site types (superuser) and tournament copies (host)."""

import json

import pytest
from django.urls import reverse

from core.models import League, TournamentMembership
from core.tests.factories import LeagueFactory, UserFactory
from documents.models import Document, DocumentType
from documents.review import document_max_points
from documents.tests.factories import ensure_site_library, migrate_documents
from documents.types import add_document, copy_to_tournament, reset_to_type

pytestmark = pytest.mark.django_db

SITE_NAMES = {
    "Team description paper",
    "Poster",
    "Short-form video",
    "Engineering journal",
    "Community award vote",
}


def _site(name):
    ensure_site_library()
    return DocumentType.objects.get(tournament__isnull=True, name=name)


def _login(client, tournament, *, superuser=False):
    user = UserFactory(is_superuser=superuser, is_staff=superuser)
    if not superuser:
        TournamentMembership.objects.create(user=user, tournament=tournament, role="host")
    client.force_login(user)
    return user


def test_site_library_seeded_with_five_soccer_types():
    ensure_site_library()  # the migration's own seed step, in case an earlier test flushed it
    types = DocumentType.objects.filter(tournament__isnull=True)
    assert {t.name for t in types} == SITE_NAMES
    assert all(t.year == 2026 and t.sport == "soccer" and t.source_id is None for t in types)
    tdp = _site("Team description paper")
    assert tdp.requirement == "required" and tdp.hand_in == "form" and tdp.counts_toward_ranking
    assert [q["title"] for b in tdp.rubric for q in b["questions"]][:4] == [
        "Electrical",
        "Mechanical",
        "Software",
        "Presentation",
    ]
    assert _site("Engineering journal").unscored
    assert _site("Community award vote").scope == "league"


def test_only_superuser_edits_site_library(client, tournament):
    poster = _site("Poster")
    _login(client, tournament)
    edit = reverse("documents:type_edit", kwargs={"pk": poster.pk})
    assert client.get(reverse("documents:types")).status_code == 403
    assert client.post(edit, {"name": "Hacked"}).status_code == 403
    poster.refresh_from_db()
    assert poster.name == "Poster"

    admin = UserFactory(is_superuser=True, is_staff=True)
    client.force_login(admin)
    assert client.get(reverse("documents:types")).status_code == 200
    assert client.get(edit).status_code == 200


def test_copy_from_library_creates_editable_tournament_copies(client, tournament):
    poster, video = _site("Poster"), _site("Short-form video")
    _login(client, tournament)
    url = reverse("documents:tournament_types", kwargs={"slug": tournament.slug})
    response = client.post(url, {"action": "copy", "types": [poster.pk, video.pk]})
    assert response.status_code == 302
    copies = DocumentType.objects.filter(tournament=tournament)
    assert {c.source_id for c in copies} == {poster.pk, video.pk}
    copy = copies.get(source=poster)
    assert copy.rubric == poster.rubric and copy.blocks == poster.blocks and copy.year == 2026

    edit = reverse(
        "documents:tournament_type_edit", kwargs={"slug": tournament.slug, "pk": copy.pk}
    )
    assert client.get(edit).status_code == 200
    data = {
        "name": "Poster (ours)",
        "description": "",
        "hand_in": "file",
        "formats": "pdf",
        "max_file_mb": 5,
        "requirement": "required",
        "counts_toward_ranking": "on",
        "scope": "league",
        "score_mode": "absolute",
        "late_policy": "accept_late",
        "late_penalty_percent": 0,
        "deadline_zone": "",
        "sport": "soccer",
        "year": 2026,
        "blocks": _json(copy.blocks),
        "rubric": _json(copy.rubric),
        "scoring": _json(copy.scoring),
    }
    assert client.post(edit, data).status_code == 302
    copy.refresh_from_db()
    assert copy.name == "Poster (ours)" and copy.max_file_mb == 5 and copy.formats == ["pdf"]
    poster.refresh_from_db()
    assert poster.name == "Poster" and poster.max_file_mb == 20


def _json(value):

    return json.dumps(value)


def test_add_document_from_type_copies_settings_and_rubric(tournament, league):
    (copy,) = copy_to_tournament([_site("Poster")], tournament)
    document = add_document(league, copy)
    assert document.type_id == copy.pk and document.league == league
    assert document.name == "Poster" and document.hand_in == "file"
    assert document.file_formats == ["pdf", "png", "jpg"] and document.max_file_mb == 20
    assert document.requirement == "required"
    assert document.counts_toward_ranking and document_max_points(document) == 30
    questions = [q for b in document.review_blocks.all() for q in b.questions.all()]
    assert questions and all(q.levels for q in questions)
    blank = add_document(league, name="Safety form")
    assert blank.type_id is None and blank.is_unscored


def test_editing_type_leaves_documents_unchanged(tournament, league):
    (copy,) = copy_to_tournament([_site("Poster")], tournament)
    document = add_document(league, copy)
    copy.hand_in, copy.max_file_mb, copy.rubric = "link", 1, []
    copy.save()
    document.refresh_from_db()
    assert document.hand_in == "file" and document.max_file_mb == 20
    assert document.review_blocks.exists()


def test_reset_to_type_restores_settings(tournament, league):
    (copy,) = copy_to_tournament([_site("Poster")], tournament)
    document = add_document(league, copy)
    document.hand_in, document.max_file_mb = "link", 1
    document.save()
    document.review_blocks.all().delete()
    reset_to_type(document)
    document.refresh_from_db()
    assert document.hand_in == "file" and document.max_file_mb == 20
    assert document.review_blocks.exists()


def test_new_league_gets_no_documents_or_types_by_itself(client, tournament):
    _login(client, tournament)
    client.post(
        reverse("tournament:league_create", kwargs={"slug": tournament.slug}),
        {
            "name": "Soccer Open",
            "abbrev": "SOC",
            "league_type": "soccer",
            "points_win": 3,
            "points_draw": 1,
            "points_loss": 0,
            "bye_home_goals": 10,
        },
    )
    assert League.objects.filter(tournament=tournament, abbrev="SOC").exists()
    assert not Document.objects.filter(tournament=tournament).exists()
    assert not DocumentType.objects.filter(tournament=tournament).exists()


@pytest.mark.django_db(transaction=True)
def test_existing_soccer_document_linked_to_tournament_copy_after_migration():
    apps = migrate_documents([("documents", "0006_drop_kind_and_points")])
    try:
        Tournament = apps.get_model("core", "Tournament")
        League = apps.get_model("core", "League")
        Document = apps.get_model("documents", "Document")
        tournament = Tournament.objects.create(
            name="T", slug="t-types", start_date="2026-01-01", end_date="2026-01-02"
        )
        soccer = League.objects.create(
            tournament=tournament, name="Soccer", abbrev="SOC", league_type="soccer", order=0
        )
        poster = Document.objects.create(
            tournament=tournament,
            league=soccer,
            name="Poster",
            template_key="poster",
            hand_in="file",
            blocks=[],
        )
        custom = Document.objects.create(tournament=tournament, league=soccer, name="Mine")

        leaf = migrate_documents()
        Document = leaf.get_model("documents", "Document")
        Type = leaf.get_model("documents", "DocumentType")
        poster = Document.objects.get(pk=poster.pk)
        assert poster.type.tournament_id == tournament.pk and poster.type.name == "Poster"
        assert poster.type.source.tournament_id is None
        assert Type.objects.filter(tournament_id=tournament.pk).count() == 1
        assert Document.objects.get(pk=custom.pk).type_id is None
        assert not hasattr(Document, "template_key") or "template_key" not in {
            f.name for f in Document._meta.get_fields()
        }
    finally:
        migrate_documents()


def test_the_type_pages_render_for_hosts_and_the_superuser(client, tournament):
    _login(client, tournament)
    copy_to_tournament([_site("Poster")], tournament)
    page = client.get(reverse("documents:tournament_types", kwargs={"slug": tournament.slug}))
    html = page.content.decode()
    assert page.status_code == 200 and "Copy from library" in html and "copy of Poster" in html
    admin = UserFactory(is_superuser=True, is_staff=True)
    client.force_login(admin)
    page = client.get(reverse("documents:types"))
    assert page.status_code == 200 and "Team description paper" in page.content.decode()


def test_copying_twice_creates_no_duplicate(tournament):
    site = [_site("Poster")]
    assert len(copy_to_tournament(site, tournament)) == 1
    assert copy_to_tournament(site, tournament) == []
    assert DocumentType.objects.filter(tournament=tournament, name="Poster").count() == 1


def test_a_rescue_committee_does_not_see_or_touch_soccer_types(client, tournament):
    from core.models import StaffGrant

    LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    user = UserFactory()
    StaffGrant.objects.create(user=user, tournament=tournament, role="rescue.committee")
    client.force_login(user)
    (soccer_copy,) = copy_to_tournament([_site("Poster")], tournament)
    url = reverse("documents:tournament_types", kwargs={"slug": tournament.slug})
    html = client.get(url).content.decode()
    assert "Poster" not in html
    edit = reverse(
        "documents:tournament_type_edit", kwargs={"slug": tournament.slug, "pk": soccer_copy.pk}
    )
    assert client.get(edit).status_code == 404
    assert client.post(edit, {"action": "delete"}).status_code == 404
    other = _site("Short-form video")
    client.post(url, {"action": "copy", "types": [other.pk]})
    assert not DocumentType.objects.filter(tournament=tournament, source=other).exists()
    assert DocumentType.objects.filter(pk=soccer_copy.pk).exists()


def test_a_committee_cannot_file_a_type_under_another_sport(client, tournament):
    from core.models import StaffGrant

    LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    user = UserFactory()
    StaffGrant.objects.create(user=user, tournament=tournament, role="rescue.committee")
    client.force_login(user)
    mine = DocumentType.objects.create(tournament=tournament, name="Rescue form", sport="rescue")
    edit = reverse(
        "documents:tournament_type_edit", kwargs={"slug": tournament.slug, "pk": mine.pk}
    )
    data = {
        "name": "Rescue form",
        "hand_in": "form",
        "requirement": "optional",
        "scope": "league",
        "score_mode": "absolute",
        "late_policy": "accept_late",
        "late_penalty_percent": 0,
        "sport": "soccer",
        "blocks": "[]",
    }
    response = client.post(edit, data)
    assert response.status_code == 400 and "sport" in response.context["form"].errors
    mine.refresh_from_db()
    assert mine.sport == "rescue"
    assert client.post(edit, {**data, "sport": "rescue"}).status_code == 302


@pytest.mark.django_db(transaction=True)
def test_a_disabled_document_stays_off_when_enabled_is_dropped():
    apps = migrate_documents([("documents", "0009_drop_template_key")])
    try:
        Tournament = apps.get_model("core", "Tournament")
        League = apps.get_model("core", "League")
        Document = apps.get_model("documents", "Document")
        tournament = Tournament.objects.create(
            name="T", slug="t-off", start_date="2026-01-01", end_date="2026-01-02"
        )
        league = League.objects.create(
            tournament=tournament, name="Soccer", abbrev="SOC", league_type="soccer", order=0
        )
        off = Document.objects.create(
            tournament=tournament, league=league, name="A", requirement="required", enabled=False
        )
        on = Document.objects.create(
            tournament=tournament, league=league, name="B", requirement="required", enabled=True
        )

        leaf = migrate_documents()
        Document = leaf.get_model("documents", "Document")
        assert Document.objects.get(pk=off.pk).requirement == "off"
        assert Document.objects.get(pk=on.pk).requirement == "required"
        LogEntry = leaf.get_model("auditlog", "LogEntry")
        assert (
            LogEntry.objects.filter(
                object_pk=str(tournament.pk),
                additional_data__migration="documents.0010_keep_disabled_documents_off",
            ).count()
            == 1
        )

        back = migrate_documents([("documents", "0009_drop_template_key")])
        assert back.get_model("documents", "Document").objects.get(pk=off.pk).enabled is False
        assert back.get_model("documents", "Document").objects.get(pk=on.pk).enabled is True
    finally:
        migrate_documents()


def test_the_template_edit_page_is_the_document_settings_form(client, tournament):
    _login(client, tournament)
    copy = copy_to_tournament([_site("Poster")], tournament)[0]
    url = reverse("documents:tournament_type_edit", kwargs={"slug": tournament.slug, "pk": copy.pk})
    html = client.get(url).content.decode()
    assert 'id="document-config-form"' in html and "data-block-builder" in html
    assert 'data-rich-text="1"' in html and 'name="hand_in"' in html and "Rubric</a>" in html
    assert 'name="scope"' not in html and "default_deadline" not in html
    assert "<optgroup" in html  # the long zone list is grouped by region


def _edit_url(tournament, copy):
    return reverse(
        "documents:tournament_type_edit", kwargs={"slug": tournament.slug, "pk": copy.pk}
    )


def _edit_data(copy, **extra):
    return {
        "name": copy.name,
        "description": "",
        "hand_in": "file",
        "formats": "pdf",
        "max_file_mb": 5,
        "requirement": "required",
        "scope": "league",
        "score_mode": "absolute",
        "late_policy": "accept_late",
        "late_penalty_percent": 0,
        "deadline_zone": "",
        "sport": "soccer",
        "year": 2026,
        "blocks": _json(copy.blocks),
    } | extra


_RUBRIC = [
    {
        "client_key": "b1",
        "title": "Clarity",
        "weight": 1,
        "questions": [
            {
                "client_key": "q1",
                "title": "Is it clear?",
                "description": "",
                "scale_least": 1,
                "scale_most": 6,
                "required": True,
                "levels": [],
            }
        ],
    }
]


def test_the_template_editor_has_the_rubric_as_a_tab_and_saves_it_with_the_settings(
    client, tournament
):
    _login(client, tournament)
    copy = copy_to_tournament([_site("Poster")], tournament)[0]
    edit = _edit_url(tournament, copy)
    page = client.get(edit + "?tab=rubric")
    assert page.context["tab"] == "rubric"
    html = page.content.decode()
    assert "data-rubric-levels" in html and 'name="rubric_json"' in html
    assert 'name="scoring"' not in html and "scoring_max_points" not in html
    assert ">Blocks</a>" in html and ">Rubric</a>" in html

    response = client.post(edit, _edit_data(copy, name="Poster (ours)", rubric_json=_json(_RUBRIC)))

    assert response.status_code == 302
    copy.refresh_from_db()
    assert copy.name == "Poster (ours)" and copy.rubric[0]["title"] == "Clarity"
    assert "Max 6 points" in client.get(edit).content.decode()  # derived from the rubric


def test_a_template_save_without_rubric_json_keeps_the_rubric(client, tournament):
    _login(client, tournament)
    copy = copy_to_tournament([_site("Poster")], tournament)[0]
    before = copy.rubric

    response = client.post(_edit_url(tournament, copy), _edit_data(copy, name="Renamed"))

    assert response.status_code == 302
    copy.refresh_from_db()
    assert copy.name == "Renamed" and copy.rubric == before


def test_an_invalid_template_rubric_saves_nothing(client, tournament):
    _login(client, tournament)
    copy = copy_to_tournament([_site("Poster")], tournament)[0]
    before, name = copy.rubric, copy.name

    response = client.post(
        _edit_url(tournament, copy), _edit_data(copy, name="Renamed", rubric_json="{")
    )

    assert response.status_code == 400
    assert response.context["tab"] == "rubric"
    assert response.context["form"]["name"].value() == "Renamed"
    copy.refresh_from_db()
    assert copy.name == name and copy.rubric == before


def test_the_old_template_rubric_urls_redirect_to_the_rubric_tab(client, tournament):
    _login(client, tournament)
    copy = copy_to_tournament([_site("Poster")], tournament)[0]
    old = reverse(
        "documents:tournament_type_rubric", kwargs={"slug": tournament.slug, "pk": copy.pk}
    )

    response = client.get(old)

    assert response.status_code == 302
    assert response["Location"] == _edit_url(tournament, copy) + "?tab=rubric"
    assert client.post(old, {"rubric_json": "[]"}).status_code == 405
