import pytest
from django.contrib import admin
from django.urls import reverse
from django.utils import timezone

from core.models import Field, League, Stage, Tournament
from core.tests import factories
from rescue.models import RescueLeagueConfig
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db


# A changelist with a search is the smoke test of an admin class; the default run keeps a few,
# the sweep tier the rest.
_DEFAULT_CHANGELISTS = {"core.User", "core.Tournament", "core.League", "soccer.Match"}


@pytest.mark.parametrize(
    "model",
    [
        pytest.param(
            m,
            id=m._meta.label,
            marks=() if m._meta.label in _DEFAULT_CHANGELISTS else pytest.mark.sweep,
        )
        for m in admin.site._registry
    ],
)
def test_every_changelist_renders_and_searches(admin_client, model):
    url = reverse(f"admin:{model._meta.app_label}_{model._meta.model_name}_changelist")
    assert admin_client.get(url, {"q": "x"}).status_code == 200


def test_user_form_uses_email_and_autocompletes_find_by_search_term(admin_client):
    user = factories.UserFactory()
    response = admin_client.get(reverse("admin:core_user_change", args=[user.pk]))
    assert 'name="email"' in response.content.decode()
    for model, field, factory, term in (
        ("stage", "league", lambda: factories.LeagueFactory(name="Infrared"), "Infra"),
        ("stageentry", "team", lambda: factories.TeamFactory(name="Robonauts"), "Robon"),
        ("stageentry", "stage", lambda: factories.StageFactory(name="Round 1"), "Round"),
    ):
        target = factory()
        response = admin_client.get(
            reverse("admin:autocomplete"),
            {"app_label": "core", "model_name": model, "field_name": field, "term": term},
        )
        assert response.status_code == 200
        assert target.pk in {int(row["id"]) for row in response.json()["results"]}, (model, field)


def test_field_admin_keeps_leagues_in_the_fields_tournament(admin_client):
    field = factories.FieldFactory()
    url = reverse("admin:core_field_change", args=[field.pk])
    data = {"tournament": field.tournament_id, "name": field.name, "short_name": field.short_name}
    # The picklist renders, and only offers the field's own tournament's leagues (a different
    # model's primary key can appear elsewhere on the admin page).
    own = factories.LeagueFactory(tournament=field.tournament, pk=field.tournament_id + 1)
    foreign = factories.LeagueFactory(pk=field.tournament_id)
    league = factories.LeagueFactory(tournament=field.tournament, pk=field.tournament_id + 1000)
    response = admin_client.get(url)
    page = response.content.decode()
    assert "data-picklist" in page and 'type="checkbox"' in page and "picklist.js" in page
    assert 'id="add_id_tournament"' in page and 'id="add_id_leagues"' not in page
    picker = str(response.context["adminform"].form["leagues"]).encode()
    assert f'value="{own.pk}"'.encode() in picker, "own league offered"
    assert f'value="{foreign.pk}"'.encode() not in picker, "foreign league not offered"
    # A league of another tournament is refused, on add and on change.
    for target in (reverse("admin:core_field_add"), url):
        response = admin_client.post(target, {**data, "name": "Bad 1", "leagues": [foreign.pk]})
        assert response.status_code == 200, target
        assert "leagues" in response.context["adminform"].form.errors, target
        assert not Field.objects.filter(leagues=foreign).exists(), target
    # A site admin may edit the leagues of an archived tournament.
    with unlogged_writes("test data: an archived tournament"):
        Tournament.objects.filter(pk=field.tournament_id).update(
            is_archived=True, archived_at=timezone.now()
        )
    response = admin_client.post(url, {**data, "leagues": [league.pk]})
    assert response.status_code == 302
    assert list(field.leagues.all()) == [league]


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


def test_admin_archive_toggle_syncs_archived_at(admin_client):
    tournament = factories.TournamentFactory(is_archived=False)
    url = reverse("admin:core_tournament_change", args=[tournament.pk])

    def save(archive):
        data = _tournament_form_data(admin_client, tournament)
        data["is_archived"] = "on" if archive else ""
        assert admin_client.post(url, data).status_code == 302
        tournament.refresh_from_db()
        assert tournament.is_archived is archive

    save(True)
    stamp = tournament.archived_at
    assert stamp is not None, "archiving stamps archived_at"
    save(True)
    assert tournament.archived_at == stamp, "saving an archived tournament keeps the stamp"
    save(False)
    assert tournament.archived_at is None, "unarchiving clears the stamp"


