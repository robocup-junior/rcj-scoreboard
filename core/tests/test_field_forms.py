import pytest

from core.forms.field import FieldForm
from core.models import Field
from core.tests.factories import FieldFactory, LeagueFactory, TournamentFactory

pytestmark = pytest.mark.django_db


def _form(league, instance=None, **data):
    base = {"name": "Form 1", "short_name": "F1"}
    if instance is not None:
        base = {"name": instance.name, "short_name": instance.short_name}
    return FieldForm(data=base | data, instance=instance, league=league)


@pytest.mark.sweep
def test_the_form_stores_the_leagues_and_the_table_type(league, tournament):
    # A ticked league is stored on create, and the form starts from the league it is opened from.
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    vis = LeagueFactory(tournament=tournament, abbrev="VIS")
    form = FieldForm(league=league)
    assert form["scope"].initial == "listed"
    assert form["leagues"].initial == [league.pk]
    data = {"name": "Form 1", "short_name": "F1", "scope": "listed", "leagues": [league.pk]}
    form = FieldForm(data=data, league=league)
    assert form.is_valid(), form.errors
    field = form.save()
    assert field.tournament_id == league.tournament_id
    assert list(field.leagues.all()) == [league]
    # An edit starts from the stored leagues.
    shared = FieldFactory(tournament=tournament)
    assert FieldForm(instance=shared, league=league)["scope"].initial == "any"
    shared.leagues.set([vis])
    form = FieldForm(instance=shared, league=league)
    assert form["scope"].initial == "listed"
    assert form["leagues"].initial == [vis.pk]
    # Any league stores an empty set, and ignores ticked leagues.
    field.leagues.set([league])
    form = _form(league, instance=field, scope="any")
    assert form.is_valid(), form.errors
    form.save()
    assert not field.leagues.exists()
    field.leagues.set([league])
    form = _form(league, instance=field, scope="any", leagues=[league.pk])
    assert form.is_valid(), form.errors
    form.save()
    assert not field.leagues.exists()
    # Listed without a league is refused, and leagues of another tournament are not offered.
    form = _form(league, scope="listed")
    assert not form.is_valid()
    assert "Tick at least one league" in form.errors["leagues"][0]
    foreign = LeagueFactory()
    form = _form(league, scope="listed", leagues=[league.pk, foreign.pk])
    assert foreign not in form.fields["leagues"].queryset
    assert not form.is_valid()
    assert "leagues" in form.errors
    # The table type is saved and defaults to other; an edit without one keeps the stored one;
    # an unknown one is refused.
    typed = _form(league, scope="any", name="Form 2", short_name="F2", table_type="2v2")
    assert typed.is_valid(), typed.errors
    assert typed.save().table_type == "2v2"
    untyped = _form(league, scope="any", name="Form 3", short_name="F3")
    assert untyped.is_valid(), untyped.errors
    assert untyped.save().table_type == "other"
    stored = FieldFactory(tournament=tournament, table_type="1v1")
    form = _form(league, instance=stored, scope="any")
    assert form.is_valid(), form.errors
    assert form.save().table_type == "1v1"
    form = _form(league, scope="any", table_type="3v3", name="Form 4", short_name="F4")
    assert not form.is_valid()
    assert "table_type" in form.errors


def test_the_form_pre_ticks_the_leagues_of_the_fields_type(league, tournament):
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    sesk = LeagueFactory(tournament=tournament, abbrev="SESK", table_type="1v1")
    seir = LeagueFactory(tournament=tournament, abbrev="SEIR", table_type="1v1")
    LeagueFactory(tournament=tournament, abbrev="SIR", table_type="2v2")
    form = FieldForm(instance=Field(table_type="1v1"), tournament=tournament)
    assert set(form["leagues"].initial) == {sesk.pk, seir.pk}
    assert form["scope"].initial == "listed"
    assert 'data-table-type="1v1"' in str(form["leagues"])  # the checkboxes carry the type
    # An edit never pre-ticks by type.
    field = FieldFactory(tournament=tournament, table_type="1v1")
    form = FieldForm(instance=field, tournament=tournament)
    assert form["scope"].initial == "any"
    assert form["leagues"].initial == []
    # A new field from a league's page starts as that league's type, with the leagues of the type.
    typed = LeagueFactory(tournament=tournament, abbrev="TT", table_type="2v2")
    form = FieldForm(tournament=tournament, league=typed)
    assert form["table_type"].value() == "2v2"
    assert set(form["leagues"].initial) == {typed.pk, tournament.leagues.get(abbrev="SIR").pk}
    # Other pre-ticks no league, or only the league the form is opened from.
    league.table_type = "other"
    league.save()
    LeagueFactory(tournament=tournament, abbrev="OT", table_type="other")
    form = FieldForm(instance=Field(table_type="other"), tournament=tournament)
    assert form["leagues"].initial == []
    assert form["scope"].initial == "any"
    form = FieldForm(tournament=tournament, league=league)
    assert form["table_type"].value() == "other"
    assert form["leagues"].initial == [league.pk]


def test_the_form_works_without_a_league_page_and_makes_a_location_of_the_leagues_kind():
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    tournament = TournamentFactory()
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
    # A league page form makes a location of the league's kind, and offers leagues of that kind.
    for league_type, group in (("soccer", "soccer"), ("rescue", "rescue"), ("onstage", "other")):
        tournament = TournamentFactory()
        league = LeagueFactory(tournament=tournament, league_type=league_type, abbrev="AA")
        LeagueFactory(
            tournament=tournament,
            abbrev="ZZ",
            league_type="soccer" if league_type != "soccer" else "rescue",
        )
        form = FieldForm(tournament=tournament, league=league)
        assert form.instance.group == group, league_type
        assert list(form.fields["leagues"].queryset) == [league], league_type
    # The any-league fallback counts every league of the group, not just the offered ones.
    tournament = TournamentFactory()
    soccer = LeagueFactory(tournament=tournament, league_type="soccer", abbrev="SIR")
    other = LeagueFactory(tournament=tournament, league_type="soccer", abbrev="SLW")
    LeagueFactory(tournament=tournament, league_type="rescue", abbrev="RL")
    field = FieldFactory(tournament=tournament)  # no leagues: any soccer league
    form = FieldForm(
        data={
            "name": field.name,
            "short_name": field.short_name,
            "scope": "listed",
            "leagues": [soccer.pk],
        },
        instance=field,
        tournament=tournament,
        writable_leagues=[soccer],
    )
    assert form.is_valid(), form.errors
    assert form.removed_leagues() == [other]
