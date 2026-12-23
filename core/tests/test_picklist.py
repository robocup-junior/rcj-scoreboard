"""The pick list (core.web.widgets.PickList, static/js/picklist.js): markup and POST round-trip.

The script itself is not unit-tested; these tests cover the markup it works on and the form shapes.
"""

import re
from types import SimpleNamespace

import pytest
from django import forms
from django.http import QueryDict
from django.template.loader import render_to_string

from core.forms.mail import MailComposeForm
from core.forms.referee import RefereeCardForm
from core.forms.team import TeamForm
from core.models import Team
from core.tests.factories import LeagueFactory, StageFactory, TeamFactory, TournamentFactory
from core.web.widgets import PickGroup, PickList
from soccer.tests.factories import RefereeFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def tour():
    return TournamentFactory()


@pytest.mark.sweep
def test_flat_list_is_checkboxes_in_given_order_and_never_a_select():
    html = str(PickList(choices=[(2, "Beta"), (1, "Alpha")]).render("teams", ["1"]))
    assert "data-picklist" in html and "<select" not in html
    assert html.index("Beta") < html.index("Alpha")
    assert html.count('type="checkbox"') == 2 and html.count("checked") == 1


@pytest.mark.sweep
def test_groups_nest_two_levels_with_counts():
    choices = [
        (
            PickGroup("Soccer"),
            [(PickGroup("Soccer Entry (SE)"), [(1, "Kickbots"), (2, "RoboRats")])],
        ),
        (PickGroup("Rescue"), [(3, "Finders")]),
    ]
    html = str(PickList(choices=choices).render("teams", ["2"]))
    assert html.count("data-pl-group") == 3
    assert 'data-depth="1"' in html
    assert html.count("1 of 2") == 2 and "0 of 1" in html
    assert html.index("Soccer Entry") < html.index("RoboRats") < html.index("Rescue")


@pytest.mark.sweep
def test_value_mode_groups_are_values_and_cover_their_rows():
    choices = [(PickGroup("Soccer Entry (SE)", "league:7"), [(1, "Kickbots")])]
    html = str(PickList(choices=choices, group="value").render("who", ["league:7"]))
    assert 'name="who" value="league:7"' in html and "via Soccer Entry (SE)" in html
    assert 'data-group="value"' in html
    all_mode = str(PickList(choices=choices).render("who", []))
    assert 'value="league:7"' not in all_mode


def test_post_round_trip_keeps_the_plain_shape():
    class F(forms.Form):
        teams = forms.MultipleChoiceField(
            choices=[(PickGroup("A"), [("1", "x"), ("2", "y")]), (PickGroup("B"), [("3", "z")])],
            widget=PickList,
        )

    form = F(QueryDict("teams=1&teams=3"))
    assert form.is_valid() and form.cleaned_data["teams"] == ["1", "3"]
    assert 'value="1"' in str(F(QueryDict("teams=1"))["teams"]) and "checked" in str(
        F(QueryDict("teams=1"))["teams"]
    )


def _team_form(*, required):
    class F(forms.Form):
        team = forms.ModelChoiceField(
            Team.objects.order_by("name"),
            required=required,
            blank=not required,  # Django drops empty_label for a radio widget otherwise
            empty_label="None",
            widget=PickList(single=True, group_by=lambda t: t.league.name),
        )

    return F


def _checked_in(html):
    return re.findall(r'value="([^"]*)"[^>]*checked', html)


def _checked(widget, value):
    return _checked_in(widget.render("f", value))


@pytest.mark.sweep
def test_a_plain_single_list_without_an_empty_choice_ticks_its_first_row_like_a_select():
    choices = [("a", "A"), ("b", "B")]
    required = PickList(single=True, choices=choices)
    required.is_required = True
    assert _checked(required, None) == ["a"]
    assert _checked(required, "b") == ["b"]  # a current value wins
    optional = PickList(single=True, choices=choices)  # a select without a blank option, too
    assert _checked(optional, None) == ["a"]
    empty = PickList(single=True, choices=choices, start_empty=True)
    empty.is_required = True
    assert _checked(empty, None) == [] and _checked(empty, "b") == ["b"]


