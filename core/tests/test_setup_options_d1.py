"""W3-D1: setup options with default / changed markers, the volunteer switches only on
Join links, the one default playing time, the league form's Grid start and Hours."""

import datetime

import pytest
from django.urls import reverse

from core.calendar.default_hours import DEFAULT_DAY_END, DEFAULT_DAY_START
from core.forms.league import LeagueForm
from core.forms.tournament import TournamentCreateForm
from core.tests.factories import LeagueFactory, UserFactory

pytestmark = pytest.mark.django_db


def test_the_league_form_and_the_create_form_suggest_the_default_hours(host_client, tournament):
    form = TournamentCreateForm(user=UserFactory(is_superuser=True))
    assert form.initial["day_starts_at"] == DEFAULT_DAY_START == datetime.time(9, 0)
    assert form.initial["day_ends_at"] == DEFAULT_DAY_END == datetime.time(17, 0)
    assert 'value="09:00"' in str(form["day_starts_at"])
    # The league form suggests them when the tournament has none.
    tournament.day_starts_at = tournament.day_ends_at = None
    tournament.save()
    form = LeagueForm(tournament=tournament)
    assert form.initial["day_starts_at"] == DEFAULT_DAY_START
    assert form.initial["day_ends_at"] == DEFAULT_DAY_END
    assert form.suggested_window == (DEFAULT_DAY_START, DEFAULT_DAY_END)
    # It follows the tournament's hours when it has them.
    tournament.day_starts_at, tournament.day_ends_at = datetime.time(8, 0), datetime.time(16, 0)
    tournament.save()
    form = LeagueForm(tournament=tournament)
    assert form.initial["day_starts_at"] == datetime.time(8, 0)
    assert form.suggested_window is None
    # The rendered league form puts Grid start in the Hours block, before Match timing.
    league = LeagueFactory(tournament=tournament, league_type="soccer")
    url = reverse(
        "tournament:league_edit", kwargs={"slug": tournament.slug, "abbrev": league.abbrev}
    )
    html = host_client.get(url).content.decode()
    hours = html.index("<legend>Hours</legend>")
    timing = html.index("<legend>Match timing</legend>")
    assert hours < html.index('name="grid_anchor"') < timing, "Grid start sits in the Hours block"
    assert 'name="match_duration_minutes"' in html[timing:], "Match length sits under timing"
