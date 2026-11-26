"""Rescue pages under the hardcoded staff roles (committee, judge, reviewer)."""

import pytest
from django.urls import reverse

from core.models import League, StaffGrant
from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TournamentFactory,
    UserFactory,
)
from rescue.constants import RESCUE_APP_LABEL, RESCUE_STAGE_TYPE_LINE
from rescue.tests.factories import RescueMapFactory, RescueRunFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def stage():
    tournament = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=tournament, abbrev="RL", league_type=League.Type.RESCUE)
    return StageFactory(
        league=league, league_app=RESCUE_APP_LABEL, stage_type=RESCUE_STAGE_TYPE_LINE
    )


def _login(client, stage, role):
    user = UserFactory()
    StaffGrant.objects.create(user=user, tournament=stage.league.tournament, role=role)
    client.force_login(user)


def _kwargs(stage):
    return {"slug": stage.league.tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk}


def _editor_url(stage, map_):
    return reverse("rescue:stage_map_editor", kwargs={**_kwargs(stage), "map_pk": map_.pk})


def test_committee_opens_maps_and_runs(client, stage):
    map_ = RescueMapFactory(stage=stage, name="Ready one", is_finished=True)
    run = RescueRunFactory(stage=stage)
    _login(client, stage, "rescue.committee")

    listing = client.get(reverse("rescue:stage_maps", kwargs=_kwargs(stage)))
    assert "Ready one" in listing.content.decode()
    assert client.get(_editor_url(stage, map_)).status_code == 200
    edit = reverse("rescue:stage_run_edit", kwargs={**_kwargs(stage), "run_pk": run.pk})
    assert client.get(edit).status_code == 200


def test_soccer_committee_cannot_open_rescue_maps(client, stage):
    _login(client, stage, "soccer.committee")
    assert client.get(reverse("rescue:stage_maps", kwargs=_kwargs(stage))).status_code == 403


def test_judge_has_no_rescue_pages(client, stage):
    run = RescueRunFactory(stage=stage)
    _login(client, stage, "rescue.judge")
    kwargs = _kwargs(stage)
    run_kwargs = {**kwargs, "run_pk": run.pk}

    urls = [
        reverse("rescue:stage_maps", kwargs=kwargs),
        reverse("tournament:locations", kwargs={"slug": stage.league.tournament.slug}),
        reverse("rescue:stage_runs", kwargs=kwargs),
        reverse("rescue:stage_schedule", kwargs=kwargs),
        reverse("rescue:stage_run_edit", kwargs=run_kwargs),
        *(
            reverse(f"rescue:stage_run_judge_{kind}", kwargs=run_kwargs)
            for kind in ("line", "maze", "simulation")
        ),
    ]
    for url in urls:
        assert client.get(url).status_code == 403, url


@pytest.mark.parametrize(
    ("url_name", "method"),
    [
        ("soccer:stage_progress", "get"),
        ("soccer:advance_preview", "get"),
        ("soccer:advance_confirm", "post"),
        ("soccer:advance_seeding", "get"),
        ("soccer:advance_pairings", "get"),
        ("soccer:advance_generate", "get"),
        ("soccer:advance_placement", "get"),
        ("soccer:advance_teams", "post"),
        ("tournament:stage_next_round", "get"),
        ("tournament:stage_next_round", "post"),
        ("tournament:stage_next_round_confirm", "get"),
    ],
)
def test_soccer_only_stage_pages_404_on_rescue_stage(client, stage, url_name, method):
    _login(client, stage, "rescue.committee")
    response = getattr(client, method)(reverse(url_name, kwargs=_kwargs(stage)))
    assert response.status_code == 404
