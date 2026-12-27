"""The public map builders under ``/service/``: no login, no rule set, nothing stored.

What the page is handed (the site library's types read only, every tile usable, no rules), what the
four stateless POSTs answer for a document and that none of them creates a row, and that a map made
there imports into a tournament with its own types and tile designs under the same ids. Who may open
the routes is the access matrix's (``core/tests/access_matrix_declarations/``)."""

import io
import json
import time
import types

import django_ratelimit.core
import pytest
from django.test import Client
from django.urls import reverse
from django.utils import translation

from core.models import TournamentMembership
from rescue.elements import library
from rescue.elements.seeds import seed_types
from rescue.maps import format as map_format
from rescue.maps.checks import RULES_TODO
from rescue.models import RescueElementType, RescueMap, RescueTileDesign
from rescue.public import views
from rescue.tests.factories import RescueMapFactory, RescueMazeMapFactory
from rescue.tests.line_map_helpers import library_designs, line_doc
from rescue.tests.maze_map_editor_helpers import _maze_stage, maze_document
from rescue.tests.views_helpers import _map_import_url, _member, _run_stage
from rescue.views.map_elements import public_builder_context
from tests.helpers import GERMAN_BROWSER

POSTS = ("cards", "check", "png", "targets_pdf")


def rows():
    return tuple(m.objects.count() for m in (RescueMap, RescueElementType, RescueTileDesign))


def post(client, name, document, **extra):
    text = document if isinstance(document, str) else json.dumps(document)
    return client.post(reverse(f"rescue_public:{name}"), {"definition_json": text, **extra})


def sentence(name, response):
    """The first problem a refused post says: the check's JSON ``error``, else the body's text."""
    return response.json()["error"] if name == "check" else response.content.decode()


# A type the visitor made in the browser: placed on a tile, linked to nothing, no source.
MY_CONE = {
    "id": "my-cone",
    "name": "My cone",
    "group": "My types",
    "league": "maze",
    "icon": None,
    "placement": "icon",
    "colour": "#ff8800",
    "link": None,
    "effects": {"no_entry": False, "ends_stretch": False},
    "fields": [{"key": "note", "label": "Note", "kind": "text", "show_on_map": True}],
    "source": "",
    "hash": "",
}


def browser_maze():
    """What the Maze page's browser holds after the visitor made a type and placed it, as the
    export button writes it (the page's document with the edits in it)."""
    doc = json.loads(json.dumps(public_builder_context("maze")["map_document"]))
    doc["types"].append(MY_CONE)
    doc["elements"].append(
        {"id": "my-cone@1,0,0#0", "type": "my-cone", "tile": [1, 0, 0], "attrs": {"note": "hi"}}
    )
    doc["start"] = {"x": 0, "y": 0, "z": 0}
    return doc


@pytest.mark.django_db
def test_a_fresh_site_offers_the_bundled_types_and_tiles_and_no_rules():
    assert not RescueTileDesign.objects.exists()
    for kind in ("maze", "line"):
        page = public_builder_context(kind)
        env = page["builder_environment"]
        assert {t["id"] for t in env["types"]} == set(seed_types(kind))
        assert {t["id"] for t in page["map_document"]["types"]} >= set(seed_types(kind))
        assert (env["ruleSet"], env["ruleInputs"], env["inputs"], env["public"]) == (
            False,
            None,
            {},
            True,
        )
        assert env["draftKey"] == f"public-{kind}"
        cards = page["cards"]
        assert (cards["public"], cards["taps"], cards["maximum"]) == (True, None, None)
        assert RULES_TODO not in {p.code for p in cards["problems"]}
    palette = env["palette"]  # the line page: the bundled tiles when the site library is empty
    assert "bundled-rcj-line-001" in palette and len(palette) >= 80
    assert not RescueTileDesign.objects.exists()  # read from the bundled file, nothing written


@pytest.mark.django_db
def test_the_site_library_is_offered_as_it_is_and_never_a_tournaments_copy():
    library.load_bundled()
    site = {r.document["id"]: library.embed.embedded(r) for r in library.site_rows("maze")}
    page = public_builder_context("maze")
    assert {t["id"]: t for t in page["builder_environment"]["types"]} == site
    assert all(t["source"].startswith("library:") for t in site.values())


@pytest.mark.django_db
def test_the_line_page_offers_every_tile_of_the_library_with_no_notes():
    made = library_designs()  # the site library's tiles
    env = public_builder_context("line")["builder_environment"]
    assert (env["tileLabels"], env["notes"]) == ([], {})
    assert {f"lib-{d.pk}" for d in made.values()} <= set(env["palette"])


@pytest.mark.django_db
@pytest.mark.parametrize("name", POSTS)
def test_a_post_answers_for_the_map_it_is_given_and_stores_nothing(client, name):
    before = rows()
    resp = post(client, name, browser_maze())
    assert resp.status_code == 200
    assert {
        "cards": "text/html",
        "check": "application/json",
        "png": "image/png",
        "targets_pdf": "application/pdf",
    }[name] in resp["Content-Type"]
    assert rows() == before


@pytest.mark.django_db
@pytest.mark.parametrize("name", POSTS)
def test_a_post_refuses_what_is_no_map_and_what_is_too_large(client, name):
    before = rows()
    # check answers 200 with {"ok": false, "error"}; the others refuse with a status and the sentence
    refused = {"check": 200, "cards": 400, "png": 400, "targets_pdf": 400}[name]
    older = post(client, name, {**browser_maze(), "version": 1})
    assert (older.status_code, sentence(name, older)) == (refused, map_format.OLDER)
    assert post(client, name, "not json").status_code == refused
    big = post(client, name, "x" * (views.MAX_BODY + 1))
    assert (big.status_code, "too large" in sentence(name, big)) == (
        200 if name == "check" else 413,
        True,
    )
    assert rows() == before


