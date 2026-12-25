"""The shared test helpers (tests/helpers.py) whose mistakes other tests would not name."""

import pytest
from django.urls import NoReverseMatch, reverse

from core.tests.factories import TeamFactory
from documents.tests.factories import DocumentFactory
from rescue.tests.factories import RescueRunFactory
from tests.helpers import change, forms, tags, url


@pytest.mark.django_db
def test_url_reads_the_parameters_of_a_route_from_the_rows(stage):
    league, tournament = stage.league, stage.league.tournament
    team, document = TeamFactory(league=league), DocumentFactory(league=league)
    run = RescueRunFactory()
    where = {"slug": tournament.slug, "abbrev": league.abbrev}
    ran = run.stage
    for got, name, kwargs in (
        (url("people", tournament), "tournament:people", {"slug": tournament.slug}),
        (url("people", stage), "tournament:people", {"slug": tournament.slug}),
        (
            url("rescue:stage_run_edit", run),
            "rescue:stage_run_edit",
            {
                "slug": ran.league.tournament.slug,
                "abbrev": ran.league.abbrev,
                "pk": ran.pk,
                "run_pk": run.pk,
            },
        ),
        (url("team_schedule", team), "tournament:team_schedule", where | {"team_pk": team.pk}),
        (url("team_edit", team), "tournament:team_edit", where | {"pk": team.pk}),
        (
            url("documents:review_team", document, team),
            "documents:review_team",
            where | {"pk": document.pk, "team_pk": team.pk},
        ),
        (
            url("documents:review_team", team, document),
            "documents:review_team",
            where | {"pk": document.pk, "team_pk": team.pk},
        ),
        (
            url("team_edit", team, pk=7, abbrev="XX"),
            "tournament:team_edit",
            where | {"pk": 7, "abbrev": "XX"},
        ),
    ):
        assert got == reverse(name, kwargs=kwargs)
    assert url("people", tournament, query={"q": "a b"}).endswith("?q=a+b")
    for name, rows in (("team_edit", (tournament,)), ("no_such_page", (tournament,))):
        with pytest.raises(NoReverseMatch):
            url(name, *rows)


@pytest.mark.django_db
def test_change_refuses_a_name_the_row_does_not_have(tournament):
    assert change(tournament, name="Renamed") is tournament
    tournament.refresh_from_db()
    assert tournament.name == "Renamed"
    with pytest.raises(AttributeError, match="nmae"):
        change(tournament, nmae="Typo")


def test_a_form_posts_what_a_browser_would():
    page = """
    <input name="outside" value="1">
    <form id="a" action="/x"><input name="t" value="&lt;b&gt;"><input name="blank">
      <input type="checkbox" name="c" value="1" checked><input type="checkbox" name="c" value="2">
      <input type="checkbox" name="c" value="3" checked><input type="checkbox" name="on" checked>
      <input type="radio" name="r" value="1"><input type="radio" name="r" value="2" checked>
      <input name="off" value="1" disabled><input type="file" name="f">
      <fieldset disabled><input name="off2" value="1"></fieldset>
      <template><input name="row" value="1"></template>
      <select name="s"><option value="1">One<option value="2" selected>Two</select>
      <select name="first"><option>Red</option><option value="b">Blue</option></select>
      <select name="many" multiple><option value="1">One</option></select>
      <textarea name="area">
line &amp; <b></textarea>
      <button name="go" value="1">Go</button><button type="button" name="no">No</button>
    </form>
    <form id="b"></form><input name="late" value="1" form="b"><button form="b" name="save"></button>
    """
    [a, b] = forms(page)
    assert a.posts() == {
        "t": "<b>",
        "blank": "",
        "c": ["1", "3"],
        "on": "on",
        "r": "2",
        "s": "2",
        "first": "Red",
        "area": "line & <b>",
    }
    assert [button["name"] for button in a.buttons] == ["go"]
    assert b.posts() == {"late": "1"} and [button["name"] for button in b.buttons] == ["save"]
    assert a.inputs["off"] == "1" and "outside" not in a.inputs
    assert forms(page, action="/x")[0].attrs == a.attrs and forms(page, id="none") == []
    assert len(tags(page, "form")) == 2 and tags(page)[0] == (
        "input",
        {"name": "outside", "value": "1"},
    )
