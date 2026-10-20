"""Rescue maps, runs and the schedule page are editor tools (#267, #268).

On a public tournament they used to answer anyone: teams could read
tomorrow's (draft) map and every run's map and score. Each route now
needs an editor: anonymous visitors go to login, signed-in users without
a tournament role (document reviewers included) get 403.
"""

import re

import pytest
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import TournamentFactory, UserFactory
from rescue.models import RescueMap, RescueRun
from rescue.tests.factories import (
    RescueDocumentReviewerFactory,
    RescueMapFactory,
    RescueRunFactory,
)
from rescue.tests.test_views import (
    _cms_map_definition,
    _landing_url,
    _map_editor_url,
    _map_export_url,
    _maps_url,
    _member,
    _run_stage,
    _runs_url,
    _schedule_url,
    _stage_url,
)

pytestmark = pytest.mark.django_db


def _maps_pdf_url(tournament, league, stage):
    return reverse(
        "rescue:stage_maps_pdf",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )


def _setup():
    tournament = TournamentFactory(is_public=True)
    stage = _run_stage(tournament)
    map_ = RescueMapFactory(stage=stage, definition=_cms_map_definition(), is_finished=True)
    return tournament, stage, map_


ROUTES = {
    "maps": lambda t, s, m: _maps_url(t, s.league, s),
    "map_editor": lambda t, s, m: _map_editor_url(t, s.league, s, m),
    "map_export": lambda t, s, m: _map_export_url(t, s.league, s, m),
    "maps_pdf": lambda t, s, m: _maps_pdf_url(t, s.league, s),
    "schedule": lambda t, s, m: _schedule_url(t, s.league, s),
    "runs": lambda t, s, m: _runs_url(t, s.league, s),
}


def _user(actor, tournament, stage):
    if actor == "no_role":
        return UserFactory()
    if actor == "reviewer":
        return RescueDocumentReviewerFactory(league=stage.league).user
    return _member(tournament, actor)


@pytest.mark.parametrize("route", ROUTES)
def test_anonymous_is_sent_to_login(client, route):
    tournament, stage, map_ = _setup()
    resp = client.get(ROUTES[route](tournament, stage, map_))
    assert resp.status_code == 302
    assert resp["Location"].startswith("/accounts/login/")


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("actor", ["no_role", "reviewer"])
def test_signed_in_without_edit_role_is_forbidden(client, route, actor):
    tournament, stage, map_ = _setup()
    client.force_login(_user(actor, tournament, stage))
    resp = client.get(ROUTES[route](tournament, stage, map_))
    assert resp.status_code == 403


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("role", [TournamentMembership.Role.EDITOR, TournamentMembership.Role.HOST])
def test_editor_and_host_can_open(client, route, role):
    tournament, stage, map_ = _setup()
    client.force_login(_member(tournament, role))
    resp = client.get(ROUTES[route](tournament, stage, map_))
    assert resp.status_code == 200


@pytest.mark.parametrize("actor", [None, "no_role", "reviewer"])
def test_non_editor_post_changes_nothing(client, actor):
    tournament, stage, map_ = _setup()
    run = RescueRunFactory(stage=stage)
    if actor:
        client.force_login(_user(actor, tournament, stage))
    expected = 403 if actor else 302

    resp = client.post(_maps_url(tournament, stage.league, stage), {"name": "Sneaky"})
    assert resp.status_code == expected
    resp = client.post(_map_editor_url(tournament, stage.league, stage, map_), {"name": "X"})
    assert resp.status_code == expected
    resp = client.post(_schedule_url(tournament, stage.league, stage), {"action": "generate"})
    assert resp.status_code == expected
    resp = client.post(_runs_url(tournament, stage.league, stage), {"run_id": [run.pk]})
    assert resp.status_code == expected

    assert not RescueMap.objects.filter(stage=stage, name="Sneaky").exists()
    map_.refresh_from_db()
    assert map_.name != "X"
    assert RescueRun.objects.filter(pk=run.pk).exists()


# ---------------------------------------------------------------------------
# Drafts stay out of the PDF unless asked for
# ---------------------------------------------------------------------------


