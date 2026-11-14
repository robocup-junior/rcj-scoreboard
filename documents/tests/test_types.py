"""The editable document type library: site types (superuser) and tournament copies (host)."""

import json

import pytest
from django.urls import reverse

from core.models import League, TournamentMembership
from core.tests.factories import LeagueFactory, UserFactory
from documents.models import Document, DocumentType
from documents.scoring import document_max_points
from documents.tests.factories import ensure_site_library
from documents.types import add_document, copy_to_tournament, update_from_template

pytestmark = pytest.mark.django_db

POSTER = "Poster (PDF upload)"
SOCCER_2026_NAMES = {
    "Team description paper",
    "Team description paper (PDF upload)",
    "Poster",
    POSTER,
    "Short-form video",
    "Short-form video (video upload)",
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


def test_the_bundled_library_has_the_soccer_2026_types():
    ensure_site_library()
    types = DocumentType.objects.filter(tournament__isnull=True, year=2026, audience="soccer")
    assert {t.name for t in types} == SOCCER_2026_NAMES
    assert all(t.source_id is None for t in types)
    tdp = _site("Team description paper")
    assert tdp.requirement == "required" and tdp.hand_in == "form" and tdp.counts_toward_ranking
    assert [q["title"] for b in tdp.rubric for q in b["questions"]][:4] == [
        "Electrical",
        "Mechanical",
        "Software",
        "Presentation",
    ]
    assert _site("Technical description paper (Line & Maze)").audience == "rescue"


def test_only_superuser_edits_site_library(client, tournament):
    poster = _site(POSTER)
    _login(client, tournament)
    edit = reverse("documents:type_edit", kwargs={"pk": poster.pk})
    assert client.get(reverse("documents:types")).status_code == 403
    assert client.post(edit, {"name": "Hacked"}).status_code == 403
    poster.refresh_from_db()
    assert poster.name == POSTER

    admin = UserFactory(is_superuser=True, is_staff=True)
    client.force_login(admin)
    assert client.get(reverse("documents:types")).status_code == 200
    assert client.get(edit).status_code == 200


def test_copy_from_library_creates_editable_tournament_copies(client, tournament):
    poster, video = _site(POSTER), _site("Short-form video")
    _login(client, tournament)
    url = reverse("documents:tournament_types", kwargs={"slug": tournament.slug})
    for site in (poster, video):
        response = client.post(url, {"action": "copy", "type": site.pk})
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
        "score_mode": "absolute",
        "late_policy": "accept_late",
        "late_penalty_percent": 0,
        "deadline_zone": "",
        "audience": "soccer",
        "year": 2026,
        "blocks_json": _json(copy.blocks),
        "rubric": _json(copy.rubric),
        "scoring": _json(copy.scoring),
    }
    assert client.post(edit, data).status_code == 302
    copy.refresh_from_db()
    assert copy.name == "Poster (ours)" and copy.max_file_mb == 5 and copy.formats == ["pdf"]
    poster.refresh_from_db()
    assert poster.name == POSTER and poster.max_file_mb == 20


def _json(value):

    return json.dumps(value)


def test_add_document_from_type_copies_settings_and_rubric(tournament, league):
    (copy,) = copy_to_tournament([_site(POSTER)], tournament)
    document = add_document(league, copy)
    assert document.type_id == copy.pk and document.league == league
    assert document.name == POSTER and document.hand_in == "file"
    assert document.file_formats == ["pdf"] and document.max_file_mb == 20
    assert document.requirement == "optional"
    assert document.counts_toward_ranking and document_max_points(document) == 30
    questions = [q for b in document.review_blocks.all() for q in b.questions.all()]
    assert questions and all(q.levels for q in questions)
    blank = add_document(league, name="Safety form")
    assert blank.type_id is None and blank.is_unscored


def test_editing_type_leaves_documents_unchanged(tournament, league):
    (copy,) = copy_to_tournament([_site(POSTER)], tournament)
    document = add_document(league, copy)
    copy.hand_in, copy.max_file_mb, copy.rubric = "link", 1, []
    copy.save()
    document.refresh_from_db()
    assert document.hand_in == "file" and document.max_file_mb == 20
    assert document.review_blocks.exists()


def test_update_from_template_restores_settings(tournament, league):
    (copy,) = copy_to_tournament([_site(POSTER)], tournament)
    document = add_document(league, copy)
    document.hand_in, document.max_file_mb = "link", 1
    document.save()
    document.review_blocks.all().delete()
    update_from_template(document)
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


