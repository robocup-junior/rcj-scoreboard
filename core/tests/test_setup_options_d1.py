"""W3-D1: setup options with default / changed markers, the volunteer switches only on
Volunteer Accounts, the one default playing time, the league form's Grid start and Hours."""

import datetime

import pytest
from django.urls import reverse

from core.default_hours import DEFAULT_DAY_END, DEFAULT_DAY_START
from core.forms.tournament import LeagueForm, TournamentCreateForm
from core.tests.factories import UserFactory

pytestmark = pytest.mark.django_db


def test_setup_options_show_their_start_state_and_the_reset_button(host_client, tournament):
    html = host_client.get(
        reverse("tournament:edit", kwargs={"slug": tournament.slug})
    ).content.decode()
    assert "data-setup-options" in html and "data-opt-reset" in html
    assert "Reset all setup options to their defaults" in html
    assert "default: off" in html and "default: on" in html  # Public, self-added roles
    assert "default: all ticked, Host never" in html
    assert "Everything is at its default." in html
    assert "Hide the setup checklist" not in html


def test_the_create_form_shows_the_one_default_playing_time_filled_in(tournament):
    form = TournamentCreateForm(user=UserFactory(is_superuser=True))
    assert form.initial["day_starts_at"] == DEFAULT_DAY_START == datetime.time(9, 0)
    assert form.initial["day_ends_at"] == DEFAULT_DAY_END == datetime.time(17, 0)
    assert 'value="09:00"' in str(form["day_starts_at"])


def test_the_league_form_suggests_the_default_hours_when_the_tournament_has_none(tournament):
    tournament.day_starts_at = tournament.day_ends_at = None
    tournament.save()
    form = LeagueForm(tournament=tournament)
    assert form.initial["day_starts_at"] == DEFAULT_DAY_START
    assert form.initial["day_ends_at"] == DEFAULT_DAY_END
    assert form.suggested_window == (DEFAULT_DAY_START, DEFAULT_DAY_END)


def test_the_league_form_follows_the_tournament_hours_when_it_has_them(tournament):
    tournament.day_starts_at, tournament.day_ends_at = datetime.time(8, 0), datetime.time(16, 0)
    tournament.save()
    form = LeagueForm(tournament=tournament)
    assert form.initial["day_starts_at"] == datetime.time(8, 0)
    assert form.suggested_window is None