def _pdf_page_count(content):
    match = re.search(rb"/Type\s*/Pages.*?/Count\s+(\d+)", content, re.DOTALL)
    assert match is not None
    return int(match.group(1))


def test_maps_pdf_leaves_drafts_out_by_default(client):
    tournament, stage, _ = _setup()
    RescueMapFactory(stage=stage, name="Draft", definition=_cms_map_definition(name="Draft"))
    client.force_login(_member(tournament, TournamentMembership.Role.EDITOR))
    url = _maps_pdf_url(tournament, stage.league, stage)

    assert _pdf_page_count(client.get(url).content) == 1
    assert _pdf_page_count(client.get(url, {"drafts": "1"}).content) == 2


def test_maps_pdf_with_only_drafts_is_404_by_default(client):
    tournament = TournamentFactory(is_public=True)
    stage = _run_stage(tournament)
    RescueMapFactory(stage=stage, definition=_cms_map_definition())
    client.force_login(_member(tournament, TournamentMembership.Role.EDITOR))

    assert client.get(_maps_pdf_url(tournament, stage.league, stage)).status_code == 404


@pytest.mark.parametrize(
    ("finished", "show_plain", "show_drafts"),
    [
        ([], False, False),
        ([False], False, True),
        ([True], True, False),
        ([True, False], True, True),
    ],
)
def test_maps_list_offers_only_pdf_buttons_that_work(client, finished, show_plain, show_drafts):
    tournament = TournamentFactory(is_public=True)
    stage = _run_stage(tournament)
    for i, is_finished in enumerate(finished):
        RescueMapFactory(
            stage=stage,
            name=f"Map {i}",
            definition=_cms_map_definition(name=f"Map {i}"),
            is_finished=is_finished,
        )
    client.force_login(_member(tournament, TournamentMembership.Role.EDITOR))
    pdf_url = _maps_pdf_url(tournament, stage.league, stage)

    html = client.get(_maps_url(tournament, stage.league, stage)).content.decode()

    assert (f'href="{pdf_url}"' in html) is show_plain
    assert (f'href="{pdf_url}?drafts=1"' in html) is show_drafts
    assert ("Download PDF" in html) is show_plain
    assert ("PDF with drafts" in html) is show_drafts
    # Every button shown must lead to a PDF, never the 404 for "no maps".
    if show_plain:
        assert client.get(pdf_url).status_code == 200
    if show_drafts:
        assert client.get(pdf_url, {"drafts": "1"}).status_code == 200


# ---------------------------------------------------------------------------
# Links to these pages are hidden from people who cannot open them
# ---------------------------------------------------------------------------


def _editor_links(tournament, stage, map_):
    return [
        _maps_url(tournament, stage.league, stage),
        _schedule_url(tournament, stage.league, stage),
        _runs_url(tournament, stage.league, stage),
    ]


@pytest.mark.parametrize("page", ["landing", "stage"])
def test_hub_pages_hide_editor_links_from_visitors(client, page):
    tournament, stage, map_ = _setup()
    url = (
        _landing_url(tournament)
        if page == "landing"
        else _stage_url(tournament, stage.league, stage)
    )

    html = client.get(url).content.decode()
    for link in _editor_links(tournament, stage, map_):
        assert f'href="{link}"' not in html

    client.force_login(UserFactory())
    html = client.get(url).content.decode()
    for link in _editor_links(tournament, stage, map_):
        assert f'href="{link}"' not in html


def test_hub_pages_show_editor_links_to_editors(client):
    tournament, stage, map_ = _setup()
    client.force_login(_member(tournament, TournamentMembership.Role.EDITOR))

    landing = client.get(_landing_url(tournament)).content.decode()
    assert f'href="{_maps_url(tournament, stage.league, stage)}"' in landing
    assert f'href="{_runs_url(tournament, stage.league, stage)}"' in landing

    hub = client.get(_stage_url(tournament, stage.league, stage)).content.decode()
    for link in _editor_links(tournament, stage, map_):
        assert f'href="{link}"' in hub
