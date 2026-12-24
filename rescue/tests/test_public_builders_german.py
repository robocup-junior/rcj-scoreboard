"""The public map builders in German: the page and its answers follow the browser, the map does not."""

import json

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import translation

from rescue.maps import format as map_format
from rescue.tests.line_map_helpers import line_doc
from rescue.views.map_elements import public_builder_context

GERMAN = {"headers": {"accept-language": "de-DE,de;q=0.9"}}

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("home", "Line-Karte bauen"),
        ("line", "Etagen, Route und Typen"),
        ("maze", "Etagen und Typen"),
    ],
)
def test_the_pages_follow_the_browser(client, name, text):
    page = client.get(reverse(f"rescue_public:{name}"), **GERMAN).content.decode()
    assert '<html lang="de"' in page
    assert text in page


def test_the_answers_come_in_german():
    client = Client()
    maze = json.dumps(map_format.empty("maze"))

    def post(name, text):
        url = reverse(f"rescue_public:{name}")
        return client.post(url, {"definition_json": text}, **GERMAN).content.decode()

    assert "Keine Startkachel" in post("cards", maze)
    refused = json.loads(post("check", "no map"))
    assert refused["error"].startswith("Diese Datei ist keine Kartendatei")


@pytest.mark.parametrize("kind", ["line", "maze"])
def test_the_map_itself_is_the_same_in_every_language(kind):
    """A file made on a German page holds the same names as one made on an English page."""

    def names():
        env = public_builder_context(kind)
        return json.dumps([env[k] for k in sorted(env) if "json" in k or "document" in k])

    with translation.override("de"):
        german = names()
    with translation.override("en"):
        assert names() == german != "[]"


def test_a_line_map_exports_the_same_in_german():
    with translation.override("de"):
        german = map_format.export(map_format.read(line_doc()))
    assert german == map_format.export(map_format.read(line_doc()))
