import datetime

import pytest

from core.forms.field import FieldAvailabilityForm, FieldForm
from core.models import Field, League
from core.tests.factories import FieldFactory, LeagueFactory

pytestmark = pytest.mark.django_db


def test_field_form_stores_the_ticked_league_on_create():
    league = LeagueFactory()
    data = {"name": "Field 01", "short_name": "F1", "scope": "listed", "leagues": [league.pk]}
    form = FieldForm(data=data, league=league)
    assert form.is_valid(), form.errors
    field = form.save()
    assert field.tournament_id == league.tournament_id
    assert list(field.leagues.all()) == [league]


@pytest.mark.parametrize("offset_days,warning_count", [(0, 0)])
def test_availability_form_warns_outside_range_but_stays_valid(offset_days, warning_count):
    field = FieldFactory()
    date = field.tournament.start_date + datetime.timedelta(days=offset_days)
    form = FieldAvailabilityForm(
        data={"date": date.isoformat(), "starts_at": "09:00", "ends_at": "12:00"}, field=field
    )
    assert form.is_valid(), form.errors
    assert len(form.warnings) == warning_count
    if warning_count:
        assert "outside the tournament window" in form.warnings[0]


def test_availability_form_rejects_ends_at_not_after_starts_at():
    field = FieldFactory()
    form = FieldAvailabilityForm(
        data={
            "date": field.tournament.start_date.isoformat(),
            "starts_at": "12:00",
            "ends_at": "12:00",
        },
        field=field,
    )
    assert not form.is_valid()
    assert "ends_at" in form.errors


def _form(league, instance=None, **data):
    base = {"name": "Field 01", "short_name": "F1"}
    if instance is not None:
        base = {"name": instance.name, "short_name": instance.short_name}
    return FieldForm(data=base | data, instance=instance, league=league)


def test_create_pre_ticks_the_league_it_starts_from():
    league = LeagueFactory()
    LeagueFactory(tournament=league.tournament, abbrev="VIS")
    form = FieldForm(league=league)
    assert form["scope"].initial == "listed"
    assert form["leagues"].initial == [league.pk]


def test_edit_starts_from_the_stored_leagues():
    league = LeagueFactory()
    shared = FieldFactory(tournament=league.tournament)
    assert FieldForm(instance=shared, league=league)["scope"].initial == "any"
    vis = LeagueFactory(tournament=league.tournament, abbrev="VIS")
    shared.leagues.set([vis])
    form = FieldForm(instance=shared, league=league)
    assert form["scope"].initial == "listed"
    assert form["leagues"].initial == [vis.pk]


def test_any_league_stores_an_empty_set():
    league = LeagueFactory()
    field = FieldFactory(tournament=league.tournament)
    field.leagues.set([league])
    form = _form(league, instance=field, scope="any")
    assert form.is_valid(), form.errors
    form.save()
    assert not field.leagues.exists()


def test_any_league_ignores_ticked_leagues():
    league = LeagueFactory()
    field = FieldFactory(tournament=league.tournament)
    field.leagues.set([league])
    form = _form(league, instance=field, scope="any", leagues=[league.pk])
    assert form.is_valid(), form.errors
    form.save()
    assert not field.leagues.exists()


def test_listed_without_a_league_is_refused():
    form = _form(LeagueFactory(), scope="listed")
    assert not form.is_valid()
    assert "Tick at least one league" in form.errors["leagues"][0]


def test_leagues_of_another_tournament_are_not_offered():
    league = LeagueFactory()
    foreign = LeagueFactory()
    form = _form(league, scope="listed", leagues=[league.pk, foreign.pk])
    assert foreign not in form.fields["leagues"].queryset
    assert not form.is_valid()
    assert "leagues" in form.errors


def test_table_type_is_saved_and_defaults_to_other():
    league = LeagueFactory()
    typed = _form(league, scope="any", table_type="2v2")
    assert typed.is_valid(), typed.errors
    assert typed.save().table_type == "2v2"
    untyped = _form(league, scope="any", name="Field 02", short_name="F2")
    assert untyped.is_valid(), untyped.errors
    assert untyped.save().table_type == "other"


def test_edit_without_a_table_type_keeps_the_stored_one():
    league = LeagueFactory()
    field = FieldFactory(tournament=league.tournament, table_type="1v1")
    form = _form(league, instance=field, scope="any")
    assert form.is_valid(), form.errors
    assert form.save().table_type == "1v1"


def test_invalid_table_type_is_refused():
    form = _form(LeagueFactory(), scope="any", table_type="3v3")
    assert not form.is_valid()
    assert "table_type" in form.errors


