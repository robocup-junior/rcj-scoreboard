import pytest

from core.forms.field import FieldForm
from core.tests.factories import FieldFactory, LeagueFactory, StageFactory
from soccer.tests.scheduling_helpers import scheduled_match

pytestmark = pytest.mark.django_db


def _form(field, *leagues, writable_leagues=None, **data):
    base = {"name": field.name, "short_name": field.short_name}
    return FieldForm(
        base | data | {"leagues": [lg.pk for lg in leagues]},
        instance=field,
        writable_leagues=writable_leagues,
    )


def test_the_form_stores_the_leagues_and_the_table_type(league, tournament):
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    field = FieldFactory(tournament=tournament, table_type="1v1")
    form = _form(field, league)
    assert form.is_valid(), form.errors
    form.save()
    assert list(field.leagues.all()) == [league]
    # No league ticked stores an empty set: any league.
    form = _form(field)
    assert form.is_valid(), form.errors
    form.save()
    assert not field.leagues.exists()
    # Leagues of another tournament or of another group are not offered.
    rescue = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    for stranger in (LeagueFactory(), rescue):
        form = _form(field, league, stranger)
        assert list(form.fields["leagues"].queryset) == [league]
        assert not form.is_valid()
        assert "leagues" in form.errors
    # The table type is saved; an edit without one keeps the stored one; an unknown one is refused.
    form = _form(field)
    assert form.is_valid(), form.errors
    assert form.save().table_type == "1v1"
    form = _form(field, table_type="2v2")
    assert form.is_valid(), form.errors
    assert form.save().table_type == "2v2"
    form = _form(field, table_type="3v3")
    assert not form.is_valid()
    assert "table_type" in form.errors


def test_narrowing_an_any_league_field_drops_leagues_that_are_not_offered_too(tournament):
    soccer = LeagueFactory(tournament=tournament, abbrev="SIR")
    other = LeagueFactory(tournament=tournament, abbrev="SLW")
    field = FieldFactory(tournament=tournament)
    match = scheduled_match(StageFactory(league=other), field=field)
    form = _form(field, soccer, writable_leagues=[soccer])
    assert not form.is_valid()
    assert match.code in form.errors["leagues"][0]