@pytest.mark.sweep
def test_a_single_list_with_a_placeholder_choice_starts_with_nothing_ticked():
    from django.template import Context, Template

    class F(forms.Form):
        region = forms.ChoiceField(
            choices=[("", "Choose a region"), ("de", "Germany")],
            widget=PickList(single=True, label="Region"),
        )

    form = F()
    html = str(form["region"])
    assert _checked_in(html) == [] and not form.is_valid()  # a select showed the placeholder
    assert "region" in F({}).errors  # nothing posted: required
    assert _checked_in(str(F({})["region"])) == []  # and the re-render guesses nothing
    tag = Template('{% load picklist_tags %}{% picklist "q" pairs single=True label="Q" %}').render(
        Context({"pairs": [("yes", "Yes"), ("no", "No")]})
    )
    assert _checked_in(tag) == []  # a template list starts empty unless it passes selected


@pytest.mark.sweep
def test_a_single_list_with_a_none_row_starts_on_none_and_a_multi_list_on_nothing():
    with_none = PickList(single=True, choices=[("", "None"), ("a", "A")])
    assert _checked(with_none, None) == [] or _checked(with_none, None) == [""]
    assert "a" not in _checked(with_none, None)
    assert _checked(with_none, "a") == ["a"]
    multi = PickList(choices=[("a", "A"), ("b", "B")])
    assert _checked(multi, None) == []


@pytest.mark.sweep
def test_single_mode_template_tag_takes_one_selected_value():
    from django.template import Context, Template

    html = Template(
        '{% load picklist_tags %}{% picklist "lg" pairs selected="SE" single=True label="League" %}'
    ).render(Context({"pairs": [("SE", "Soccer Entry (SE)"), ("RL", "Rescue Line (RL)")]}))
    assert 'role="radiogroup" aria-label="League"' in html
    assert re.search(r'value="SE"[^>]*checked', html) and html.count("checked") == 1


@pytest.mark.sweep
def test_first_group_is_listed_first():
    choices = [(PickGroup("Rescue"), [(1, "a")]), (PickGroup("Soccer"), [(2, "b")])]
    html = str(PickList(choices=choices, first_group="Soccer").render("l", []))
    assert html.index("Soccer") < html.index("Rescue")


@pytest.mark.sweep
def test_template_tag_renders_outside_a_form():
    html = render_to_string_tag()
    assert "data-picklist" in html and 'data-team=""' in html and "Kickbots" in html


def render_to_string_tag():
    from django.template import Context, Template

    return Template(
        '{% load picklist_tags %}{% picklist "teams" groups selected=ids option_attrs=attrs id="t" %}'
    ).render(
        Context(
            {
                "groups": [(PickGroup("SE"), [(1, "Kickbots")])],
                "ids": [1],
                "attrs": {"data-team": ""},
            }
        )
    )


def test_mail_recipients_are_grouped_by_league():
    form = MailComposeForm(teams=Team.objects.none())
    assert isinstance(form.fields["teams"].widget, PickList)
    assert "data-picklist" in str(form["teams"])


@pytest.mark.sweep
def test_advance_pick_table_opts_in_and_keeps_its_order():
    html = render_to_string(
        "soccer/advance/_picks.html",
        {
            "choices": [],
            "plan": SimpleNamespace(choices=[], note=""),
            "league": SimpleNamespace(abbrev="A"),
            "source": SimpleNamespace(name="Src"),
        },
    )
    assert "<tbody data-picklist" in html


@pytest.mark.sweep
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
    assert "<fieldset data-picklist" in html
    assert 'id="bring-select"' in html and 'name="bring"' in html and "<select" not in html