def test_create_pre_ticks_the_leagues_of_the_fields_type():
    tournament = LeagueFactory().tournament
    sesk = LeagueFactory(tournament=tournament, abbrev="SESK", table_type="1v1")
    seir = LeagueFactory(tournament=tournament, abbrev="SEIR", table_type="1v1")
    LeagueFactory(tournament=tournament, abbrev="SIR", table_type="2v2")
    form = FieldForm(instance=Field(table_type="1v1"), tournament=tournament)
    assert set(form["leagues"].initial) == {sesk.pk, seir.pk}
    assert form["scope"].initial == "listed"


def test_edit_never_pre_ticks_by_type():
    tournament = LeagueFactory().tournament
    LeagueFactory(tournament=tournament, abbrev="SESK", table_type="1v1")
    field = FieldFactory(tournament=tournament, table_type="1v1")
    form = FieldForm(instance=field, tournament=tournament)
    assert form["scope"].initial == "any"
    assert form["leagues"].initial == []


def test_form_works_for_a_tournament_without_a_league_page():
    tournament = LeagueFactory().tournament
    sir = LeagueFactory(tournament=tournament, abbrev="SIR")
    form = FieldForm(
        data={
            "name": "Table 5",
            "short_name": "T5",
            "table_type": "2v2",
            "scope": "listed",
            "leagues": [sir.pk],
        },
        tournament=tournament,
    )
    assert form.is_valid(), form.errors
    field = form.save()
    assert field.tournament_id == tournament.pk
    assert list(field.leagues.all()) == [sir]
    assert form["scope"].initial == "any"


def test_checkboxes_carry_the_leagues_table_type():
    tournament = LeagueFactory().tournament
    LeagueFactory(tournament=tournament, abbrev="SESK", table_type="1v1")
    html = str(FieldForm(tournament=tournament)["leagues"])
    assert 'data-table-type="1v1"' in html


def test_new_field_from_a_leagues_page_starts_as_that_leagues_type():
    league = LeagueFactory(table_type="2v2")
    other = LeagueFactory(tournament=league.tournament, abbrev="VIS", table_type="2v2")
    form = FieldForm(tournament=league.tournament, league=league)
    assert form["table_type"].value() == "2v2"
    assert set(form["leagues"].initial) == {league.pk, other.pk}


def test_new_field_from_an_untyped_league_starts_as_other():
    league = LeagueFactory()
    assert FieldForm(tournament=league.tournament, league=league)["table_type"].value() == "other"


def test_other_table_type_pre_ticks_no_league():
    league = LeagueFactory(table_type="other")
    LeagueFactory(tournament=league.tournament, abbrev="VIS", table_type="other")
    form = FieldForm(instance=Field(table_type="other"), tournament=league.tournament)
    assert form["leagues"].initial == []
    assert form["scope"].initial == "any"


def test_other_table_type_from_a_league_page_ticks_only_that_league():
    league = LeagueFactory(table_type="other")
    LeagueFactory(tournament=league.tournament, abbrev="VIS", table_type="other")
    form = FieldForm(tournament=league.tournament, league=league)
    assert form["leagues"].initial == [league.pk]


@pytest.mark.parametrize("league_type", ["soccer", "rescue", "onstage"])
def test_opening_sport_comes_from_the_tournaments_leagues(league_type):
    league = LeagueFactory(league_type=league_type)
    form = FieldForm(tournament=league.tournament)
    assert form.fields["leagues"].widget.first_group == League.Type(league_type).label


def test_opening_sport_is_the_first_league_the_caller_may_use():
    soccer = LeagueFactory(league_type="soccer", abbrev="SIR", order=1)
    rescue = LeagueFactory(tournament=soccer.tournament, league_type="rescue", abbrev="RL", order=2)
    form = FieldForm(tournament=soccer.tournament, writable_leagues=[rescue])
    assert form.fields["leagues"].widget.first_group == "Rescue"


def test_any_league_fallback_counts_every_league_not_just_the_offered_ones():
    soccer = LeagueFactory(league_type="soccer", abbrev="SIR")
    rescue = LeagueFactory(tournament=soccer.tournament, league_type="rescue", abbrev="RL")
    field = FieldFactory(tournament=soccer.tournament)  # no leagues: any league
    form = FieldForm(
        data={
            "name": field.name,
            "short_name": field.short_name,
            "scope": "listed",
            "leagues": [soccer.pk],
        },
        instance=field,
        tournament=soccer.tournament,
        writable_leagues=[soccer],
    )
    assert form.is_valid(), form.errors
    assert form.removed_leagues() == [rescue]
