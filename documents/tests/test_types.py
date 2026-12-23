"""The editable document type library: site types (superuser) and tournament copies (host)."""

import datetime
import json

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from core.models import League
from core.tests.factories import LeagueFactory, UserFactory
from documents.models import CabinetFile, Document, DocumentType
from documents.scoring import document_max_points
from documents.tests.factories import add_document, ensure_site_library, login_host
from documents.types import blank_type_fields, copy_to_tournament, update_from_template
from tests.helpers import give_permission

pytestmark = pytest.mark.django_db

POSTER = "Poster (PDF upload)"


def _site(name):
    ensure_site_library()
    return DocumentType.objects.get(tournament__isnull=True, name=name)


def _json(value):

    return json.dumps(value)


def _edit_url(tournament, copy):
    return reverse(
        "documents:tournament_type_edit", kwargs={"slug": tournament.slug, "pk": copy.pk}
    )


def _edit_data(copy, **extra):
    return {
        "name": copy.name,
        "description": "",
        "requirement": "required",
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


def test_a_host_copies_edits_and_adds_from_library_types_and_documents_keep_their_own_values(
    client, tournament, league
):
    """The host's whole template life on one tournament: slow because each step is a request on
    the same copies, documents and site library."""
    poster, video = _site(POSTER), _site("Short-form video")
    login_host(client, tournament)
    client.post(
        reverse("tournament:league_create", kwargs={"slug": tournament.slug}),
        {
            "name": "Soccer Open",
            "abbrev": "NEW",
            "league_type": "soccer",
            "points_win": 3,
            "points_draw": 1,
            "points_loss": 0,
            "bye_home_goals": 10,
        },
    )
    assert League.objects.filter(tournament=tournament, abbrev="NEW").exists()
    assert not Document.objects.filter(tournament=tournament).exists()
    assert not DocumentType.objects.filter(tournament=tournament).exists(), (
        "a new league gets no documents or types by itself"
    )

    edit_site = reverse("documents:type_edit", kwargs={"pk": poster.pk})
    assert client.get(reverse("documents:types")).status_code == 403
    assert client.post(edit_site, {"name": "Hacked"}).status_code == 403
    poster.refresh_from_db()
    assert poster.name == POSTER
    client.force_login(UserFactory(is_superuser=True, is_staff=True))
    assert client.get(reverse("documents:types")).status_code == 200
    assert client.get(edit_site).status_code == 200, "only a superuser edits the site library"
    login_host(client, tournament)

    url = reverse("documents:tournament_types", kwargs={"slug": tournament.slug})
    for site in (poster, video):
        response = client.post(url, {"action": "copy", "type": site.pk})
        assert response.status_code == 302
    copies = DocumentType.objects.filter(tournament=tournament)
    assert {c.source_id for c in copies} == {poster.pk, video.pk}
    copy = copies.get(source=poster)
    assert copy.rubric == poster.rubric and copy.blocks == poster.blocks and copy.year == 2026
    assert copy_to_tournament([poster], tournament) == [], "copying twice creates no duplicate"
    assert DocumentType.objects.filter(tournament=tournament, name=POSTER).count() == 1

    document = add_document(league, copy)
    assert document.type_id == copy.pk and document.league == league
    assert document.name == POSTER and document.blocks == copy.blocks
    assert document.requirement == "optional"
    assert document.counts_toward_ranking and document_max_points(document) == 30
    questions = [q for b in document.review_blocks.all() for q in b.questions.all()]
    assert questions and all(q.levels for q in questions)
    blank = add_document(league, name="Safety form")
    assert blank.type_id is None and blank.is_unscored
    assert blank.blocks == []
    assert (
        DocumentType.objects.create(tournament=tournament, **blank_type_fields("A form")).blocks
        == []
    ), "a new document and a new template start without blocks"

    stored = CabinetFile.objects.create(
        tournament=tournament, file=SimpleUploadedFile("a.pdf", b"x"), original_name="a.pdf"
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
    assert not document.linked_files.exists(), "update from template relinks the cabinet files"

    copy.requirement, copy.rubric = "required", []
    copy.save()
    document.refresh_from_db()
    assert document.requirement == "optional"
    assert document.review_blocks.exists(), "editing a type leaves documents unchanged"

    video_copy = copies.get(source=video)
    edit = reverse(
        "documents:tournament_type_edit", kwargs={"slug": tournament.slug, "pk": video_copy.pk}
    )
    assert client.get(edit + "?tab=rubric").context["tab"] == "rubric"
    response = client.post(
        edit, _edit_data(video_copy, name="Video (ours)", rubric_json=_json(_RUBRIC))
    )
    assert response.status_code == 302
    video_copy.refresh_from_db()
    assert video_copy.rubric[0]["title"] == "Clarity"
    assert "Max 6 points" in client.get(edit).content.decode()  # derived from the rubric
    before = video_copy.rubric
    response = client.post(edit, _edit_data(video_copy, name="Renamed"))
    assert response.status_code == 302
    video_copy.refresh_from_db()
    assert video_copy.name == "Renamed" and video_copy.rubric == before, "no rubric json keeps it"
    response = client.post(edit, _edit_data(video_copy, name="Again", rubric_json="{"))
    assert response.status_code == 400
    assert response.context["tab"] == "rubric"
    assert response.context["form"]["name"].value() == "Again"
    video_copy.refresh_from_db()
    assert video_copy.name == "Renamed" and video_copy.rubric == before

    mine = DocumentType.objects.create(tournament=tournament, name="A form")
    edit = _edit_url(tournament, mine)
    assert client.post(edit, _edit_data(mine, audience="rescue")).status_code == 302
    mine.refresh_from_db()
    assert mine.audience == "rescue"
    assert client.post(edit, _edit_data(mine, audience="chess")).status_code == 400
    assert client.post(edit, _edit_data(mine, max_length=500)).status_code == 302
    mine.refresh_from_db()
    assert mine.max_length == 500
    data = _edit_data(mine, unscored="on", counts_toward_ranking="on")
    assert client.post(edit, data).status_code == 302
    mine.refresh_from_db()
    assert mine.unscored and not mine.counts_toward_ranking

    essay = DocumentType.objects.create(tournament=tournament, name="Essay", max_length=800)
    essay_document = add_document(league, essay)
    assert essay_document.max_length == 800
    essay.max_length = 100
    essay.save()
    update_from_template(essay_document)
    essay_document.refresh_from_db()
    assert essay_document.max_length == 100


def test_a_committee_sees_and_files_only_types_of_its_own_sport(client, tournament):
    LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    LeagueFactory(tournament=tournament, abbrev="SOC", league_type="soccer")
    user = UserFactory()
    give_permission(user, tournament, "rescue.committee")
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

    mine = DocumentType.objects.create(tournament=tournament, name="Rescue form", audience="rescue")
    edit = _edit_url(tournament, mine)
    data = _edit_data(mine, audience="soccer")
    response = client.post(edit, data)
    assert response.status_code == 400 and "audience" in response.context["form"].errors
    mine.refresh_from_db()
    assert mine.audience == "rescue", "a committee cannot file a type under another sport"
    assert client.post(edit, {**data, "audience": "rescue"}).status_code == 302

    soccer = DocumentType.objects.create(
        tournament=tournament, name="Soccer form", audience="soccer"
    )
    everyone = DocumentType.objects.create(tournament=tournament, name="Common form", audience="")
    for doc_type in (soccer, everyone):
        edit = _edit_url(tournament, doc_type)
        assert client.get(edit).status_code in (403, 404)
        assert client.post(edit, {"action": "delete"}).status_code in (403, 404)
    assert DocumentType.objects.filter(pk__in=[soccer.pk, everyone.pk]).count() == 2
    assert "Soccer form" not in client.get(url).content.decode()
