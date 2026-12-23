"""Rescue staff tools require their specific hardcoded capabilities."""

import pypdfium2 as pdfium
import pytest
from django.urls import reverse

from core.tests.factories import TournamentFactory, UserFactory
from documents.tests.factories import ReviewerFactory
from rescue.models import RescueMap, RescueRun
from rescue.tests.factories import (
    RescueMapFactory,
    RescueRunFactory,
)
from rescue.tests.views_helpers import (
    _landing_url,
    _line_map_document,
    _map_editor_url,
    _maps_url,
    _run_stage,
    _runs_url,
    _staff,
    _stage_url,
)
from tests.world import module_world

pytestmark = pytest.mark.django_db


def _maps_pdf_url(tournament, league, stage):
    return reverse(
        "rescue:stage_maps_pdf",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )


def build_world():
    """A public tournament with a Line stage holding one finished map."""
    tournament = TournamentFactory(is_public=True)
    stage = _run_stage(tournament)
    map_ = RescueMapFactory(stage=stage, definition=_line_map_document(), is_finished=True)
    return tournament, stage, map_


world = module_world(build_world)


def _user(actor, stage):
    if actor == "no_role":
        return UserFactory()
    if actor == "reviewer":
        return ReviewerFactory(league=stage.league).user
    raise ValueError(f"Unknown actor: {actor}")


def test_non_staff_post_changes_nothing(client, world):
    tournament, stage, map_ = world
    run = RescueRunFactory(stage=stage)
    for actor in (None, "no_role", "reviewer"):
        client.logout()
        if actor:
            client.force_login(_user(actor, stage))
        expected = 403 if actor else 302

        resp = client.post(_maps_url(tournament, stage.league, stage), {"name": "Sneaky"})
        assert resp.status_code == expected, actor
        resp = client.post(_map_editor_url(tournament, stage.league, stage, map_), {"name": "X"})
        assert resp.status_code == expected, actor
        resp = client.post(_runs_url(tournament, stage.league, stage), {"run_id": [run.pk]})
        assert resp.status_code == expected, actor

        assert not RescueMap.objects.filter(stage=stage, name="Sneaky").exists()
        map_.refresh_from_db()
        assert map_.name != "X"
        assert RescueRun.objects.filter(pk=run.pk).exists()


# ---------------------------------------------------------------------------
# Drafts stay out of the PDF unless asked for
# ---------------------------------------------------------------------------


def _pdf_page_count(content):
    return len(pdfium.PdfDocument(content))


def test_maps_pdf_leaves_drafts_out_and_the_list_offers_the_pdf_button_only_when_a_map_is_ready(
    client, world
):
    tournament, stage, _ = world
    client.force_login(_staff(tournament, "rescue.committee"))
    RescueMapFactory(stage=stage, name="Draft", definition=_line_map_document(name="Draft"))
    url = _maps_pdf_url(tournament, stage.league, stage)

    assert _pdf_page_count(client.get(url).content) == 1
    draft = RescueMap.objects.get(name="Draft")
    assert _pdf_page_count(client.get(url, {"maps": [draft.pk]}).content) == 1  # ticked: printed
    assert client.get(url, {"maps": ["\u00b2"]}).status_code in (200, 404)  # no digit, no 500

    for finished, show_plain in (
        ([], False),
        ([False], False),
        ([True], True),
        ([True, False], True),
    ):
        own = _run_stage(tournament, league=stage.league)  # a stage of its own, no maps yet
        for i, is_finished in enumerate(finished):
            RescueMapFactory(
                stage=own,
                name=f"Map {i}",
                definition=_line_map_document(name=f"Map {i}"),
                is_finished=is_finished,
            )
        pdf_url = _maps_pdf_url(tournament, own.league, own)
        html = client.get(_maps_url(tournament, own.league, own)).content.decode()
        assert (f'href="{pdf_url}"' in html) is show_plain, finished
        assert ("Download PDF" in html) is show_plain
        assert "PDF with drafts" not in html  # ticking maps and "PDF of selected" replaced it
        # Every button shown must lead to a PDF; with only drafts it is the 404 for "no maps".
        if finished:
            assert client.get(pdf_url).status_code == (200 if show_plain else 404), finished


# ---------------------------------------------------------------------------
# Links to these pages are hidden from people who cannot open them
# ---------------------------------------------------------------------------


def _staff_links(tournament, stage):
    return [
        _maps_url(tournament, stage.league, stage),
        _runs_url(tournament, stage.league, stage),
    ]


def test_hub_pages_show_staff_links_only_to_those_with_the_capabilities(client, world):
    tournament, stage, _ = world
    pages = (_landing_url(tournament), _stage_url(tournament, stage.league, stage))
    for who in (None, UserFactory()):  # visitors, and a user with no role
        client.logout()
        if who:
            client.force_login(who)
        for url in pages:
            html = client.get(url).content.decode()
            for link in _staff_links(tournament, stage):
                assert f'href="{link}"' not in html

    client.force_login(_staff(tournament, "rescue.committee"))
    landing = client.get(pages[0]).content.decode()
    assert f'href="{pages[1]}"' in landing
    hub = client.get(pages[1]).content.decode()
    for link in _staff_links(tournament, stage):
        assert f'href="{link}"' in hub