def test_the_type_pages_render_for_hosts_and_the_superuser(client, tournament):
    _login(client, tournament)
    copy_to_tournament([_site(POSTER)], tournament)
    page = client.get(reverse("documents:tournament_types", kwargs={"slug": tournament.slug}))
    html = page.content.decode()
    assert page.status_code == 200 and "Copy to tournament" in html and "copy of Poster" in html
    admin = UserFactory(is_superuser=True, is_staff=True)
    client.force_login(admin)
    page = client.get(reverse("documents:types"))
    assert page.status_code == 200 and "Team description paper" in page.content.decode()


def test_copying_twice_creates_no_duplicate(tournament):
    site = [_site(POSTER)]
    assert len(copy_to_tournament(site, tournament)) == 1
    assert copy_to_tournament(site, tournament) == []
    assert DocumentType.objects.filter(tournament=tournament, name=POSTER).count() == 1


def test_a_rescue_committee_does_not_see_or_touch_soccer_types(client, tournament):
    from core.models import StaffGrant

    LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    user = UserFactory()
    StaffGrant.objects.create(user=user, tournament=tournament, role="rescue.committee")
    client.force_login(user)
    (soccer_copy,) = copy_to_tournament([_site(POSTER)], tournament)
    url = reverse("documents:tournament_types", kwargs={"slug": tournament.slug})
    html = client.get(url).content.decode()
    assert f"<td>{POSTER}</td>" not in html and f"copy of {POSTER}" not in html
    edit = reverse(
        "documents:tournament_type_edit", kwargs={"slug": tournament.slug, "pk": soccer_copy.pk}
    )
    assert client.get(edit).status_code == 404
    assert client.post(edit, {"action": "delete"}).status_code == 404
    other = _site("Short-form video")
    client.post(url, {"action": "copy", "type": other.pk})
    assert not DocumentType.objects.filter(tournament=tournament, source=other).exists()
    assert DocumentType.objects.filter(pk=soccer_copy.pk).exists()


def test_a_committee_cannot_file_a_type_under_another_sport(client, tournament):
    from core.models import StaffGrant

    LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    user = UserFactory()
    StaffGrant.objects.create(user=user, tournament=tournament, role="rescue.committee")
    client.force_login(user)
    mine = DocumentType.objects.create(tournament=tournament, name="Rescue form", audience="rescue")
    edit = reverse(
        "documents:tournament_type_edit", kwargs={"slug": tournament.slug, "pk": mine.pk}
    )
    data = {
        "name": "Rescue form",
        "hand_in": "form",
        "requirement": "optional",
        "score_mode": "absolute",
        "late_policy": "accept_late",
        "late_penalty_percent": 0,
        "audience": "soccer",
        "blocks_json": "[]",
    }
    response = client.post(edit, data)
    assert response.status_code == 400 and "audience" in response.context["form"].errors
    mine.refresh_from_db()
    assert mine.audience == "rescue"
    assert client.post(edit, {**data, "audience": "rescue"}).status_code == 302


def test_the_template_edit_page_is_the_document_settings_form(client, tournament):
    _login(client, tournament)
    copy = copy_to_tournament([_site(POSTER)], tournament)[0]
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
        "score_mode": "absolute",
        "late_policy": "accept_late",
        "late_penalty_percent": 0,
        "deadline_zone": "",
        "audience": "soccer",
        "year": 2026,
        "blocks_json": _json(copy.blocks),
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
    copy = copy_to_tournament([_site(POSTER)], tournament)[0]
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


def test_committee_cannot_edit_other_sport_template(client, tournament):
    from core.models import StaffGrant

    LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    LeagueFactory(tournament=tournament, abbrev="SOC", league_type="soccer")
    user = UserFactory()
    StaffGrant.objects.create(user=user, tournament=tournament, role="rescue.committee")
    client.force_login(user)
    soccer = DocumentType.objects.create(
        tournament=tournament, name="Soccer form", audience="soccer"
    )
    everyone = DocumentType.objects.create(tournament=tournament, name="Common form", audience="")
    for doc_type in (soccer, everyone):
        edit = reverse(
            "documents:tournament_type_edit", kwargs={"slug": tournament.slug, "pk": doc_type.pk}
        )
        assert client.get(edit).status_code in (403, 404)
        assert client.post(edit, {"action": "delete"}).status_code in (403, 404)
    assert DocumentType.objects.filter(pk__in=[soccer.pk, everyone.pk]).count() == 2
    listing = client.get(reverse("documents:tournament_types", kwargs={"slug": tournament.slug}))
    assert "Soccer form" not in listing.content.decode()


