"""LeagueForm."""

import datetime

import pytest

from core.forms.league import LeagueForm
from core.models import League
from core.tests.factories import LeagueFactory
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


@pytest.fixture
def hours_tournament(tournament):
    tournament.day_starts_at, tournament.day_ends_at = datetime.time(9), datetime.time(17)
    tournament.save()
    template = tournament.schedule_template
    template.default_match_duration = datetime.timedelta(minutes=40)
    template.grid_anchor = datetime.time(9)
    template.save()
    return tournament


def test_new_league_form_shows_the_tournament_values_filled_in(hours_tournament):
    form = LeagueForm(tournament=hours_tournament)
    assert form.initial["day_starts_at"] == datetime.time(9)
    assert form.initial["day_ends_at"] == datetime.time(17)
    assert form.initial["match_duration_minutes"] == 40
    assert form.initial["grid_anchor"] == datetime.time(9)


def test_typed_values_differing_from_the_tournament_are_kept(hours_tournament):
    tournament = hours_tournament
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


def test_one_grid_start_for_every_soccer_league_from_the_league_settings(hours_tournament):
    """The wizard's League settings step sets one start for all soccer leagues (#388)."""
    from soccer.schedule.timing import league_grid_anchor

    tournament = hours_tournament
    edited = LeagueFactory(tournament=tournament, abbrev="IR", league_type=League.Type.SOCCER)
    other = LeagueFactory(tournament=tournament, abbrev="SV", league_type=League.Type.SOCCER)
    LeagueScheduleOverrides.objects.create(
        league=other, grid_anchor=datetime.time(11), match_duration=datetime.timedelta(minutes=45)
    )
    data = _soccer(
        day_starts_at="09:00",
        day_ends_at="17:00",
        match_duration_minutes=40,
        grid_anchor="10:30",
        apply_grid_anchor_to_leagues="on",
    )
    form = LeagueForm(data=data, instance=edited, tournament=tournament)
    assert form.is_valid(), form.errors
    form.save()
    tournament.schedule_template.refresh_from_db()
    assert tournament.schedule_template.grid_anchor == datetime.time(10, 30)
    # The other league keeps its own slot length; its own start is gone.
    kept = LeagueScheduleOverrides.objects.get(league=other)
    assert (kept.grid_anchor, kept.match_duration) == (None, datetime.timedelta(minutes=45))
    assert not LeagueScheduleOverrides.objects.filter(league=edited).exists()
    for league in League.objects.filter(pk__in=[edited.pk, other.pk]):
        assert league_grid_anchor(league, [datetime.time(8)]) == datetime.time(10, 30)


@pytest.mark.parametrize("stored_start", [datetime.time(9), datetime.time(10)])
def test_saving_explicit_hours_equal_to_tournament_keeps_them(hours_tournament, stored_start):
    tournament = hours_tournament
    league = LeagueFactory(
        tournament=tournament, day_starts_at=stored_start, day_ends_at=datetime.time(17)
    )
    form = LeagueForm(
        instance=league,
        tournament=tournament,
        data=_soccer(
            name=league.name, abbrev=league.abbrev, day_starts_at="09:00", day_ends_at="17:00"
        ),
    )
    assert form.is_valid(), form.errors
    form.save()
    league.refresh_from_db()
    assert (league.day_starts_at, league.day_ends_at) == (datetime.time(9), datetime.time(17))
    tournament.day_starts_at, tournament.day_ends_at = datetime.time(8), datetime.time(18)
    tournament.save()
    league.refresh_from_db()
    assert league.time_window().starts_at == datetime.time(9)
    assert league.time_window().ends_at == datetime.time(17)


# -- standings defaults (P-S6) ------------------------------------------------------------------


def test_existing_leagues_keep_what_they_have(tournament):
    league = LeagueFactory(
        tournament=tournament,
        abbrev="LA",
        points_win=2,
        points_draw=1,
        points_loss=0,
        bye_home_goals=3,
    )
    form = LeagueForm(instance=league)
    assert form.initial["points_win"] == 2 and form.initial["bye_home_goals"] == 3
    legacy = LeagueFactory(
        tournament=tournament, abbrev="LB", points_win=None, points_draw=None, points_loss=None
    )
    shown = LeagueForm(instance=legacy)
    assert shown.initial["points_win"] == 3  # shown as the default; nothing is stored until saved
    legacy.refresh_from_db()
    assert legacy.points_win is None


# -- the cap default and its live example (P-S6, step 6 part) -------------------------------------


def test_a_new_league_and_a_superteam_league_start_with_a_ten_goal_cap(tournament):
    from core.league_catalog import BY_KEY
    from core.setup.leagues import create_catalog_leagues

    assert (
        LeagueForm().initial.get("goal_diff_cap", LeagueForm().fields["goal_diff_cap"].initial)
        == 10
    )
    standard, superteam = create_catalog_leagues(
        tournament, [BY_KEY["soccer_vision"], BY_KEY["soccer_superteam"]]
    )
    assert (standard.goal_diff_cap, standard.bye_home_goals, standard.forfeit_goals) == (10, 10, 10)
    assert (superteam.goal_diff_cap, superteam.bye_home_goals, superteam.forfeit_goals) == (
        10,
        3,
        3,
    )


# -- what the league plays comes first; the code is fixed once used (LF-004, LF-016) -------------


def test_a_new_league_keeps_an_answer_it_was_given():
    assert LeagueForm(initial={"league_type": "rescue"})["league_type"].value() == "rescue"
    assert LeagueForm(sport="onstage")["league_type"].value() == "onstage"


def test_a_league_in_use_keeps_its_code(league):
    form = LeagueForm(
        instance=league,
        in_use="In use: 1 team.",
        data=_soccer(name="Renamed", abbrev="XX", forfeit_goals=4),
    )
    assert form.fields["abbrev"].disabled
    assert "In use: 1 team." in form.fields["abbrev"].help_text
    assert form.is_valid(), form.errors
    league = form.save()
    assert (league.name, league.abbrev) == ("Renamed", "IR")  # the name stays editable
    assert league.forfeit_goals == 4
    # The forfeit goals may be left empty: the goals of each forfeit are then typed.
    form = LeagueForm(instance=league, in_use="In use: 1 team.", data=_soccer(name="Renamed"))
    assert form.is_valid(), form.errors
    assert form.save().forfeit_goals is None


def test_a_league_not_in_use_may_still_change_its_code(league):
    form = LeagueForm(instance=league, data=_soccer(name=league.name, abbrev="ir2"))
    assert not form.fields["abbrev"].disabled
    assert form.is_valid(), form.errors
    assert form.save().abbrev == "IR2"
