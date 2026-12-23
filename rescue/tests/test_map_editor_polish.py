"""Regression tests for the map editor's "Save As" (cross-tournament
duplicate) and PDF scoresheet export -- migration plan's Map Editor
Polish slice. Companion to rescue/tests/test_views_maps.py's map editor
coverage; reuses rescue/tests/views_helpers.py rather than duplicating
them.
"""

import pypdfium2 as pdfium
import pytest
from django.urls import reverse

from core.models import Stage, TournamentMembership
from core.tests.factories import (
    RegionAdminFactory,
    TournamentFactory,
    TournamentMembershipFactory,
)
from rescue.constants import RESCUE_STAGE_TYPE_MAZE
from rescue.models import RescueMap, RescueRun
from rescue.tests.factories import RescueMapFactory, RescueRunFactory
from rescue.tests.views_helpers import (
    _line_map_document,
    _map_editor_url,
    _member,
    _rescue_league,
    _run_stage,
    _staff,
)
from tests.world import module_world

pytestmark = pytest.mark.django_db


def build_world():
    """A tournament with two Line stages of one league, a Maze stage of another, and a host of it;
    a second tournament with a Line stage; and a committee member of the first."""
    source = TournamentFactory(is_public=False)
    line = _run_stage(source)
    return {
        "source": source,
        "line": line,
        "line2": _run_stage(source, league=line.league),
        "maze": _run_stage(
            source, stage_type=RESCUE_STAGE_TYPE_MAZE, league=_rescue_league(source, abbrev="MAZ2")
        ),
        "target": (target := TournamentFactory(is_public=False)),
        "target_stage": _run_stage(target),
        "host": _member(source, TournamentMembership.Role.HOST),
        "committee": _staff(source, "rescue.committee"),
    }


world = module_world(build_world)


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


def test_save_as_copies_into_a_target_stage_of_an_editable_tournament_and_refuses_the_rest(
    client, world
):
    source, line, line2, maze = world["source"], world["line"], world["line2"], world["maze"]
    target, target_stage = world["target"], world["target_stage"]
    map_ = RescueMapFactory(stage=line, definition=_line_map_document(), width=5, length=6)
    user = world["host"]
    client.force_login(user)
    url = _save_as_url(source, line.league, line, map_)

    # a host of the source only, with no membership at all on the target, gets the answer a
    # stage that does not exist gets: the reply does not say which stage ids are taken
    def refusal(target_pk):
        resp = client.post(url, {"name": "Should not land", "target_stage": target_pk}, follow=True)
        return resp.redirect_chain, [str(m) for m in resp.context["messages"]]

    assert (
        refusal(target_stage.pk)
        == refusal(Stage.objects.order_by("-pk").first().pk + 1)
        == (
            [(_map_editor_url(source, line.league, line, map_), 302)],
            ["Choose a target tournament/league/stage."],
        )
    )
    assert not RescueMap.objects.filter(stage=target_stage).exists()

    # a region admin of the target (with no membership there) gets through
    RegionAdminFactory(user=user, region=target.region)
    resp = client.post(url, {"name": "Region admin copy", "target_stage": target_stage.pk})
    assert resp.status_code in (302, 303)
    assert RescueMap.objects.filter(stage=target_stage, name="Region admin copy").exists()

    # so does a host of the target
    TournamentMembershipFactory(user=user, tournament=target, role=TournamentMembership.Role.HOST)
    resp = client.post(url, {"name": "Cross-tournament copy", "target_stage": target_stage.pk})
    assert resp.status_code in (302, 303)
    assert RescueMap.objects.filter(stage=target_stage, name="Cross-tournament copy").exists()

    # within the tournament
    resp = client.post(url, {"name": "Copy of M1", "target_stage": line2.pk})
    assert resp.status_code in (302, 303)
    copy_ = RescueMap.objects.get(stage=line2)
    assert copy_.name == "Copy of M1"
    assert copy_.definition == map_.definition
    assert copy_.pk != map_.pk
    map_.refresh_from_db()  # the source map is untouched
    assert map_.stage_id == line.pk

    # the editor offers the host the stages to save into
    resp = client.get(_map_editor_url(source, line.league, line, map_))
    assert resp.status_code == 200
    assert b"Save As" in resp.content
    assert line2 in resp.context["save_as_stages"]

    # a locked target stage, and a target of another Rescue type, refuse
    locked_map = RescueMapFactory(stage=line2)
    RescueRunFactory(stage=line2, map=locked_map, status=RescueRun.Status.RUNNING)
    resp = client.post(url, {"name": "Should not land", "target_stage": line2.pk})
    assert resp.status_code in (302, 303)
    assert RescueMap.objects.filter(stage=line2).count() == 2  # the copy and the pre-seeded one
    resp = client.post(url, {"name": "Wrong type", "target_stage": maze.pk})
    assert resp.status_code in (302, 303)
    assert not RescueMap.objects.filter(stage=maze).exists()

    # an archived tournament the host also runs is read-only: the editor does not offer its
    # stages, and a copy posted there is refused like any other change to it
    archived = TournamentFactory(is_archived=True)
    archived_stage = _run_stage(archived)
    TournamentMembershipFactory(user=user, tournament=archived, role=TournamentMembership.Role.HOST)
    resp = client.get(_map_editor_url(source, line.league, line, map_))
    assert target_stage in resp.context["save_as_stages"]
    assert archived_stage not in resp.context["save_as_stages"]
    resp = client.post(url, {"name": "Into the archive", "target_stage": archived_stage.pk})
    assert resp.status_code == 423
    assert not RescueMap.objects.filter(stage=archived_stage).exists()