def test_the_for_select_lists_everyone_then_the_sports_in_sidebar_order(client, tournament):
    _login(client, tournament)
    mine = DocumentType.objects.create(tournament=tournament, name="A form")
    page = client.get(
        reverse("documents:tournament_type_edit", kwargs={"slug": tournament.slug, "pk": mine.pk})
    )
    field = page.context["form"].fields["audience"]
    assert [value for value, _ in field.choices] == ["", "rescue", "onstage", "soccer"]
    assert next(label for _, label in field.choices) == "Everyone"
    assert field.label == "For"
    edit = reverse(
        "documents:tournament_type_edit", kwargs={"slug": tournament.slug, "pk": mine.pk}
    )
    assert client.post(edit, _edit_data(mine, audience="rescue")).status_code == 302
    mine.refresh_from_db()
    assert mine.audience == "rescue"
    assert client.post(edit, _edit_data(mine, audience="chess")).status_code == 400


def test_a_template_saves_score_mode_and_max_length(client, tournament):
    _login(client, tournament)
    mine = DocumentType.objects.create(tournament=tournament, name="A form")
    edit = _edit_url(tournament, mine)
    data = _edit_data(mine, score_mode="normalized", max_length=500)
    assert client.post(edit, data).status_code == 302
    mine.refresh_from_db()
    assert mine.score_mode == "normalized" and mine.max_length == 500


def test_max_length_is_copied_from_a_template_to_its_document(tournament, league):
    mine = DocumentType.objects.create(tournament=tournament, name="Essay", max_length=800)
    document = add_document(league, mine)
    assert document.max_length == 800
    mine.max_length = 100
    mine.save()
    update_from_template(document)
    document.refresh_from_db()
    assert document.max_length == 100


def test_a_template_refuses_an_unknown_file_format_and_a_file_hand_in_needs_one(client, tournament):
    _login(client, tournament)
    mine = DocumentType.objects.create(tournament=tournament, name="A form")
    edit = _edit_url(tournament, mine)
    response = client.post(edit, _edit_data(mine, hand_in="file", formats="pdf, exe"))
    assert response.status_code == 400
    assert "Unknown format" in response.context["form"].errors["formats"][0]
    response = client.post(edit, _edit_data(mine, hand_in="file", formats=" , "))
    assert response.status_code == 400 and "formats" in response.context["form"].errors
    assert (
        client.post(edit, _edit_data(mine, hand_in="file", formats=".PDF, png")).status_code == 302
    )
    mine.refresh_from_db()
    assert mine.formats == ["pdf", "png"]


def test_an_unscored_template_does_not_count_toward_the_ranking(client, tournament):
    _login(client, tournament)
    mine = DocumentType.objects.create(tournament=tournament, name="A form")
    data = _edit_data(mine, unscored="on", counts_toward_ranking="on")
    assert client.post(_edit_url(tournament, mine), data).status_code == 302
    mine.refresh_from_db()
    assert mine.unscored and not mine.counts_toward_ranking


def test_a_new_template_prefills_the_usual_file_formats(client, tournament):
    _login(client, tournament)
    mine = DocumentType.objects.create(tournament=tournament, name="A form")
    form = client.get(_edit_url(tournament, mine)).context["form"]
    assert form["formats"].value() == "pdf, png, jpg, webp, mp4, zip"


def test_update_from_template_keeps_the_deadline_zone_and_relinks_the_cabinet_files(
    tournament, league
):
    import datetime

    from django.core.files.uploadedfile import SimpleUploadedFile
    from django.utils import timezone

    from documents.models import CabinetFile

    (copy,) = copy_to_tournament([_site(POSTER)], tournament)
    document = add_document(league, copy)
    stored = CabinetFile.objects.create(
        tournament=tournament,
        file=SimpleUploadedFile("a.pdf", b"x"),
        original_name="a.pdf",
    )
    deadline = timezone.now() + datetime.timedelta(days=3)
    document.default_deadline, document.deadline_zone = deadline, "aoe"
    document.description = f'<a href="/cabinet-file/{stored.pk}/">a</a>'
    document.save()
    document.linked_files.add(stored)

    update_from_template(document)

    document.refresh_from_db()
    assert (document.default_deadline, document.deadline_zone) == (deadline, "aoe")
    assert f"/cabinet-file/{stored.pk}/" not in document.description
    assert not document.linked_files.exists()
