"""Regression tests for the map editor's "Save As" (cross-tournament
duplicate) and PDF scoresheet export -- migration plan's Map Editor
Polish slice. Companion to rescue/tests/test_views_maps.py's map editor
coverage; reuses rescue/tests/views_helpers.py rather than duplicating
them.
"""

import pypdfium2 as pdfium
import pytest
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import RegionAdminFactory, TournamentFactory
from rescue.constants import RESCUE_STAGE_TYPE_LINE, RESCUE_STAGE_TYPE_MAZE
from rescue.models import RescueMap, RescueRun
from rescue.tests.factories import RescueMapFactory, RescueRunFactory
from rescue.tests.views_helpers import (
    _cms_map_definition,
    _map_editor_url,
    _member,
    _rescue_league,
    _run_stage,
    _staff,
)

pytestmark = pytest.mark.django_db


def _save_as_url(tournament, league, stage, map_):
    return reverse(
        "rescue:stage_map_save_as",
        kwargs={
            "slug": tournament.slug,
            "abbrev": league.abbrev,
            "pk": stage.pk,
            "map_pk": map_.pk,
        },
    )


def _maps_pdf_url(tournament, league, stage):
    return reverse(
        "rescue:stage_maps_pdf",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )


# ---------------------------------------------------------------------------
# Save As
# ---------------------------------------------------------------------------


def test_save_as_copies_definition_into_target_stage_same_tournament(client):
    tournament = TournamentFactory(is_public=False)
    source_stage = _run_stage(tournament)
    target_stage = _run_stage(tournament, league=source_stage.league)
    definition = _cms_map_definition()
    map_ = RescueMapFactory(stage=source_stage, definition=definition, width=5, length=6)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        _save_as_url(tournament, source_stage.league, source_stage, map_),
        {"name": "Copy of M1", "target_stage": target_stage.pk},
    )
    assert resp.status_code in (302, 303)

    copy_ = RescueMap.objects.get(stage=target_stage)
    assert copy_.name == "Copy of M1"
    assert copy_.definition == map_.definition
    assert copy_.pk != map_.pk
    # Source map is untouched.
    map_.refresh_from_db()
    assert map_.stage_id == source_stage.pk


def test_save_as_copies_across_tournaments_when_caller_can_edit_target(client):
    source_tournament = TournamentFactory(is_public=False)
    target_tournament = TournamentFactory(is_public=False)
    source_stage = _run_stage(source_tournament)
    target_stage = _run_stage(target_tournament)
    map_ = RescueMapFactory(stage=source_stage, definition=_cms_map_definition())

    user = _member(source_tournament, TournamentMembership.Role.HOST)
    from core.tests.factories import TournamentMembershipFactory

    TournamentMembershipFactory(
        user=user, tournament=target_tournament, role=TournamentMembership.Role.HOST
    )
    client.force_login(user)

    resp = client.post(
        _save_as_url(source_tournament, source_stage.league, source_stage, map_),
        {"name": "Cross-tournament copy", "target_stage": target_stage.pk},
    )
    assert resp.status_code in (302, 303)
    assert RescueMap.objects.filter(stage=target_stage, name="Cross-tournament copy").exists()


def test_save_as_lets_target_region_admin_copy_in(client):
    # The 403 message names region admins, so a region admin of the target
    # (with no membership there) must get through.
    source_tournament = TournamentFactory(is_public=False)
    target_tournament = TournamentFactory(is_public=False)
    source_stage = _run_stage(source_tournament)
    target_stage = _run_stage(target_tournament)
    map_ = RescueMapFactory(stage=source_stage, definition=_cms_map_definition())
    user = _member(source_tournament, TournamentMembership.Role.HOST)
    RegionAdminFactory(user=user, region=target_tournament.region)
    client.force_login(user)

    resp = client.post(
        _save_as_url(source_tournament, source_stage.league, source_stage, map_),
        {"name": "Region admin copy", "target_stage": target_stage.pk},
    )
    assert resp.status_code in (302, 303)
    assert RescueMap.objects.filter(stage=target_stage, name="Region admin copy").exists()


def test_save_as_rejects_when_caller_cannot_edit_target_tournament(client):
    source_tournament = TournamentFactory(is_public=False)
    target_tournament = TournamentFactory(is_public=False)
    source_stage = _run_stage(source_tournament)
    target_stage = _run_stage(target_tournament)
    map_ = RescueMapFactory(stage=source_stage, definition=_cms_map_definition())
    # Host on the source only -- no membership at all on the target.
    client.force_login(_member(source_tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        _save_as_url(source_tournament, source_stage.league, source_stage, map_),
        {"name": "Should not land", "target_stage": target_stage.pk},
    )
    assert resp.status_code == 403
    body = resp.content.decode()
    assert (
        "Only hosts of the target tournament, its region admins and site admins can save maps there."
    ) in body
    assert not RescueMap.objects.filter(stage=target_stage).exists()


def test_save_as_rejects_locked_target_stage(client):
    tournament = TournamentFactory(is_public=False)
    source_stage = _run_stage(tournament)
    target_stage = _run_stage(tournament, league=source_stage.league)
    map_ = RescueMapFactory(stage=source_stage, definition=_cms_map_definition())
    locked_map = RescueMapFactory(stage=target_stage)
    RescueRunFactory(stage=target_stage, map=locked_map, status=RescueRun.Status.RUNNING)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        _save_as_url(tournament, source_stage.league, source_stage, map_),
        {"name": "Should not land", "target_stage": target_stage.pk},
    )
    assert resp.status_code in (302, 303)
    assert RescueMap.objects.filter(stage=target_stage).count() == 1  # only the pre-seeded one