# ---------------------------------------------------------------------------
# PDF scoresheet export
# ---------------------------------------------------------------------------


def _pages(content):
    """``[(width pt, height pt, text)]`` of each page of the PDF bytes."""
    pdf = pdfium.PdfDocument(content)
    return [(*page.get_size(), page.get_textpage().get_text_range()) for page in pdf]


@pytest.mark.sweep
def test_the_maps_pdf_is_one_page_per_map_or_per_ticked_map_in_list_order(client, world):
    tournament, committee = world["source"], world["committee"]
    stage = _run_stage(tournament, league=world["line"].league)
    client.force_login(committee)
    url = _maps_pdf_url(tournament, stage.league, stage)

    resp = client.get(url)
    # No maps to export -- either a clean 404 or a 200 with zero pages is
    # acceptable; a 500 is not.
    assert resp.status_code in (200, 404)
    if resp.status_code == 200:
        assert resp["Content-Type"] == "application/pdf"

    RescueMapFactory(stage=stage, name="Map A", definition=_line_map_document(), is_finished=True)
    RescueMapFactory(
        stage=stage, name="Map B", definition=_line_map_document(name="Map B"), is_finished=True
    )
    resp = client.get(url)
    assert resp.status_code == 200
    assert resp["Content-Type"] == "application/pdf"
    pages = _pages(resp.content)
    assert [text.split("\r\n")[0] for _w, _h, text in pages] == ["Map A", "Map B"]
    for width, height, text in pages:
        assert sorted((round(width), round(height))) == [595, 842]  # A4, either way up
        assert "Scale 1:" in text and "Page" in text and "on the field" in text

    made = {
        name: RescueMapFactory(
            stage=stage, name=name, definition=_line_map_document(name=name), is_finished=False
        )
        for name in ("Map 10", "Map 2", "Map 3")
    }
    resp = client.get(url, {"maps": [made["Map 10"].pk, made["Map 2"].pk], "paper": "a3"})
    pages = _pages(resp.content)
    # the list's natural order, drafts included once ticked, on the paper asked for
    assert [text.split("\r\n")[0] for _w, _h, text in pages] == ["Map 2", "Map 10"]
    assert all(sorted((round(w), round(h))) == [842, 1191] for w, h, _t in pages)
    assert "Draft" in pages[0][2]
    assert client.get(url, {"maps": [made["Map 3"].pk], "paper": "a5"}).status_code == 404

    stage.name = 'Final "Day" 2'  # a quoted stage name stays intact in the file name
    stage.save(update_fields=["name"])
    resp = client.get(url)
    assert resp.status_code == 200
    assert resp["Content-Disposition"] == (
        f'attachment; filename="{stage.league.abbrev}-Final \\"Day\\" 2-maps.pdf"'
    )
