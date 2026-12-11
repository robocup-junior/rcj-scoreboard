"""Rescue pages under the hardcoded staff roles (committee, judge, reviewer)."""

import pytest
from django.urls import reverse

from core.models import League
from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TournamentFactory,
    UserFactory,
)
from rescue.constants import RESCUE_APP_LABEL, RESCUE_STAGE_TYPE_LINE
from tests.helpers import give_permission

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
    give_permission(user, stage.league.tournament, role)
    client.force_login(user)


def _kwargs(stage):
    return {"slug": stage.league.tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk}


def _editor_url(stage, map_):
    return reverse("rescue:stage_map_editor", kwargs={**_kwargs(stage), "map_pk": map_.pk})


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
        ("tournament:stage_regenerate_round", "get"),
        ("tournament:stage_regenerate_round", "post"),
    ],
)
def test_soccer_only_stage_pages_404_on_rescue_stage(client, stage, url_name, method):
    _login(client, stage, "rescue.committee")
    response = getattr(client, method)(reverse(url_name, kwargs=_kwargs(stage)))
    assert response.status_code == 404
