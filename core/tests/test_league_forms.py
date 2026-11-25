"""LeagueForm."""

import datetime

import pytest
from django.urls import reverse

from core.forms.tournament import LeagueForm
from core.models import League
from core.tests.factories import LeagueFactory
from rescue.models import RescueLeagueConfig
from soccer.models import LeagueScheduleOverrides

pytestmark = pytest.mark.django_db

SCORING = ("points_win", "points_draw", "points_loss", "bye_home_goals")


def _soccer(**overrides):
    return {
        "name": "Infrared",
        "abbrev": "IR",
        "league_type": League.Type.SOCCER,
        "points_win": 3,
        "points_draw": 1,
        "points_loss": 0,
        "bye_home_goals": 10,
        **overrides,
    }


@pytest.mark.parametrize(
    ("data", "field"),
    [({"name": "X", "abbrev": "E1-SK"}, "abbrev")],
)
def test_invalid(data, field):
    form = LeagueForm(data=_soccer(**data))
    assert not form.is_valid()
    assert field in form.errors


def test_soccer_league_requires_every_scoring_field():
    form = LeagueForm(data={"name": "Infrared", "abbrev": "IR", "league_type": "soccer"})
    assert not form.is_valid()
    assert set(SCORING) <= form.errors.keys()


def test_rescue_league_requires_a_subleague():
    form = LeagueForm(data={"name": "Rescue", "abbrev": "RS", "league_type": "rescue"})
    assert "rescue_subleague" in form.errors


@pytest.mark.parametrize("league_type", [League.Type.RESCUE, League.Type.ONSTAGE])
@pytest.mark.parametrize("points", [{}, {"points_win": 9, "points_draw": 4, "points_loss": 2}])
def test_non_soccer_league_clears_soccer_points(league_type, points):
    data = {"name": "Non Soccer", "abbrev": "NS", "league_type": league_type, **points}
    if league_type == League.Type.RESCUE:
        data["rescue_subleague"] = RescueLeagueConfig.Subleague.LINE
    form = LeagueForm(data=data)
    assert form.is_valid(), form.errors
    assert [form.cleaned_data[f] for f in SCORING[:3]] == [None, None, None]


def test_edit_ignores_a_submitted_league_type_change():
    league = LeagueFactory()
    form = LeagueForm(
        instance=league,
        data=_soccer(name=league.name, abbrev=league.abbrev, league_type=League.Type.RESCUE),
    )
    assert form.is_valid(), form.errors
    assert form.cleaned_data["league_type"] == League.Type.SOCCER
    assert [form.cleaned_data[f] for f in SCORING[:3]] == [3, 1, 0]


def test_scoring_fields_use_short_labels_and_no_soccer_only_hints():
    form = LeagueForm()
    assert [form.fields[f].label for f in SCORING[:3]] == [
        "Win points",
        "Draw points",
        "Loss points",
    ]
    assert not any(form.fields[f].help_text for f in SCORING[:3])
    bye = form.fields["bye_home_goals"]
    assert (bye.label, bye.help_text) == (
        "Goals awarded for a bye",
        "Credited to the team that gets a bye.",
    )


def test_edit_form_league_type_hint_says_it_is_fixed():
    hint = LeagueForm(instance=LeagueFactory()).fields["league_type"].help_text
    assert hint == "Fixed when the league was created."


def _tournament_with_hours():
    from core.tests.factories import TournamentFactory

    tournament = TournamentFactory(day_starts_at=datetime.time(9), day_ends_at=datetime.time(17))
    template = tournament.schedule_template
    template.default_match_duration = datetime.timedelta(minutes=40)
    template.grid_anchor = datetime.time(9)
    template.save()
    return tournament


def test_new_league_form_shows_the_tournament_values_filled_in():
    form = LeagueForm(tournament=_tournament_with_hours())
    assert form.initial["day_starts_at"] == datetime.time(9)
    assert form.initial["day_ends_at"] == datetime.time(17)
    assert form.initial["match_duration_minutes"] == 40
    assert form.initial["grid_anchor"] == datetime.time(9)


