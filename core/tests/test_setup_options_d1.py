"""W3-D1: setup options with default / changed markers, the volunteer switches only on
Join links, the one default playing time, the league form's Grid start and Hours."""

import datetime

import pytest
from django.urls import reverse

from core.calendar.default_hours import DEFAULT_DAY_END, DEFAULT_DAY_START
from core.forms.league import LeagueForm
from core.forms.tournament import TournamentCreateForm, TournamentUpdateForm
from core.tests.factories import LeagueFactory, UserFactory

pytestmark = pytest.mark.django_db

VOLUNTEER_SWITCHES = (
    "show_join_link_to_members",
    "accept_volunteer_requests",
    "volunteers_may_decide_requests",
)


def test_the_three_volunteer_switches_leave_the_settings_form(tournament):
    for form in (
        TournamentUpdateForm(instance=tournament),
        TournamentCreateForm(user=UserFactory(is_superuser=True)),
    ):
        assert not set(VOLUNTEER_SWITCHES) & set(form.fields)
        names = [field.name for _title, fields in form.sections for field in fields]
        assert not set(VOLUNTEER_SWITCHES) & set(names)


def test_the_volunteer_switches_stay_on_join_links_and_applications_settings(
    host_client, tournament
):
    html = "".join(
        host_client.get(
            reverse(f"tournament:{name}", kwargs={"slug": tournament.slug})
        ).content.decode()
        for name in ("join_links", "applications_settings")
    )
    for name in VOLUNTEER_SWITCHES:
        assert f'name="{name}"' in html
    assert "Show the join links to members" in html  # FU2-Q2 a
    assert "Show the referee join link to members" not in html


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


def test_the_default_roles_list_runs_rescue_onstage_then_soccer(tournament):
    form = TournamentUpdateForm(instance=tournament)
    groups = [label for label, _choices in form.fields["default_roles"].choices]
    assert groups == ["Rescue", "OnStage", "Soccer"]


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


def test_grid_start_sits_in_the_hours_block_of_the_league_form(host_client, tournament):
    league = LeagueFactory(tournament=tournament, league_type="soccer")
    url = reverse(
        "tournament:league_edit", kwargs={"slug": tournament.slug, "abbrev": league.abbrev}
    )
    html = host_client.get(url).content.decode()
    hours = html.index("<legend>Hours</legend>")
    timing = html.index("<legend>Match timing</legend>")
    assert hours < html.index('name="grid_anchor"') < timing
    assert 'name="match_duration_minutes"' in html[timing:]


def test_the_setup_template_has_one_ceremony_at_15_00_and_a_15_minute_transition():
    from core.setup import setup_templates

    template = setup_templates.load("rcj-standard")
    names = [block.name for block in template.blocks]
    assert "Award / closing ceremony" in names and "Awards ceremony" not in names
    award = next(b for b in template.blocks if b.name == "Award / closing ceremony")
    assert award.start == datetime.time(15, 0)
    assert template.hours == (DEFAULT_DAY_START, DEFAULT_DAY_END)
    assert template.soccer.transition_minutes == 15


def test_the_dashboard_has_no_setup_checklist_route():
    with pytest.raises(Exception):  # noqa: B017 (NoReverseMatch)
        reverse("tournament:setup_checklist_toggle", kwargs={"slug": "x"})
