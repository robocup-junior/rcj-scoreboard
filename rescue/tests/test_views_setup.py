"""Rescue setup pages: landing, rounds and fields, stage hub and stage create."""

import pytest
from django.urls import reverse

from core.models import Field, League, Stage, TournamentMembership
from core.tests.factories import LeagueFactory, StageFactory, TournamentFactory
from rescue.constants import RESCUE_APP_LABEL, RESCUE_STAGE_TYPE_LINE, RESCUE_STAGE_TYPE_MAZE
from rescue.models import RescueRound, RescueRun
from rescue.tests.factories import RescueFieldFactory, RescueRoundFactory, RescueRunFactory
from rescue.tests.views_helpers import (
    _error_messages,
    _landing_url,
    _maps_url,
    _member,
    _rescue_league,
    _run_stage,
    _runs_url,
    _schedule_url,
    _staff,
    _stage_create_url,
    _stage_url,
)

pytestmark = pytest.mark.django_db


def _rounds_url(tournament):
    return reverse("rescue:rounds", kwargs={"slug": tournament.slug})


def _fields_url(tournament):
    return reverse("tournament:locations", kwargs={"slug": tournament.slug})


# ---------------------------------------------------------------------------
# Landing dashboard
# ---------------------------------------------------------------------------


def test_landing_lists_the_leagues_with_their_stage_pages(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament, abbrev="LIN", name="Line")
    stage = StageFactory(
        league=league, league_app=RESCUE_APP_LABEL, stage_type=RESCUE_STAGE_TYPE_LINE
    )
    client.force_login(_staff(tournament, "rescue.committee"))

    resp = client.get(_landing_url(tournament))

    assert resp.status_code == 200
    assert "LIN" in resp.content.decode()
    stage_page = reverse(
        "rescue:stage", kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk}
    )
    assert stage_page.encode() in resp.content


@pytest.mark.parametrize("host", [True, False], ids=["host", "visitor"])
def test_landing_offers_new_league_to_league_managers_only(client, host):
    tournament = TournamentFactory(is_public=True)
    if host:
        client.force_login(_member(tournament, TournamentMembership.Role.HOST))
    create = reverse("tournament:league_create", kwargs={"slug": tournament.slug})
    assert (create in client.get(_landing_url(tournament)).content.decode()) is host


# ---------------------------------------------------------------------------
# Rounds / Fields CRUD (tournament-scoped)
# ---------------------------------------------------------------------------


def test_host_can_add_and_delete_round(client):
    tournament = TournamentFactory(is_public=False)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(_rounds_url(tournament), {"name": "R1"})
    assert resp.status_code in (302, 303)
    round_ = RescueRound.objects.get(tournament=tournament, name="R1")

    resp = client.post(
        reverse("rescue:round_delete", kwargs={"slug": tournament.slug, "pk": round_.pk})
    )
    assert resp.status_code in (302, 303)
    assert not RescueRound.objects.filter(pk=round_.pk).exists()


def test_round_name_unique_per_tournament_surfaces_form_error(client):
    tournament = TournamentFactory(is_public=False)
    RescueRoundFactory(tournament=tournament, name="R1")
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(_rounds_url(tournament), {"name": "R1"})
    assert resp.status_code == 400
    assert RescueRound.objects.filter(tournament=tournament, name="R1").count() == 1


def test_host_can_add_and_delete_field(client):
    tournament = TournamentFactory(is_public=False)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        reverse("tournament:locations_add", kwargs={"slug": tournament.slug}),
        {"group": "rescue", "table_type": "line", "prefix": "F", "count": "1"},
    )
    assert resp.status_code in (302, 303)
    field = Field.objects.get(tournament=tournament, name="F 1", group="rescue")

    resp = client.post(_fields_url(tournament), {"action": "delete", "pk": field.pk})
    assert resp.status_code in (302, 303)
    assert not Field.objects.filter(pk=field.pk).exists()


