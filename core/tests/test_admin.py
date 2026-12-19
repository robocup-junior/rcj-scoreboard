import pytest
from django.contrib import admin
from django.urls import reverse
from django.utils import timezone

from core.models import Field, League, Stage, Tournament
from core.tests import factories
from rescue.models import RescueLeagueConfig
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    "model, factory",
    [
        ("user", factories.UserFactory),
        ("regionadmin", factories.RegionAdminFactory),
        ("tournament", factories.TournamentFactory),
        ("tournamentmembership", factories.TournamentMembershipFactory),
        ("league", factories.LeagueFactory),
        ("stage", factories.StageFactory),
        ("team", factories.TeamFactory),
        ("field", factories.FieldFactory),
        ("stageentry", factories.StageEntryFactory),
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


@pytest.mark.parametrize("model", list(admin.site._registry), ids=lambda model: model._meta.label)
def test_every_changelist_renders_and_searches(admin_client, model):
    url = reverse(f"admin:{model._meta.app_label}_{model._meta.model_name}_changelist")
    assert admin_client.get(url, {"q": "x"}).status_code == 200


def test_user_change_form_uses_email(admin_client):
    user = factories.UserFactory()
    response = admin_client.get(reverse("admin:core_user_change", args=[user.pk]))
    assert 'name="email"' in response.content.decode()


@pytest.mark.parametrize(
    "model, field, factory, term",
    [
        ("stage", "league", lambda: factories.LeagueFactory(name="Infrared"), "Infra"),
        ("stageentry", "team", lambda: factories.TeamFactory(name="Robonauts"), "Robon"),
        ("stageentry", "stage", lambda: factories.StageFactory(name="Round 1"), "Round"),
    ],
)
def test_autocomplete_finds_by_search_term(admin_client, model, field, factory, term):
    target = factory()
    response = admin_client.get(
        reverse("admin:autocomplete"),
        {"app_label": "core", "model_name": model, "field_name": field, "term": term},
    )
    assert response.status_code == 200
    assert target.pk in {int(row["id"]) for row in response.json()["results"]}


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


def test_field_leagues_edit_stays_open_to_site_admins_on_an_archived_tournament(admin_client):
    # The admin takes the tournament lock for a leagues edit, but does not refuse archives.
    field = factories.FieldFactory()
    league = factories.LeagueFactory(tournament=field.tournament)
    with unlogged_writes("test data: an archived tournament"):
        Tournament.objects.filter(pk=field.tournament_id).update(
            is_archived=True, archived_at=timezone.now()
        )
    data = {"tournament": field.tournament_id, "name": field.name, "short_name": field.short_name}
    url = reverse("admin:core_field_change", args=[field.pk])
    response = admin_client.post(url, {**data, "leagues": [league.pk]})
    assert response.status_code == 302
    assert list(field.leagues.all()) == [league]


def test_field_leagues_picker_is_scoped_to_its_tournament(admin_client):
    field = factories.FieldFactory()
    # A different model's primary key can appear elsewhere on the admin page.
    own = factories.LeagueFactory(tournament=field.tournament, pk=field.tournament_id + 1)
    foreign = factories.LeagueFactory(pk=field.tournament_id)
    response = admin_client.get(reverse("admin:core_field_change", args=[field.pk]))
    content = str(response.context["adminform"].form["leagues"]).encode()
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


@pytest.mark.parametrize("was_archived, archive", [(False, True), (True, False), (True, True)])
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


def _league_admin_form(**data):
    form_cls = admin.site._registry[League].form
    base = {"name": "L", "abbrev": "L", "tournament": factories.TournamentFactory().pk, "order": 1}
    return form_cls(data={**base, **data})


def test_league_admin_requires_scoring_for_soccer():
    blank = dict.fromkeys(("points_win", "points_draw", "points_loss", "bye_home_goals"), "")
    form = _league_admin_form(league_type=League.Type.SOCCER, **blank)
    assert not form.is_valid()
    assert set(blank) <= form.errors.keys()


def test_league_admin_clears_points_for_rescue():
    form = _league_admin_form(
        league_type=League.Type.RESCUE,
        rescue_subleague=RescueLeagueConfig.Subleague.LINE,
        points_win="9",
        points_draw="4",
        points_loss="2",
        bye_home_goals="7",
    )
    assert form.is_valid(), form.errors
    assert [form.cleaned_data[f] for f in ("points_win", "points_draw", "points_loss")] == [
        None,
        None,
        None,
    ]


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


def test_league_admin_add_rescue_provisions_config_and_stages(admin_client):
    tournament = factories.TournamentFactory()
    data = _league_admin_post(
        tournament,
        league_type=League.Type.RESCUE,
        rescue_subleague=RescueLeagueConfig.Subleague.MAZE,
    )
    response = admin_client.post(reverse("admin:core_league_add"), data)
    assert response.status_code == 302
    league = League.objects.get(tournament=tournament, abbrev="RL")
    assert league.rescue_config.subleague == RescueLeagueConfig.Subleague.MAZE
    assert dict(league.stages.values_list("name", "stage_type")) == {"Main competition": "maze"}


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


def test_league_admin_change_keeps_the_league_in_its_tournament(admin_client):
    league = factories.LeagueFactory()
    other = factories.TournamentFactory()
    data = _league_admin_post(
        other,
        name=league.name,
        abbrev=league.abbrev,
        points_win="3",
        points_draw="1",
        points_loss="0",
    )
    response = admin_client.post(reverse("admin:core_league_change", args=[league.pk]), data)
    assert response.status_code == 200
    assert response.context["adminform"].form.errors["tournament"] == [
        "A league stays in its tournament: its matches and Rescue runs are numbered and coded "
        "there, and would collide with the other tournament's."
    ]
    league.refresh_from_db()
    assert league.tournament_id != other.pk


@pytest.mark.parametrize("same_tournament", [True, False])
def test_stage_admin_change_keeps_the_stage_in_its_tournament(admin_client, same_tournament):
    stage = factories.StageFactory()
    tournament = stage.league.tournament if same_tournament else factories.TournamentFactory()
    target = factories.LeagueFactory(tournament=tournament)
    data = {
        "league": target.pk,
        "name": stage.name,
        "order": stage.order,
        "league_app": stage.league_app,
        "stage_type": stage.stage_type,
        "status": stage.status,
        "_save": "Save",
    }
    response = admin_client.post(reverse("admin:core_stage_change", args=[stage.pk]), data)
    stage.refresh_from_db()
    if same_tournament:
        assert response.status_code == 302
        assert stage.league_id == target.pk
    else:
        assert response.status_code == 200
        assert "league" in response.context["adminform"].form.errors
        assert stage.league_id != target.pk


def test_field_admin_leagues_picklist_renders_and_saves(admin_client):
    field = factories.FieldFactory()
    league = factories.LeagueFactory(tournament=field.tournament)
    url = reverse("admin:core_field_change", args=[field.pk])
    page = admin_client.get(url).content.decode()
    assert "data-picklist" in page and 'type="checkbox"' in page and "picklist.js" in page
    assert 'id="add_id_tournament"' in page and 'id="add_id_leagues"' not in page
    data = {"tournament": field.tournament_id, "name": field.name, "short_name": field.short_name}
    assert admin_client.post(url, {**data, "leagues": [league.pk]}).status_code == 302
    assert list(field.leagues.all()) == [league]