def _league_admin_form(**data):
    form_cls = admin.site._registry[League].form
    base = {"name": "L", "abbrev": "L", "tournament": factories.TournamentFactory().pk, "order": 1}
    return form_cls(data={**base, **data})


def test_league_admin_form_points_follow_the_league_type():
    blank = dict.fromkeys(("points_win", "points_draw", "points_loss", "bye_home_goals"), "")
    form = _league_admin_form(league_type=League.Type.SOCCER, **blank)
    assert not form.is_valid()
    assert set(blank) <= form.errors.keys(), "soccer needs its scoring"
    form = _league_admin_form(
        league_type=League.Type.RESCUE,
        rescue_subleague=RescueLeagueConfig.Subleague.LINE,
        points_win="9",
        points_draw="4",
        points_loss="2",
        bye_home_goals="7",
    )
    assert form.is_valid(), form.errors
    points = [form.cleaned_data[f] for f in ("points_win", "points_draw", "points_loss")]
    assert points == [None, None, None], "rescue clears the points"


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


def test_league_admin_provisions_rescue_and_keeps_type_and_tournament(admin_client):
    tournament = factories.TournamentFactory()
    add = reverse("admin:core_league_add")
    data = _league_admin_post(tournament, league_type=League.Type.RESCUE)
    response = admin_client.post(add, data)
    assert response.status_code == 200
    assert "rescue_subleague" in response.context["adminform"].form.errors
    assert not League.objects.filter(tournament=tournament).exists()

    data["rescue_subleague"] = RescueLeagueConfig.Subleague.MAZE
    assert admin_client.post(add, data).status_code == 302
    rescue = League.objects.get(tournament=tournament, abbrev="RL")
    assert rescue.rescue_config.subleague == RescueLeagueConfig.Subleague.MAZE
    assert dict(rescue.stages.values_list("name", "stage_type")) == {"Main competition": "maze"}

    league = factories.LeagueFactory()
    factories.StageFactory(league=league)
    url = reverse("admin:core_league_change", args=[league.pk])
    scoring = {"points_win": "3", "points_draw": "1", "points_loss": "0"}
    data = _league_admin_post(
        league.tournament,
        name=league.name,
        abbrev=league.abbrev,
        league_type=League.Type.RESCUE,
        rescue_subleague=RescueLeagueConfig.Subleague.LINE,
        **scoring,
    )
    assert admin_client.post(url, data).status_code == 302
    league.refresh_from_db()
    assert league.league_type == League.Type.SOCCER, "the type cannot change"
    assert (league.points_win, league.points_draw, league.points_loss) == (3, 1, 0)
    assert not RescueLeagueConfig.objects.filter(league=league).exists()
    assert not Stage.objects.filter(league=league, league_app="rescue").exists()

    other = factories.TournamentFactory()
    data = _league_admin_post(other, name=league.name, abbrev=league.abbrev, **scoring)
    response = admin_client.post(url, data)
    assert response.status_code == 200
    assert response.context["adminform"].form.errors["tournament"] == [
        "A league stays in its tournament: its matches and Rescue runs are numbered and coded "
        "there, and would collide with the other tournament's."
    ]
    league.refresh_from_db()
    assert league.tournament_id != other.pk


def test_stage_admin_change_keeps_the_stage_in_its_tournament(admin_client):
    stage = factories.StageFactory()
    url = reverse("admin:core_stage_change", args=[stage.pk])
    for same_tournament in (True, False):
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
        response = admin_client.post(url, data)
        stage.refresh_from_db()
        if same_tournament:
            assert response.status_code == 302
            assert stage.league_id == target.pk
        else:
            assert response.status_code == 200
            assert "league" in response.context["adminform"].form.errors
            assert stage.league_id != target.pk