def test_rounds_and_fields_shared_across_leagues(client):
    """A round/field created once is visible from every league's schedule
    generator in the same tournament (source CMS parity)."""
    tournament = TournamentFactory(is_public=False)
    RescueRoundFactory(tournament=tournament, name="R1")
    RescueFieldFactory(tournament=tournament, name="F1")
    line_stage = _run_stage(
        tournament, RESCUE_STAGE_TYPE_LINE, league=_rescue_league(tournament, abbrev="LIN")
    )
    maze_stage = _run_stage(
        tournament, RESCUE_STAGE_TYPE_MAZE, league=_rescue_league(tournament, abbrev="MAZ")
    )
    client.force_login(_staff(tournament, "rescue.committee"))

    for stage, league in [(line_stage, line_stage.league), (maze_stage, maze_stage.league)]:
        resp = client.get(_schedule_url(tournament, league, stage))
        html = resp.content.decode()
        assert "R1" in html
        assert "F1" in html


# ---------------------------------------------------------------------------
# Stage hub
# ---------------------------------------------------------------------------


def test_stage_hub_links_to_maps_schedule_runs(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    client.force_login(_staff(tournament, "rescue.committee"))

    resp = client.get(_stage_url(tournament, stage.league, stage))
    html = resp.content.decode()
    assert resp.status_code == 200
    assert _maps_url(tournament, stage.league, stage).encode() in resp.content
    assert _schedule_url(tournament, stage.league, stage).encode() in resp.content
    assert _runs_url(tournament, stage.league, stage).encode() in resp.content
    assert "Run monitor" not in html  # old cluttered-list copy must be gone


def test_stage_hub_non_run_stage_has_no_maps_schedule_runs_links(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    stage = StageFactory(
        league=league, league_app=RESCUE_APP_LABEL, stage_type="technical_challenge"
    )
    client.force_login(_staff(tournament, "rescue.committee"))

    resp = client.get(_stage_url(tournament, league, stage))
    assert resp.status_code == 200
    assert _maps_url(tournament, league, stage).encode() not in resp.content


# ---------------------------------------------------------------------------
# Pre-existing shell tests (stage create, sidebar/league-detail routing)
# ---------------------------------------------------------------------------


def test_rescue_stage_create_host_posts_rescue_stage_and_redirects_to_it(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament)
    StageFactory(league=league, order=2)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        _stage_create_url(tournament, league),
        {"name": "Line run", "stage_type": RESCUE_STAGE_TYPE_LINE},
    )
    assert resp.status_code in (302, 303)
    stage = Stage.objects.get(league=league, name="Line run")
    assert stage.league_app == RESCUE_APP_LABEL
    assert stage.order == 3


def test_rescue_stage_create_404s_for_soccer_league_without_creating(client):
    tournament = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=tournament, league_type=League.Type.SOCCER)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        _stage_create_url(tournament, league),
        {"name": "Line run", "stage_type": RESCUE_STAGE_TYPE_LINE},
    )
    assert resp.status_code == 404
    assert league.stages.count() == 0


def test_sidebar_routes_rescue_stage_to_rescue_and_exposes_rescue_landing(client):
    tournament = TournamentFactory(is_public=False)
    league = _rescue_league(tournament, abbrev="RSC")
    rescue_stage = StageFactory(
        league=league,
        name="Line run",
        league_app=RESCUE_APP_LABEL,
        stage_type="line",
    )
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    dashboard_url = reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
    response = client.get(dashboard_url)
    html = response.content.decode()
    rescue_stage_url = _stage_url(tournament, league, rescue_stage)
    soccer_progress_url = reverse(
        "soccer:stage_progress",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": rescue_stage.pk},
    )

    assert response.status_code == 200
    assert f'href="{_landing_url(tournament)}"' in html
    assert f'href="{rescue_stage_url}"' in html
    assert "Line run" in html
    assert soccer_progress_url not in html


# ---------------------------------------------------------------------------
# Delete guards and schedule name validation
# ---------------------------------------------------------------------------


def test_round_and_field_delete_refused_when_pending_run_references_them(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    round_ = RescueRoundFactory(tournament=tournament)
    field = RescueFieldFactory(tournament=tournament)
    RescueRunFactory(stage=stage, round=round_, field=field, status=RescueRun.Status.PENDING)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        reverse("rescue:round_delete", kwargs={"slug": tournament.slug, "pk": round_.pk})
    )
    assert resp.status_code in (302, 303)
    assert _error_messages(resp)
    assert RescueRound.objects.filter(pk=round_.pk).exists()

    resp = client.post(_fields_url(tournament), {"action": "delete", "pk": field.pk})
    assert resp.status_code in (302, 303)
    assert _error_messages(resp)
    assert Field.objects.filter(pk=field.pk).exists()
