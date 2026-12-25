"""LeagueForm."""

import datetime

import pytest

from core.forms.league import LeagueForm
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


@pytest.mark.sweep
@pytest.mark.parametrize("league_type", [League.Type.RESCUE, League.Type.ONSTAGE])
@pytest.mark.parametrize("points", [{}, {"points_win": 9, "points_draw": 4, "points_loss": 2}])
def test_non_soccer_league_clears_soccer_points(league_type, points):
    data = {"name": "Non Soccer", "abbrev": "NS", "league_type": league_type, **points}
    if league_type == League.Type.RESCUE:
        data["rescue_subleague"] = RescueLeagueConfig.Subleague.LINE
    form = LeagueForm(data=data)
    assert form.is_valid(), form.errors
    assert [form.cleaned_data[f] for f in SCORING[:3]] == [None, None, None]


@pytest.fixture
def hours_tournament(tournament):
    tournament.day_starts_at, tournament.day_ends_at = datetime.time(9), datetime.time(17)
    tournament.save()
    template = tournament.schedule_template
    template.default_match_duration = datetime.timedelta(minutes=40)
    template.grid_anchor = datetime.time(9)
    template.save()
    return tournament


@pytest.mark.sweep
def test_an_older_page_cannot_turn_a_changed_default_into_an_override(hours_tournament):
    tournament = hours_tournament
    league = LeagueFactory(tournament=tournament)
    token = LeagueForm(instance=league, tournament=tournament)["token"].value()
    template = tournament.schedule_template
    template.default_match_duration = datetime.timedelta(minutes=45)
    template.save()
    form = LeagueForm(
        instance=league, tournament=tournament, data=_soccer(token=token, match_duration_minutes=40)
    )
    assert form.stale


@pytest.mark.sweep
def test_saving_the_filled_in_values_stores_nothing(hours_tournament):
    tournament = hours_tournament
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


@pytest.mark.sweep
def test_saving_untouched_suggested_hours_applies_them(tournament):
    tournament.day_starts_at = tournament.day_ends_at = None
    tournament.save()
    shown = LeagueForm(tournament=tournament)
    form = LeagueForm(
        tournament=tournament,
        data=_soccer(**{name: shown[name].value() for name in ("day_starts_at", "day_ends_at")}),
    )
    assert form.is_valid(), form.errors
    form.instance.tournament = tournament
    form.instance.order = 1
    league = form.save()
    league.refresh_from_db()
    assert (league.day_starts_at, league.day_ends_at) == (datetime.time(9), datetime.time(17))
    assert league.time_window().starts_at == datetime.time(9)
    assert league.time_window().ends_at == datetime.time(17)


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


@pytest.mark.sweep
@pytest.mark.parametrize("explicit", [False, True])
def test_league_hours_can_keep_or_restore_inheritance(hours_tournament, explicit):
    tournament = hours_tournament
    league = LeagueFactory(
        tournament=tournament,
        day_starts_at=datetime.time(9) if explicit else None,
        day_ends_at=datetime.time(17) if explicit else None,
    )
    shown = LeagueForm(instance=league, tournament=tournament)
    hours = {
        name: "" if explicit else shown[name].value() for name in ("day_starts_at", "day_ends_at")
    }
    form = LeagueForm(
        instance=league,
        tournament=tournament,
        data=_soccer(name=league.name, abbrev=league.abbrev, **hours),
    )
    assert form.is_valid(), form.errors
    form.save()
    league.refresh_from_db()
    assert (league.day_starts_at, league.day_ends_at) == (None, None)
    tournament.day_starts_at, tournament.day_ends_at = datetime.time(8), datetime.time(18)
    tournament.save()
    league.refresh_from_db()
    assert league.time_window().starts_at == datetime.time(8)
    assert league.time_window().ends_at == datetime.time(18)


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
    from core.league_catalog import BY_KEY, SOCCER_LEAGUES
    from core.setup.leagues import create_catalog_leagues

    form = LeagueForm()
    assert form.initial.get("goal_diff_cap", form.fields["goal_diff_cap"].initial) == 10
    assert [form.initial[f] for f in SCORING] == [3, 1, 0, 10]
    # Only a Superteam bye is not ten to nothing.
    assert {e.key for e in SOCCER_LEAGUES if e.bye_home_goals != 10} == {"soccer_superteam"}
    standard, superteam = create_catalog_leagues(
        tournament, [BY_KEY["soccer_vision"], BY_KEY["soccer_superteam"]]
    )
    assert (standard.goal_diff_cap, standard.bye_home_goals) == (10, 10)
    assert (superteam.goal_diff_cap, superteam.bye_home_goals) == (10, 3)
    for league in (standard, superteam):
        assert (league.points_win, league.points_draw, league.points_loss) == (3, 1, 0)
    assert superteam.catalog_key == "soccer_superteam"


# -- what the league plays comes first; the code is fixed once used (LF-004, LF-016) -------------


def test_a_league_in_use_keeps_its_code(league):
    form = LeagueForm(
        instance=league, in_use="In use: 1 team.", data=_soccer(name="Renamed", abbrev="XX")
    )
    assert form.fields["abbrev"].disabled
    assert "In use: 1 team." in form.fields["abbrev"].help_text
    assert form.is_valid(), form.errors
    league = form.save()
    assert (league.name, league.abbrev) == ("Renamed", "IR")  # the name stays editable