def test_save_as_rejects_mismatched_rescue_type(client):
    tournament = TournamentFactory(is_public=False)
    line_stage = _run_stage(tournament, stage_type=RESCUE_STAGE_TYPE_LINE)
    maze_league = _rescue_league(tournament, abbrev="MAZ2")
    maze_stage = _run_stage(tournament, stage_type=RESCUE_STAGE_TYPE_MAZE, league=maze_league)
    map_ = RescueMapFactory(stage=line_stage, definition=_cms_map_definition())
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        _save_as_url(tournament, line_stage.league, line_stage, map_),
        {"name": "Wrong type", "target_stage": maze_stage.pk},
    )
    assert resp.status_code in (302, 303)
    assert not RescueMap.objects.filter(stage=maze_stage).exists()


def test_map_editor_context_exposes_save_as_stages_for_host(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    other_stage = _run_stage(tournament, league=stage.league)
    map_ = RescueMapFactory(stage=stage, definition=_cms_map_definition())
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.get(_map_editor_url(tournament, stage.league, stage, map_))
    assert resp.status_code == 200
    assert b"Save As" in resp.content
    assert other_stage in resp.context["save_as_stages"]


# ---------------------------------------------------------------------------
# PDF scoresheet export
# ---------------------------------------------------------------------------


def _pages(content):
    """``[(width pt, height pt, text)]`` of each page of the PDF bytes."""
    pdf = pdfium.PdfDocument(content)
    return [(*page.get_size(), page.get_textpage().get_text_range()) for page in pdf]


def test_maps_pdf_export_returns_one_a4_page_per_map(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    RescueMapFactory(stage=stage, name="Map A", definition=_cms_map_definition(), is_finished=True)
    RescueMapFactory(
        stage=stage, name="Map B", definition=_cms_map_definition(name="Map B"), is_finished=True
    )
    client.force_login(_staff(tournament, "rescue.committee"))

    resp = client.get(_maps_pdf_url(tournament, stage.league, stage))
    assert resp.status_code == 200
    assert resp["Content-Type"] == "application/pdf"
    pages = _pages(resp.content)
    assert [text.split("\r\n")[0] for _w, _h, text in pages] == ["Map A", "Map B"]
    for width, height, text in pages:
        assert sorted((round(width), round(height))) == [595, 842]  # A4, either way up
        assert "Scale 1:" in text and "Page" in text and "on the field" in text


def test_maps_pdf_of_a_selection_holds_exactly_the_ticked_maps_in_list_order(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    made = {
        name: RescueMapFactory(
            stage=stage, name=name, definition=_cms_map_definition(name=name), is_finished=False
        )
        for name in ("Map 10", "Map 2", "Map 3")
    }
    client.force_login(_staff(tournament, "rescue.committee"))

    url = _maps_pdf_url(tournament, stage.league, stage)
    resp = client.get(url, {"maps": [made["Map 10"].pk, made["Map 2"].pk], "paper": "a3"})
    pages = _pages(resp.content)
    # the list's natural order, drafts included once ticked, on the paper asked for
    assert [text.split("\r\n")[0] for _w, _h, text in pages] == ["Map 2", "Map 10"]
    assert all(sorted((round(w), round(h))) == [842, 1191] for w, h, _t in pages)
    assert "Draft" in pages[0][2]
    assert client.get(url, {"maps": [made["Map 3"].pk], "paper": "a5"}).status_code == 404


def test_maps_pdf_export_filename_keeps_a_quoted_stage_name_intact(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    stage.name = 'Final "Day" 2'
    stage.save(update_fields=["name"])
    RescueMapFactory(stage=stage, name="Map A", definition=_cms_map_definition(), is_finished=True)
    client.force_login(_staff(tournament, "rescue.committee"))

    resp = client.get(_maps_pdf_url(tournament, stage.league, stage))
    assert resp.status_code == 200
    assert resp["Content-Disposition"] == (
        f'attachment; filename="{stage.league.abbrev}-Final \\"Day\\" 2-maps.pdf"'
    )


def test_maps_pdf_export_empty_stage_returns_404_or_empty(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    client.force_login(_staff(tournament, "rescue.committee"))

    resp = client.get(_maps_pdf_url(tournament, stage.league, stage))
    # No maps to export -- either a clean 404 or a 200 with zero pages is
    # acceptable; a 500 is not.
    assert resp.status_code in (200, 404)
    if resp.status_code == 200:
        assert resp["Content-Type"] == "application/pdf"
