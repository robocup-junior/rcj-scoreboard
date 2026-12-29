"""The editable document type library: site types (superuser) and tournament copies (host)."""

import json

import pytest
from django.urls import reverse

from core.tests.factories import LeagueFactory, UserFactory
from documents.models import DocumentType
from documents.tests.factories import ensure_site_library
from documents.types import copy_to_tournament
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