@pytest.mark.sweep
def test_single_mode_is_radios_with_one_pk_and_an_optional_none_row(tour):
    league = LeagueFactory(tournament=tour, name="Soccer Entry")
    alpha, beta = TeamFactory(league=league, name="Alpha"), TeamFactory(league=league, name="Beta")
    F = _team_form(required=True)
    html = str(F(initial={"team": alpha.pk})["team"])
    assert 'role="radiogroup"' in html and "Soccer Entry" in html
    # Two team rows: no "none" row (required) and no heading tick (single).
    assert html.count('type="radio"') == 2 and 'type="checkbox"' not in html
    assert re.search(rf'value="{alpha.pk}"[^>]*checked', html) and html.count("checked") == 1

    form = F(QueryDict(f"team={beta.pk}"))
    assert form.is_valid() and form.cleaned_data["team"] == beta
    # The new pick replaces the old one.
    again = str(form["team"])
    assert re.search(rf'value="{beta.pk}"[^>]*checked', again) and again.count("checked") == 1
    assert not F(QueryDict("")).is_valid()
    # A required list of model objects starts empty and says required.
    assert _checked_in(str(F()["team"])) == []
    assert _checked_in(str(F({})["team"])) == []  # the re-render ticks nothing either

    # An optional one has a none row that clears.
    F = _team_form(required=False)
    html = str(F()["team"])
    assert re.search(r'value=""[^>]*checked', html) and ">None</label>" in html
    form = F(QueryDict(f"team={alpha.pk}"))
    assert form.is_valid() and form.cleaned_data["team"] == alpha
    form = F(QueryDict("team="), initial={"team": alpha.pk})
    assert form.is_valid() and form.cleaned_data["team"] is None


@pytest.mark.sweep
def test_the_forms_that_use_a_pick_list(tour):
    from core.forms.join import VolunteerForm
    from core.forms.team_event import AddEventsForm, EditEventForm
    from core.models import JoinLink
    from core.tests.factories import FieldFactory
    from rescue.forms import RescueScheduleGeneratorForm

    referee = RefereeFactory(tournament=tour)
    card = RefereeCardForm(tournament=tour, instance=referee)
    assert "data-picklist" in str(card["conflict_teams"])
    assert "data-picklist" in str(card["other_regions"])

    league = LeagueFactory(tournament=tour, name="Soccer Entry", abbrev="SE")
    TeamFactory(league=league, name="RoboRats")
    html = str(MailComposeForm(teams=Team.objects.filter(league__tournament=tour))["teams"])
    assert "Soccer Entry (SE)" in html and "RoboRats" in html
    html = str(TeamForm(league=league)["other_regions"])
    assert "data-picklist" in html and "<select" not in html

    rescue = LeagueFactory(tournament=tour, league_type="rescue", name="Rescue Line", abbrev="RL")
    TeamFactory(league=rescue, name="Rescuers")
    form = RescueScheduleGeneratorForm(stage=StageFactory(league=rescue))
    assert isinstance(form.fields["teams"].widget, PickList)
    html = str(form["teams"])
    assert "data-picklist" in html and "Rescuers" in html

    # The event forms offer the audience tree and a pick list of tables, headed by rooms first,
    # then the leagues, and always searchable.
    pitch = FieldFactory(tournament=tour, name="Field 1")
    pitch.leagues.set([league])
    FieldFactory(tournament=tour, group="room", name="Room A", short_name="Room A")
    edit = EditEventForm(tournament=tour, leagues=[league], can_global=True, event=None)
    add = AddEventsForm(tournament=tour, leagues=[league], can_global=True)
    for form in (edit, add):
        assert isinstance(form.fields["tables"].widget, PickList)
        html = str(form["audience"])
        assert "data-picklist" in html and "RoboRats" in html and "Soccer Entry (SE)" in html
    html = str(add["tables"])
    assert re.search(r"data-search[ >]", html) and 'data-name="tables"' in html
    assert html.index("Spaces &amp; Rooms") < html.index("Room A") < html.index("Soccer Entry")
    assert html.index("Soccer Entry") < html.index("Field 1")
    assert "(Room" not in html and "(Soccer" not in html
    plain = str(PickList(choices=[(1, "a")]).render("l", []))
    assert not re.search(r"data-search[ >]", plain)

    # The join link's leagues are a pick list.
    link = JoinLink.create_for(tour)
    html = str(VolunteerForm(tournament=tour, join_link=link)["leagues"])
    assert "data-picklist" in html and "Soccer Entry" in html
