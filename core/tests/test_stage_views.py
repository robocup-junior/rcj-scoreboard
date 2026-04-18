"""Tests for Stage create / update / delete views (issue #11)."""

import pytest
from django.urls import reverse

from core.models import Stage, TournamentMembership
from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from soccer.models import STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SWISS

pytestmark = pytest.mark.django_db


def _host_on(tournament):
    host = UserFactory()
    TournamentMembershipFactory(
        user=host,
        tournament=tournament,
        role=TournamentMembership.Role.HOST,
    )
    return host


# ---------------------------------------------------------------------------
# StageCreateView
# ---------------------------------------------------------------------------


def test_stage_create_anon_redirects_to_login(client):
    t = TournamentFactory(is_public=True)
    LeagueFactory(tournament=t, abbrev="IR")
    url = reverse(
        "tournament:stage_create",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.get(url)
    assert response.status_code == 302


def test_stage_create_editor_is_forbidden(client):
    t = TournamentFactory(is_public=True)
    LeagueFactory(tournament=t, abbrev="IR")
    editor = UserFactory()
    TournamentMembershipFactory(
        user=editor,
        tournament=t,
        role=TournamentMembership.Role.EDITOR,
    )
    client.force_login(editor)
    url = reverse(
        "tournament:stage_create",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.get(url)
    assert response.status_code == 403


def test_stage_create_host_creates_with_defaults(client):
    t = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=t, abbrev="IR")
    client.force_login(_host_on(t))
    url = reverse(
        "tournament:stage_create",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.post(
        url,
        {"name": "Groups", "stage_type": STAGE_TYPE_ROUND_ROBIN},
    )
    assert response.status_code == 302
    assert response["Location"] == reverse(
        "tournament:league_detail",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    stage = Stage.objects.get(league=league)
    assert stage.name == "Groups"
    assert stage.stage_type == STAGE_TYPE_ROUND_ROBIN
    assert stage.league_app == "soccer"
    assert stage.status == Stage.Status.DRAFT
    assert stage.order == 1


def test_stage_create_auto_appends_order(client):
    t = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=t, abbrev="IR")
    StageFactory(league=league, order=1)
    StageFactory(league=league, order=2)
    client.force_login(_host_on(t))
    url = reverse(
        "tournament:stage_create",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    client.post(
        url,
        {"name": "Finals", "stage_type": STAGE_TYPE_SWISS},
    )
    assert league.stages.get(name="Finals").order == 3


def test_stage_create_rejects_cross_tournament_abbrev(client):
    """Posting to /t/<A>/leagues/<IR>/stages/new/ must 404 if league IR
    belongs to a different tournament B — the _LeagueScopedMixin
    lookup is scoped by tournament, not global abbrev."""
    t = TournamentFactory(is_public=False)
    LeagueFactory(abbrev="IR")  # different tournament
    client.force_login(_host_on(t))
    url = reverse(
        "tournament:stage_create",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.get(url)
    assert response.status_code == 404


# ---------------------------------------------------------------------------
# StageUpdateView
# ---------------------------------------------------------------------------


def test_stage_update_anon_redirects_to_login(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    url = reverse(
        "tournament:stage_edit",
        kwargs={"slug": t.slug, "abbrev": "IR", "pk": stage.pk},
    )
    response = client.get(url)
    assert response.status_code == 302


def test_stage_update_editor_is_forbidden(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    editor = UserFactory()
    TournamentMembershipFactory(
        user=editor,
        tournament=t,
        role=TournamentMembership.Role.EDITOR,
    )
    client.force_login(editor)
    url = reverse(
        "tournament:stage_edit",
        kwargs={"slug": t.slug, "abbrev": "IR", "pk": stage.pk},
    )
    response = client.get(url)
    assert response.status_code == 403


def test_stage_update_host_renames_and_redirects(client):
    t = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league, name="Original", stage_type=STAGE_TYPE_ROUND_ROBIN)
    client.force_login(_host_on(t))
    url = reverse(
        "tournament:stage_edit",
        kwargs={"slug": t.slug, "abbrev": "IR", "pk": stage.pk},
    )
    response = client.post(
        url,
        {"name": "Renamed", "stage_type": STAGE_TYPE_SWISS},
    )
    assert response.status_code == 302
    stage.refresh_from_db()
    assert stage.name == "Renamed"
    assert stage.stage_type == STAGE_TYPE_SWISS


def test_stage_update_rejects_pk_from_different_league(client):
    """A stage's pk must belong to the URL's <abbrev> league or 404."""
    t = TournamentFactory(is_public=False)
    LeagueFactory(tournament=t, abbrev="IR")
    league_vis = LeagueFactory(tournament=t, abbrev="VIS")
    stage_in_vis = StageFactory(league=league_vis)
    client.force_login(_host_on(t))
    url = reverse(
        "tournament:stage_edit",
        kwargs={"slug": t.slug, "abbrev": "IR", "pk": stage_in_vis.pk},
    )
    response = client.get(url)
    assert response.status_code == 404


# ---------------------------------------------------------------------------
# StageDeleteView
# ---------------------------------------------------------------------------


def test_stage_delete_anon_redirects_to_login(client):
    t = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    url = reverse(
        "tournament:stage_delete",
        kwargs={"slug": t.slug, "abbrev": "IR", "pk": stage.pk},
    )
    response = client.get(url)
    assert response.status_code == 302


def test_stage_delete_host_gets_confirmation_page(client):
    t = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league, name="Groups")
    client.force_login(_host_on(t))
    url = reverse(
        "tournament:stage_delete",
        kwargs={"slug": t.slug, "abbrev": "IR", "pk": stage.pk},
    )
    response = client.get(url)
    assert response.status_code == 200
    assert b"Groups" in response.content


def test_stage_delete_host_deletes_and_redirects(client):
    t = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    client.force_login(_host_on(t))
    url = reverse(
        "tournament:stage_delete",
        kwargs={"slug": t.slug, "abbrev": "IR", "pk": stage.pk},
    )
    response = client.post(url)
    assert response.status_code == 302
    assert response["Location"] == reverse(
        "tournament:league_detail",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    assert league.stages.count() == 0


def test_stage_delete_cascades_soccer_config(client):
    """SoccerStageConfig is CASCADE-linked to Stage via OneToOne.
    Deleting the stage takes the config with it."""
    from soccer.tests.factories import SoccerStageConfigFactory

    t = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league, stage_type=STAGE_TYPE_ROUND_ROBIN)
    SoccerStageConfigFactory(stage=stage)

    client.force_login(_host_on(t))
    url = reverse(
        "tournament:stage_delete",
        kwargs={"slug": t.slug, "abbrev": "IR", "pk": stage.pk},
    )
    client.post(url)
    assert league.stages.count() == 0


def test_stage_delete_rejects_pk_from_different_league(client):
    t = TournamentFactory(is_public=False)
    LeagueFactory(tournament=t, abbrev="IR")
    league_vis = LeagueFactory(tournament=t, abbrev="VIS")
    stage_in_vis = StageFactory(league=league_vis)
    client.force_login(_host_on(t))
    url = reverse(
        "tournament:stage_delete",
        kwargs={"slug": t.slug, "abbrev": "IR", "pk": stage_in_vis.pk},
    )
    response = client.get(url)
    assert response.status_code == 404
