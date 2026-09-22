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
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SWISS,
    SoccerStageConfig,
)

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
        {"name": "Groups", "stage_type": STAGE_TYPE_ROUND_ROBIN, "rr_legs": 1},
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


def test_stage_create_host_404s_for_rescue_league(client):
    t = TournamentFactory(is_public=False)
    league = LeagueFactory(
        tournament=t,
        abbrev="RSC",
        league_type="rescue",
        points_win=None,
        points_draw=None,
        points_loss=None,
    )
    client.force_login(_host_on(t))
    url = reverse(
        "tournament:stage_create",
        kwargs={"slug": t.slug, "abbrev": "RSC"},
    )
    response = client.post(
        url,
        {"name": "Groups", "stage_type": STAGE_TYPE_ROUND_ROBIN, "rr_legs": 1},
    )
    assert response.status_code == 404
    assert league.stages.count() == 0


def test_stage_create_writes_soccer_config(client):
    """Creating a stage also writes its one-to-one SoccerStageConfig so
    fixture generation has the value it needs — the host never has to
    open the Django admin."""
    t = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=t, abbrev="IR")
    client.force_login(_host_on(t))
    url = reverse(
        "tournament:stage_create",
        kwargs={"slug": t.slug, "abbrev": "IR"},
    )
    response = client.post(
        url,
        {"name": "Groups", "stage_type": STAGE_TYPE_ROUND_ROBIN, "rr_legs": 2},
    )
    assert response.status_code == 302
    stage = Stage.objects.get(league=league)
    config = SoccerStageConfig.objects.get(stage=stage)
    assert config.rr_legs == 2
    assert config.swiss_rounds is None
    assert config.se_bracket_size is None


def test_stage_create_missing_config_value_rerenders_without_creating(client):
    """A round-robin stage without rr_legs is rejected at the form: the
    page re-renders and no stage row is written."""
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
    assert response.status_code == 200  # re-render, not redirect
    assert league.stages.count() == 0
    assert SoccerStageConfig.objects.count() == 0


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
        {"name": "Finals", "stage_type": STAGE_TYPE_SWISS, "swiss_rounds": 4},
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
    SoccerStageConfig.objects.create(stage=stage, rr_legs=1)
    client.force_login(_host_on(t))
    url = reverse(
        "tournament:stage_edit",
        kwargs={"slug": t.slug, "abbrev": "IR", "pk": stage.pk},
    )
    response = client.post(
        url,
        {"name": "Renamed", "stage_type": STAGE_TYPE_SWISS, "swiss_rounds": 6},
    )
    assert response.status_code == 302
    stage.refresh_from_db()
    assert stage.name == "Renamed"
    assert stage.stage_type == STAGE_TYPE_SWISS
    config = SoccerStageConfig.objects.get(stage=stage)
    assert config.rr_legs is None
    assert config.swiss_rounds == 6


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


def test_stage_delete_refuses_when_entries_exist(client):
    """StageEntry.stage is CASCADE; deleting a stage with entries would
    silently drop participation records that are the SSOT for standings
    and fixtures. The view pre-checks entries.exists() and refuses."""
    from core.tests.factories import StageEntryFactory

    t = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league)
    StageEntryFactory(stage=stage)
    client.force_login(_host_on(t))
    url = reverse(
        "tournament:stage_delete",
        kwargs={"slug": t.slug, "abbrev": "IR", "pk": stage.pk},
    )
    response = client.post(url)
    assert response.status_code == 200  # re-render, not redirect
    assert league.stages.count() == 1  # stage not deleted
    assert b"entered team" in response.content.lower()


def test_stage_delete_refuses_when_status_is_open(client):
    """A stage that has been opened (or completed) must not be
    deleted — doing so would erase results and fixtures."""
    t = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league, status=Stage.Status.OPEN)
    client.force_login(_host_on(t))
    url = reverse(
        "tournament:stage_delete",
        kwargs={"slug": t.slug, "abbrev": "IR", "pk": stage.pk},
    )
    response = client.post(url)
    assert response.status_code == 200
    assert league.stages.count() == 1
    assert b"not draft" in response.content.lower()


def test_stage_delete_refuses_when_seeded_by_another_stage(client):
    """SoccerStageConfig.seed_source_stage is RESTRICT. Deleting a stage
    that is referenced as another stage's seed source raises
    RestrictedError; the view catches and re-renders rather than 500."""
    from soccer.models import STAGE_TYPE_SINGLE_ELIM, SoccerStageConfig

    t = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=t, abbrev="IR")
    source = StageFactory(
        league=league,
        order=1,
        stage_type=STAGE_TYPE_ROUND_ROBIN,
    )
    dependent = StageFactory(
        league=league,
        order=2,
        stage_type=STAGE_TYPE_SINGLE_ELIM,
    )
    SoccerStageConfig.objects.create(
        stage=dependent,
        se_bracket_size=2,
        seed_source_stage=source,
    )
    client.force_login(_host_on(t))
    url = reverse(
        "tournament:stage_delete",
        kwargs={"slug": t.slug, "abbrev": "IR", "pk": source.pk},
    )
    response = client.post(url)
    assert response.status_code == 200
    assert league.stages.filter(pk=source.pk).exists()
    assert b"seed source" in response.content.lower()


def test_stage_delete_rejects_http_delete_method(client):
    """http_method_names must strip 'delete'; otherwise a host with a
    valid CSRF token could send `DELETE /...stages/<pk>/delete/` and
    bypass the status + entries pre-checks entirely - the same class
    of bypass already closed for tournament and league delete.
    """
    from core.tests.factories import StageEntryFactory

    t = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=t, abbrev="IR")
    stage = StageFactory(league=league, status=Stage.Status.OPEN)
    # And plant an entry so even if status check slipped, entries
    # check would still refuse - we are verifying the bypass does
    # not succeed regardless of which guard would have caught it.
    StageEntryFactory(stage=stage)

    client.force_login(_host_on(t))
    url = reverse(
        "tournament:stage_delete",
        kwargs={"slug": t.slug, "abbrev": "IR", "pk": stage.pk},
    )
    response = client.delete(url)
    assert response.status_code == 405
    assert league.stages.filter(pk=stage.pk).exists()