def test_saving_the_filled_in_values_stores_nothing():
    tournament = _tournament_with_hours()
    data = _soccer(
        day_starts_at="09:00",
        day_ends_at="17:00",
        match_duration_minutes=40,
        grid_anchor="09:00",
    )
    form = LeagueForm(data=data, tournament=tournament)
    assert form.is_valid(), form.errors
    form.instance.tournament = tournament
    form.instance.order = 1
    league = form.save()
    assert (league.day_starts_at, league.day_ends_at) == (None, None)
    assert not LeagueScheduleOverrides.objects.filter(league=league).exists()


def test_typed_values_differing_from_the_tournament_are_kept():
    tournament = _tournament_with_hours()
    data = _soccer(
        day_starts_at="10:00", day_ends_at="15:00", match_duration_minutes=30, grid_anchor="10:00"
    )
    form = LeagueForm(data=data, tournament=tournament)
    assert form.is_valid(), form.errors
    form.instance.tournament = tournament
    form.instance.order = 1
    league = form.save()
    assert (league.day_starts_at, league.day_ends_at) == (datetime.time(10), datetime.time(15))
    override = LeagueScheduleOverrides.objects.get(league=league)
    assert override.match_duration == datetime.timedelta(minutes=30)
    assert override.grid_anchor == datetime.time(10)


# -- standings defaults (P-S6) ------------------------------------------------------------------


def test_a_new_league_form_starts_with_three_one_nil_and_a_ten_goal_bye():
    form = LeagueForm()
    assert [form.initial[f] for f in ("points_win", "points_draw", "points_loss")] == [3, 1, 0]
    assert form.initial["bye_home_goals"] == 10


def test_existing_leagues_keep_what_they_have():

    league = LeagueFactory(points_win=2, points_draw=1, points_loss=0, bye_home_goals=3)
    form = LeagueForm(instance=league)
    assert form.initial["points_win"] == 2 and form.initial["bye_home_goals"] == 3
    legacy = LeagueFactory(points_win=None, points_draw=None, points_loss=None)
    shown = LeagueForm(instance=legacy)
    assert shown.initial["points_win"] == 3  # shown as the default; nothing is stored until saved
    legacy.refresh_from_db()
    assert legacy.points_win is None


def test_the_league_page_spells_out_what_a_bye_is_worth(host_client, tournament):
    url = reverse("tournament:league_create", kwargs={"slug": tournament.slug})
    html = host_client.get(url).content.decode()
    assert "A bye counts as a" in html and "data-bye-line" in html


# -- the cap default and its live example (P-S6, step 6 part) -------------------------------------


def test_a_new_league_and_a_superteam_league_start_with_a_ten_goal_cap():
    from core.league_catalog import BY_KEY
    from core.setup.leagues import create_catalog_leagues
    from core.tests.factories import TournamentFactory

    assert (
        LeagueForm().initial.get("goal_diff_cap", LeagueForm().fields["goal_diff_cap"].initial)
        == 10
    )
    standard, superteam = create_catalog_leagues(
        TournamentFactory(), [BY_KEY["soccer_vision"], BY_KEY["soccer_superteam"]]
    )
    assert (standard.goal_diff_cap, standard.bye_home_goals) == (10, 10)
    assert (superteam.goal_diff_cap, superteam.bye_home_goals) == (10, 3)


def test_an_existing_league_without_a_cap_keeps_none(host_client, tournament):
    from core.tests.factories import LeagueFactory

    league = LeagueFactory(tournament=tournament, abbrev="OLD", goal_diff_cap=None)
    league.refresh_from_db()
    assert league.goal_diff_cap is None


def test_the_league_page_has_the_live_cap_example(host_client, tournament):
    url = reverse("tournament:league_create", kwargs={"slug": tournament.slug})
    html = host_client.get(url).content.decode()
    assert "data-cap-example" in html and 'id="id_goal_diff_cap"' in html
