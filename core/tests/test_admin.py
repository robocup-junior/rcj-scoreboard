import pytest
from django.contrib import admin
from django.urls import reverse

from core.models import Field, League, Stage, Tournament
from core.tests import factories
from rescue.models import RescueLeagueConfig

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    "model, factory",
    [
        ("regionadmin", factories.RegionAdminFactory),
        ("tournamentmembership", factories.TournamentMembershipFactory),
    ],
)
def test_admin_pages_render(admin_client, model, factory):
    obj = factory()
    for url in (
        reverse(f"admin:core_{model}_changelist"),
        reverse(f"admin:core_{model}_add"),
        reverse(f"admin:core_{model}_change", args=[obj.pk]),
    ):
        assert admin_client.get(url).status_code == 200, url


def test_user_change_form_uses_email(admin_client):
    user = factories.UserFactory()
    response = admin_client.get(reverse("admin:core_user_change", args=[user.pk]))
    assert 'name="email"' in response.content.decode()


@pytest.mark.parametrize("existing", [False, True])
def test_field_form_rejects_cross_tournament_league(admin_client, existing):
    tournament = factories.TournamentFactory()
    foreign_league = factories.LeagueFactory()
    data = {"tournament": tournament.pk, "name": "Bad 1", "short_name": "B1"}
    if existing:
        field = factories.FieldFactory(tournament=tournament, name="Bad 1")
        url = reverse("admin:core_field_change", args=[field.pk])
    else:
        url = reverse("admin:core_field_add")
    response = admin_client.post(url, {**data, "leagues": [foreign_league.pk]})
    assert response.status_code == 200
    assert "leagues" in response.context["adminform"].form.errors
    assert not Field.objects.filter(leagues=foreign_league).exists()


def test_field_leagues_picker_is_scoped_to_its_tournament(admin_client):
    field = factories.FieldFactory()
    own = factories.LeagueFactory(tournament=field.tournament)
    foreign = factories.LeagueFactory()
    content = admin_client.get(reverse("admin:core_field_change", args=[field.pk])).content
    assert f'value="{own.pk}"'.encode() in content
    assert f'value="{foreign.pk}"'.encode() not in content


def _tournament_form_data(admin_client, tournament):
    """Current change-form values, so the POST tracks the model's fields."""
    response = admin_client.get(reverse("admin:core_tournament_change", args=[tournament.pk]))
    form = response.context["adminform"].form
    data = {"_save": "Save"}
    for name, field in form.fields.items():
        value = form.initial.get(name, field.initial)
        value = value() if callable(value) else value
        if hasattr(field.widget, "check_test"):
            data[name] = "on" if value else ""
        else:
            data[name] = "" if value is None else str(value)
    return data


@pytest.mark.parametrize("was_archived, archive", [(False, True), (True, True)])
def test_admin_archive_toggle_syncs_archived_at(admin_client, was_archived, archive):
    tournament = factories.TournamentFactory(is_archived=was_archived)
    stamp = tournament.archived_at
    data = _tournament_form_data(admin_client, tournament)
    data["is_archived"] = "on" if archive else ""
    url = reverse("admin:core_tournament_change", args=[tournament.pk])
    assert admin_client.post(url, data).status_code == 302
    tournament.refresh_from_db()
    assert tournament.is_archived is archive
    if not archive:
        assert tournament.archived_at is None
    elif was_archived:
        assert tournament.archived_at == stamp
    else:
        assert tournament.archived_at is not None


def _admin_fields(model):
    fieldsets = admin.site._registry[model].fieldsets
    return [
        name
        for _title, options in fieldsets
        for field in options["fields"]
        for name in (field if isinstance(field, (list, tuple)) else [field])
    ]


def test_scoring_fields_moved_from_tournament_to_league_admin():
    scoring = ("points_win", "points_draw", "points_loss")
    assert not set(scoring) & set(_admin_fields(Tournament))
    league_fields = _admin_fields(League)
    for name in (*scoring, "bye_home_goals"):
        assert league_fields.index("league_type") < league_fields.index(name)


def _league_admin_post(tournament, **data):
    return {
        "name": "Rescue Line",
        "abbrev": "RL",
        "tournament": tournament.pk,
        "order": 1,
        "points_win": "",
        "points_draw": "",
        "points_loss": "",
        "bye_home_goals": "10",
        "_save": "Save",
        **data,
    }


def test_league_admin_add_rescue_requires_subleague(admin_client):
    tournament = factories.TournamentFactory()
    data = _league_admin_post(tournament, league_type=League.Type.RESCUE)
    response = admin_client.post(reverse("admin:core_league_add"), data)
    assert response.status_code == 200
    assert "rescue_subleague" in response.context["adminform"].form.errors
    assert not League.objects.filter(tournament=tournament).exists()


def test_league_admin_change_cannot_change_league_type(admin_client):
    league = factories.LeagueFactory()
    factories.StageFactory(league=league)
    data = _league_admin_post(
        league.tournament,
        name=league.name,
        abbrev=league.abbrev,
        league_type=League.Type.RESCUE,
        rescue_subleague=RescueLeagueConfig.Subleague.LINE,
        points_win="3",
        points_draw="1",
        points_loss="0",
    )
    response = admin_client.post(reverse("admin:core_league_change", args=[league.pk]), data)
    assert response.status_code == 302
    league.refresh_from_db()
    assert league.league_type == League.Type.SOCCER
    assert (league.points_win, league.points_draw, league.points_loss) == (3, 1, 0)
    assert not RescueLeagueConfig.objects.filter(league=league).exists()
    assert not Stage.objects.filter(league=league, league_app="rescue").exists()
