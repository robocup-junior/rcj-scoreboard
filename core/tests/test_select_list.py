"""The team and region lists that opt in to static/js/select-list.js carry data-select-list.

The script itself is not browser-tested. These tests cover the markup it looks for.
"""

from types import SimpleNamespace

import pytest
from django import forms
from django.template.loader import render_to_string

from core.forms.mail import MailComposeForm
from core.forms.referee import RefereeConflictAddForm, RefereeForm
from core.forms.team import TeamForm
from core.models import Team
from core.tests.factories import LeagueFactory, StageFactory, TeamFactory, TournamentFactory
from core.widgets import SelectListCheckboxes, SelectListMultiple
from soccer.tests.factories import RefereeFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def tour():
    return TournamentFactory()


def _attr_count(html: str) -> int:
    return html.count("data-select-list")


def test_checkbox_widget_marks_the_wrapper_not_each_box(tour):
    league = LeagueFactory(tournament=tour)
    TeamFactory(league=league, name="Alpha")
    html = str(SelectListCheckboxes(choices=[(1, "Alpha")]).render("teams", [])).strip()
    assert _attr_count(html) == 1
    assert html.startswith("<div") and "data-select-list>" in html.split("\n")[0]
    assert 'type="checkbox"' in html and "Alpha" in html


def test_multiple_select_widget_carries_the_attribute():
    html = str(SelectListMultiple(choices=[("a", "A")]).render("regions", []))
    assert html.startswith("<select")
    assert "data-select-list" in html and "multiple" in html


def test_conflict_teams_on_referee_form_opts_in(tour):
    form = RefereeForm(tournament=tour)
    assert "data-select-list" in str(form["conflict_teams"])


def test_referee_conflict_add_form_opts_in(tour):
    referee = RefereeFactory(tournament=tour)
    TeamFactory(league=LeagueFactory(tournament=tour), name="Beta")
    form = RefereeConflictAddForm(referee=referee, can_see_reasons=False)
    html = str(form["teams"])
    assert "data-select-list" in html
    assert "Beta" in html


def test_mail_recipients_opt_in():
    form = MailComposeForm(teams=Team.objects.none())
    assert isinstance(form.fields["teams"].widget, forms.CheckboxSelectMultiple)
    assert "data-select-list" in str(form["teams"])


def test_team_form_other_regions_opts_in_and_keeps_its_options(tour):
    league = LeagueFactory(tournament=tour)
    form = TeamForm(league=league)
    html = str(form["other_regions"])
    assert "data-select-list" in html
    assert "<select" in html and 'size="6"' in html
    assert "multiple" in html


def test_referee_other_regions_opts_in(tour):
    form = RefereeForm(tournament=tour)
    html = str(form["other_regions"])
    assert "data-select-list" in html and "multiple" in html


def test_advance_pick_table_opts_in():
    html = render_to_string(
        "soccer/advance/_picks.html",
        {
            "choices": [],
            "plan": SimpleNamespace(choices=[], note=""),
            "league": SimpleNamespace(abbrev="A"),
            "source": SimpleNamespace(name="Src"),
        },
    )
    assert "<tbody data-select-list data-select-list-keep-order>" in html


def test_bench_and_bring_in_lists_opt_in():
    team = SimpleNamespace(pk=1, name="Gamma")
    preview = SimpleNamespace(
        bench_rows=[(team, False)],
        bring_candidates=[team],
        review=SimpleNamespace(brought=[], notices=[], benched=[]),
        proposal=SimpleNamespace(fills_count=0, dropped=[], later_rounds=[], match_count=0),
        rows=[],
        roster_teams=[],
        warnings=[],
    )
    html = render_to_string(
        "stage/_fixture_preview.html",
        {
            "plan": SimpleNamespace(preview=preview, fingerprint="x", current_round_index=0),
            "stage": SimpleNamespace(stage_type="group", pk=1),
            "league": SimpleNamespace(abbrev="A"),
            "caps": [],
        },
    )
    assert "<fieldset data-select-list>" in html
    assert 'id="bring-select"' in html and "data-select-list" in html


def test_rescue_team_lists_opt_in(tour):
    from rescue.forms import RescueScheduleGeneratorForm, RescueSurveyBuilderForm
    from rescue.reservations import RescueReservationBuilderForm

    league = LeagueFactory(tournament=tour, league_type="rescue")
    TeamFactory(league=league, name="Rescuers")
    stage = StageFactory(league=league)
    survey = RescueSurveyBuilderForm(tournament=tour)
    reservation = RescueReservationBuilderForm(tournament=tour)
    generator = RescueScheduleGeneratorForm(stage=stage)
    for form in (survey, reservation):
        assert isinstance(form.fields["teams"].widget, SelectListCheckboxes)
        assert _attr_count(str(form["teams"])) == 1
        assert "Rescuers" in str(form["teams"])
    assert isinstance(generator.fields["teams"].widget, SelectListMultiple)
    assert _attr_count(str(generator["teams"])) == 1
    assert "Rescuers" in str(generator["teams"])


def test_team_event_and_series_team_lists_opt_in(tour):
    from core.forms.team_event import SeriesForm, TeamEventForm

    league = LeagueFactory(tournament=tour)
    TeamFactory(league=league, name="Alpha")
    event = TeamEventForm(tournament=tour, leagues=[league], can_global=True, event=None)
    series = SeriesForm(tournament=tour, leagues=[league])
    for form in (event, series):
        assert isinstance(form.fields["teams"].widget, SelectListMultiple)
        html = str(form["teams"])
        assert _attr_count(html) == 1 and "Alpha" in html


def test_join_link_leagues_opt_in(tour):
    from core.views.join import JoinForm

    LeagueFactory(tournament=tour, name="Lightweight")
    form = JoinForm(tournament=tour)
    html = str(form["leagues"])
    assert _attr_count(html) == 1 and "Lightweight" in html


def test_checkbox_widget_renders_like_the_project_checkbox_group(tour):
    """Same Bootstrap rows as the default group; only the wrapper marker is added."""
    choices = [(1, "Alpha"), (2, "Beta")]
    plain = str(forms.CheckboxSelectMultiple(choices=choices).render("teams", [], {"id": "id_t"}))
    marked = str(SelectListCheckboxes(choices=choices).render("teams", [], {"id": "id_t"}))
    assert marked.replace(" data-select-list", "", 1) == plain
