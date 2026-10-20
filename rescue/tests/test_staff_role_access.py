"""Rescue pages under the hardcoded staff roles (field builder, map designer, judge)."""

import pytest
from django.urls import reverse

from core.models import League, StaffGrant
from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TeamFactory,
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


def test_field_builder_reads_finished_maps_only(client, stage):
    ready = RescueMapFactory(stage=stage, name="Ready one", is_finished=True)
    draft = RescueMapFactory(stage=stage, name="Secret draft", is_finished=False)
    _login(client, stage, "rescue.field_builder")

    listing = client.get(reverse("rescue:stage_maps", kwargs=_kwargs(stage)))
    assert listing.status_code == 200
    assert "Ready one" in listing.content.decode()
    assert "Secret draft" not in listing.content.decode()

    assert client.get(_editor_url(stage, ready)).status_code == 200
    assert client.get(_editor_url(stage, draft)).status_code == 404
    assert client.post(_editor_url(stage, ready), {}).status_code == 403


def test_map_designer_opens_drafts(client, stage):
    draft = RescueMapFactory(stage=stage, is_finished=False)
    _login(client, stage, "rescue.map_designer")
    assert client.get(_editor_url(stage, draft)).status_code == 200


def test_judge_scores_but_field_builder_does_not(client, stage):
    run = RescueRunFactory(stage=stage)
    url = reverse("rescue:stage_run_edit", kwargs={**_kwargs(stage), "run_pk": run.pk})

    _login(client, stage, "rescue.judge")
    assert client.get(url).status_code == 200

    _login(client, stage, "rescue.field_builder")
    assert client.get(url).status_code == 403


def test_soccer_committee_cannot_open_rescue_maps(client, stage):
    _login(client, stage, "soccer.committee")
    assert client.get(reverse("rescue:stage_maps", kwargs=_kwargs(stage))).status_code == 403


def test_league_committee_cannot_change_documents_of_another_league(client, stage):
    tournament = stage.league.tournament
    other = LeagueFactory(tournament=tournament, abbrev="RM", league_type=League.Type.RESCUE)
    foreign_team = TeamFactory(league=other)
    user = UserFactory()
    StaffGrant.objects.create(
        user=user, tournament=tournament, role="rescue.committee", league=stage.league
    )
    client.force_login(user)
    url = reverse("rescue:document_config_teams", kwargs={"slug": tournament.slug})

    listing = client.get(url)
    assert listing.status_code == 200
    assert foreign_team.name not in listing.content.decode()
    assert client.post(url, {"team_pk": foreign_team.pk}).status_code == 403


def test_judge_has_no_map_or_field_pages(client, stage):
    RescueMapFactory(stage=stage, is_finished=True)
    _login(client, stage, "rescue.judge")
    slug = stage.league.tournament.slug

    assert client.get(reverse("rescue:stage_maps", kwargs=_kwargs(stage))).status_code == 403
    assert client.get(reverse("rescue:fields", kwargs={"slug": slug})).status_code == 403
    assert client.get(reverse("rescue:stage_runs", kwargs=_kwargs(stage))).status_code == 200


def test_stage_map_count_hides_drafts_from_field_builders(client, stage):
    RescueMapFactory(stage=stage, is_finished=True)
    RescueMapFactory(stage=stage, is_finished=False)
    _login(client, stage, "rescue.field_builder")
    response = client.get(reverse("rescue:stage", kwargs=_kwargs(stage)))
    assert response.context["map_count"] == 1