@pytest.mark.django_db
@pytest.mark.parametrize("name", POSTS)
def test_a_map_with_infinity_in_it_is_refused_not_a_server_error(client, name):
    doc = browser_maze()
    doc["elements"][-1]["attrs"]["note"] = float("inf")  # json.dumps writes Infinity
    resp = post(client, name, doc)
    assert resp.status_code == (200 if name == "check" else 400)
    assert "plain value" in sentence(name, resp)


@pytest.fixture
def _freeze_ratelimit_window(monkeypatch):
    """Keep every request in one rate-limit window (as in core/tests/test_volunteer_form.py): a
    test that straddles a window edge splits its posts over two counters, so a post that should be
    limited may not be."""
    frozen = time.time()
    monkeypatch.setattr(django_ratelimit.core, "time", types.SimpleNamespace(time=lambda: frozen))


@pytest.mark.sweep
@pytest.mark.django_db
@pytest.mark.usefixtures("_freeze_ratelimit_window")
@pytest.mark.parametrize("name", ["cards", "check"])
def test_the_checks_are_limited_an_address_at_a_time(client, name):
    from django.core.cache import cache

    cache.clear()
    codes = {
        post(client, name, "not json").status_code for _ in range(views.CHECK_LIMIT_PER_MIN + 1)
    }
    assert (429 in codes) is (
        name == "cards"
    )  # the check answers a limited post with its 200 sentence
    last = post(client, name, "not json")
    assert "Too many" in sentence(name, last)
    cache.clear()


@pytest.mark.django_db
def test_the_posts_need_the_pages_csrf_token():
    client = Client(enforce_csrf_checks=True)
    assert post(client, "cards", browser_maze()).status_code == 403
    token = client.get(reverse("rescue_public:maze")).cookies["csrftoken"].value
    assert post(client, "cards", browser_maze(), csrfmiddlewaretoken=token).status_code == 200


@pytest.mark.sweep
@pytest.mark.django_db
def test_check_hands_back_the_map_as_the_builder_opens_it(client):
    sent = line_doc(["h* h"])
    answer = post(client, "check", sent).json()
    assert answer["ok"] is True
    assert answer["document"]["tiles"] == map_format.read(sent)["tiles"]
    assert all("routes" in d for d in answer["document"]["tile_set"]["designs"].values())


@pytest.mark.django_db
def test_a_picture_is_of_a_floor_the_map_has_and_of_a_size_that_can_be_drawn(client):
    assert post(client, "png", browser_maze(), floor=1).status_code == 400
    assert post(client, "png", browser_maze(), floor="x").status_code == 400
    big = map_format.empty("maze", width=60, length=60)
    assert post(client, "png", big).status_code == 413


@pytest.mark.sweep
@pytest.mark.django_db
def test_the_checks_without_rules_still_find_what_needs_no_rules(client):
    body = post(client, "cards", maze_document(size=(3, 1, 1), start=None)).content.decode()
    assert 'data-code="no-start"' in body
    assert f'data-code="{RULES_TODO}"' not in body


@pytest.mark.sweep
@pytest.mark.django_db
def test_a_maze_made_in_the_public_builder_imports_into_a_stage_with_its_own_type(
    client, tournament
):
    stage = _maze_stage(tournament)
    target = RescueMazeMapFactory(stage=stage, name="Blank", width=1, length=1)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))
    upload = io.BytesIO(json.dumps(browser_maze()).encode())
    upload.name = "mine.json"
    resp = client.post(_map_import_url(tournament, stage.league, stage, target), {"file": upload})
    assert resp.status_code in (302, 303)
    stored = map_format.read(RescueMap.objects.get(pk=target.pk).definition)
    cone = next(t for t in stored["types"] if t["id"] == "my-cone")
    assert (cone["link"], cone["fields"][0]["key"]) == (None, "note")
    assert [e["type"] for e in stored["elements"]] == ["my-cone"]


@pytest.mark.sweep
@pytest.mark.django_db
def test_a_line_made_in_the_public_builder_imports_with_its_tile_designs_under_their_ids(
    client, tournament
):
    doc = json.loads(json.dumps(line_doc(["h* h"])))
    stage = _run_stage(tournament)
    target = RescueMapFactory(stage=stage, name="Blank", width=1, length=1)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))
    upload = io.BytesIO(json.dumps(doc).encode())
    upload.name = "mine.json"
    resp = client.post(_map_import_url(tournament, stage.league, stage, target), {"file": upload})
    assert resp.status_code in (302, 303)
    stored = map_format.read(RescueMap.objects.get(pk=target.pk).definition)
    assert set(stored["tile_set"]["designs"]) == set(doc["tile_set"]["designs"])
    assert [t["design"] for t in stored["tiles"]] == ["h", "h"]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("home", "Line-Karte bauen"),
        ("line", "Etagen, Route und Typen"),
        ("maze", "Etagen und Typen"),
    ],
)
def test_the_pages_and_answers_follow_the_browser(client, name, text):
    page = client.get(reverse(f"rescue_public:{name}"), **GERMAN_BROWSER).content.decode()
    assert '<html lang="de"' in page
    assert text in page
    if name == "maze":
        german = Client(**GERMAN_BROWSER)
        assert (
            "Keine Startkachel" in post(german, "cards", map_format.empty("maze")).content.decode()
        )
        refused = sentence("check", post(german, "check", "no map"))
        assert refused.startswith("Diese Datei ist keine Kartendatei")


@pytest.mark.django_db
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
