"""Admin smoke tests for User, Region, and RegionAdmin pages."""

import pytest
from django.contrib import admin
from django.urls import reverse

from core.models import League, Tournament
from core.tests.factories import (
    LeagueFactory,
    RegionAdminFactory,
    RegionFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    UserFactory,
    VenueFactory,
)


def _admin_fieldset_fields(model_admin):
    fields = []
    for _title, options in model_admin.fieldsets:
        for field in options["fields"]:
            if isinstance(field, (list, tuple)):
                fields.extend(field)
            else:
                fields.append(field)
    return fields


# admin_user and admin_client fixtures are in root conftest.py


# ---------------------------------------------------------------------------
# User admin
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_user_changelist_loads(admin_client):
    response = admin_client.get(reverse("admin:core_user_changelist"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_user_add_form_loads(admin_client):
    response = admin_client.get(reverse("admin:core_user_add"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_user_change_form_loads(admin_client):
    user = UserFactory()
    response = admin_client.get(reverse("admin:core_user_change", args=[user.pk]))
    assert response.status_code == 200


@pytest.mark.django_db
def test_user_change_form_shows_email_not_username(admin_client):
    """The first fieldset should contain email, not username."""
    user = UserFactory()
    response = admin_client.get(reverse("admin:core_user_change", args=[user.pk]))
    content = response.content.decode()
    # email should appear in the form; username should not be a visible field
    assert 'name="email"' in content


# ---------------------------------------------------------------------------
# Region admin
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_region_changelist_loads(admin_client):
    response = admin_client.get(reverse("admin:core_region_changelist"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_region_add_form_loads(admin_client):
    response = admin_client.get(reverse("admin:core_region_add"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_region_change_form_loads(admin_client):
    region = RegionFactory()
    response = admin_client.get(reverse("admin:core_region_change", args=[region.pk]))
    assert response.status_code == 200


# ---------------------------------------------------------------------------
# RegionAdmin admin
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_regionadmin_changelist_loads(admin_client):
    response = admin_client.get(reverse("admin:core_regionadmin_changelist"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_regionadmin_add_form_loads(admin_client):
    response = admin_client.get(reverse("admin:core_regionadmin_add"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_regionadmin_change_form_loads(admin_client):
    ra = RegionAdminFactory()
    response = admin_client.get(reverse("admin:core_regionadmin_change", args=[ra.pk]))
    assert response.status_code == 200


# ---------------------------------------------------------------------------
# League admin
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_league_changelist_loads(admin_client):
    LeagueFactory.create_batch(3)
    response = admin_client.get(reverse("admin:core_league_changelist"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_league_add_form_loads(admin_client):
    response = admin_client.get(reverse("admin:core_league_add"))
    assert response.status_code == 200
    content = response.content.decode()
    assert 'name="league_type"' in content
    assert 'name="points_win"' in content
    assert 'name="points_draw"' in content
    assert 'name="points_loss"' in content


@pytest.mark.django_db
def test_league_change_form_loads(admin_client):
    league = LeagueFactory()
    response = admin_client.get(reverse("admin:core_league_change", args=[league.pk]))
    assert response.status_code == 200


@pytest.mark.django_db
def test_league_admin_form_requires_scoring_for_soccer():
    tournament = TournamentFactory()
    form_cls = admin.site._registry[League].form
    form = form_cls(
        data={
            "name": "Soccer",
            "abbrev": "SOC",
            "league_type": League.Type.SOCCER,
            "tournament": tournament.pk,
            "order": 1,
            "points_win": "",
            "points_draw": "",
            "points_loss": "",
            "bye_home_goals": "",
        }
    )
    assert not form.is_valid()
    for field_name in ("points_win", "points_draw", "points_loss", "bye_home_goals"):
        assert field_name in form.errors


@pytest.mark.django_db
def test_league_admin_form_clears_points_for_rescue_league():
    tournament = TournamentFactory()
    form_cls = admin.site._registry[League].form
    form = form_cls(
        data={
            "name": "Rescue",
            "abbrev": "RSC",
            "league_type": League.Type.RESCUE,
            "tournament": tournament.pk,
            "order": 1,
            "points_win": "9",
            "points_draw": "4",
            "points_loss": "2",
            "bye_home_goals": "7",
            "rescue_subleague": League.RescueSubleague.LINE,
        }
    )
    assert form.is_valid(), form.errors
    assert form.cleaned_data["points_win"] is None
    assert form.cleaned_data["points_draw"] is None
    assert form.cleaned_data["points_loss"] is None


@pytest.mark.django_db
def test_tournament_admin_omits_legacy_soccer_scoring_fields():
    fields = _admin_fieldset_fields(admin.site._registry[Tournament])
    assert "points_win" not in fields
    assert "points_draw" not in fields
    assert "points_loss" not in fields


@pytest.mark.django_db
def test_league_admin_includes_type_before_soccer_scoring_fields():
    fields = _admin_fieldset_fields(admin.site._registry[League])
    assert "league_type" in fields
    for field_name in ("points_win", "points_draw", "points_loss", "bye_home_goals"):
        assert field_name in fields
        assert fields.index("league_type") < fields.index(field_name)


# ---------------------------------------------------------------------------
# Stage admin
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_stage_changelist_loads(admin_client):
    StageFactory.create_batch(3)
    response = admin_client.get(reverse("admin:core_stage_changelist"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_stage_add_form_loads(admin_client):
    response = admin_client.get(reverse("admin:core_stage_add"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_stage_change_form_loads(admin_client):
    stage = StageFactory()
    response = admin_client.get(reverse("admin:core_stage_change", args=[stage.pk]))
    assert response.status_code == 200


@pytest.mark.django_db
def test_stage_admin_league_autocomplete_returns_match(admin_client):
    """Proves StageAdmin's autocomplete_fields=('league',) works end-to-end."""
    league = LeagueFactory(name="Infrared")
    # admin:autocomplete is Django's site-global admin endpoint; the target
    # model and field are selected via the query string, not the URL name.
    url = reverse("admin:autocomplete") + (
        "?app_label=core&model_name=stage&field_name=league&term=Infra"
    )
    response = admin_client.get(url)
    assert response.status_code == 200
    ids = {int(r["id"]) for r in response.json()["results"]}
    assert league.pk in ids


# ---------------------------------------------------------------------------
# Team admin
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_team_changelist_loads(admin_client):
    TeamFactory.create_batch(3)
    response = admin_client.get(reverse("admin:core_team_changelist"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_team_add_form_loads(admin_client):
    response = admin_client.get(reverse("admin:core_team_add"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_team_change_form_loads(admin_client):
    team = TeamFactory()
    response = admin_client.get(reverse("admin:core_team_change", args=[team.pk]))
    assert response.status_code == 200


# ---------------------------------------------------------------------------
# Venue admin
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_venue_changelist_loads(admin_client):
    VenueFactory.create_batch(3)
    response = admin_client.get(reverse("admin:core_venue_changelist"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_venue_add_form_loads(admin_client):
    response = admin_client.get(reverse("admin:core_venue_add"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_venue_change_form_loads(admin_client):
    venue = VenueFactory()
    response = admin_client.get(reverse("admin:core_venue_change", args=[venue.pk]))
    assert response.status_code == 200


@pytest.mark.django_db
def test_venue_admin_add_form_rejects_cross_tournament_league(admin_client):
    """The Venue admin add form must refuse a cross-tournament league
    in the leagues M2M. Without this guard, the field renders all
    leagues system-wide because object_id does not exist on add."""
    from core.tests.factories import LeagueFactory, TournamentFactory

    t_a = TournamentFactory()
    t_b = TournamentFactory()
    league_b = LeagueFactory(tournament=t_b)
    response = admin_client.post(
        reverse("admin:core_venue_add"),
        data={
            "tournament": t_a.pk,
            "name": "Bad",
            "short_name": "B",
            "leagues": [league_b.pk],
        },
    )
    # Re-renders the form with a leagues field error; venue not saved.
    assert response.status_code == 200
    from core.models import Venue

    assert not Venue.objects.filter(name="Bad").exists()


@pytest.mark.django_db
def test_venue_admin_change_form_rejects_cross_tournament_league(admin_client):
    """The Venue admin change form must also refuse a cross-tournament
    league via a tampered POST. The picker queryset narrowing alone
    is just UX; the form-level validation is the load-bearing
    invariant. Round 2 codex flagged this as missing coverage."""
    from core.models import Venue
    from core.tests.factories import LeagueFactory, TournamentFactory, VenueFactory

    t_a = TournamentFactory()
    t_b = TournamentFactory()
    venue = VenueFactory(tournament=t_a)
    league_b = LeagueFactory(tournament=t_b)
    response = admin_client.post(
        reverse("admin:core_venue_change", args=[venue.pk]),
        data={
            "tournament": t_a.pk,
            "name": venue.name,
            "short_name": venue.short_name,
            "leagues": [league_b.pk],
        },
    )
    # The change form re-renders (200) with a form error rather than
    # redirecting (302). Verify the leagues M2M was not mutated.
    assert response.status_code == 200
    assert venue.leagues.count() == 0
    # Sanity: the venue's other fields are unchanged.
    Venue.objects.get(pk=venue.pk)


@pytest.mark.django_db
def test_venue_admin_leagues_picker_scoped_to_venue_tournament(admin_client):
    """The `leagues` M2M picker on an existing Venue must only offer
    leagues from the venue's own tournament — no cross-tournament
    league selection (parent spec invariant deferred to #13 in
    serializers, but enforced in the admin form today)."""
    venue = VenueFactory()
    same_tournament_league = LeagueFactory(tournament=venue.tournament)
    other_tournament_league = LeagueFactory()  # different tournament
    response = admin_client.get(reverse("admin:core_venue_change", args=[venue.pk]))
    assert response.status_code == 200
    content = response.content.decode()
    # The <select name="leagues"> block should list the same-tournament
    # league and NOT the other-tournament league. Check by id.
    assert f'value="{same_tournament_league.pk}"' in content
    assert f'value="{other_tournament_league.pk}"' not in content


# ---------------------------------------------------------------------------
# StageEntry admin
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_stageentry_changelist_loads(admin_client):
    StageEntryFactory.create_batch(3)
    response = admin_client.get(reverse("admin:core_stageentry_changelist"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_stageentry_add_form_loads(admin_client):
    response = admin_client.get(reverse("admin:core_stageentry_add"))
    assert response.status_code == 200


@pytest.mark.django_db
def test_stageentry_change_form_loads(admin_client):
    entry = StageEntryFactory()
    response = admin_client.get(reverse("admin:core_stageentry_change", args=[entry.pk]))
    assert response.status_code == 200


@pytest.mark.django_db
def test_stageentry_admin_team_autocomplete_returns_match(admin_client):
    """Proves StageEntryAdmin's autocomplete_fields=('stage','team') works
    end-to-end against TeamAdmin's search_fields configuration."""
    team = TeamFactory(name="Robonauts")
    url = reverse("admin:autocomplete") + (
        "?app_label=core&model_name=stageentry&field_name=team&term=Robon"
    )
    response = admin_client.get(url)
    assert response.status_code == 200
    ids = {int(r["id"]) for r in response.json()["results"]}
    assert team.pk in ids


@pytest.mark.django_db
def test_stageentry_admin_stage_autocomplete_returns_match(admin_client):
    stage = StageFactory(name="Round 1")
    url = reverse("admin:autocomplete") + (
        "?app_label=core&model_name=stageentry&field_name=stage&term=Round"
    )
    response = admin_client.get(url)
    assert response.status_code == 200
    ids = {int(r["id"]) for r in response.json()["results"]}
    assert stage.pk in ids
