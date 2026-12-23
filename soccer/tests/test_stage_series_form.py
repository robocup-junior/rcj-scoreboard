"""The Stages step, where soccer stages are made: names pre-filled from the type, the suggested
Swiss rounds, the Swiss round count checked at creation, an empty name refused, the intake each
stage is offered, and who may open it."""

import re

import pytest
from django.urls import reverse

from core.forms.stage import STAGE_NAME_HELP, StageForm
from core.setup import wizard
from core.tests.factories import LeagueFactory, StageEntryFactory, TeamFactory
from soccer.stages import series
from tests.facets import run_facets

pytestmark = pytest.mark.django_db


@pytest.fixture
def league(tournament):
    wizard.enable(tournament)
    return LeagueFactory(tournament=tournament, abbrev="SR", name="Soccer Rest")


def _url(tournament):
    return reverse("tournament:stage_series", kwargs={"slug": tournament.slug})


def _teams(league, n):
    return [TeamFactory(league=league, name=f"T{i}", seed=i) for i in range(1, n + 1)]


def _input(html, name):
    return re.search(rf'<input[^>]*name="{re.escape(name)}"[^>]*>', html).group(0)


# -- an empty name (OTHER-037) ------------------------------------------------------------------


def facet_a_new_stage_with_an_empty_name_is_refused_not_dropped(host_client, league):
    response = host_client.post(
        _url(league.tournament),
        {
            "save_league": "SR",
            "s.SR.0.name": "Swiss",
            "s.SR.0.kind": "swiss",
            "s.SR.0.rounds": "3",
            "s.SR.1.name": "",
            "s.SR.1.kind": "knockout",
            "s.SR.1.size": "4",
        },
    )
    assert response.status_code == 200
    assert "Stage 2: give the stage a name." in response.content.decode()
    assert not league.stages.exists()  # nothing saved, not even the named Swiss stage


# -- names pre-filled from the type (ST-055) ---------------------------------------------------


def facet_new_rows_are_named_after_their_type_and_the_name_says_what_a_stage_is(
    host_client, league
):
    html = host_client.get(_url(league.tournament)).content.decode()
    first = _input(html, "s.SR.0.name")
    assert 'value="Swiss"' in first and "data-stage-name-default" in first
    assert STAGE_NAME_HELP in html
    added = host_client.post(
        _url(league.tournament),
        {"save_league": "SR", "add_stage": "SR", "s.SR.0.name": "Swiss", "s.SR.0.kind": "swiss"},
    ).content.decode()
    assert 'value="Knockout"' in _input(added, "s.SR.1.name")


def facet_a_saved_stage_keeps_its_name_and_is_not_swapped(host_client, league):
    series.apply_series(league, [series.Row(name="Opening", kind=series.SWISS, rounds=3)])
    html = host_client.get(_url(league.tournament)).content.decode()
    assert "data-stage-name-default" not in _input(html, "s.SR.0.name")


def facet_the_stage_form_explains_the_name(league):
    assert StageForm(league=league).fields["name"].help_text == STAGE_NAME_HELP


# -- the suggested Swiss rounds (ST-058) ---------------------------------------------------------


def facet_the_wizard_suggests_5_rounds_without_teams(host_client, league):
    html = host_client.get(_url(league.tournament)).content.decode()
    assert 'placeholder="5"' in _input(html, "s.SR.0.rounds")


def facet_a_later_swiss_stage_is_suggested_the_rounds_for_the_teams_it_takes(league):
    _teams(league, 16)
    series.apply_series(
        league,
        [
            series.Row(name="Swiss", kind=series.SWISS),
            series.Row(name="Top 4", kind=series.SWISS, intake=series.BEST_N, n=4),
        ],
        with_teams=False,
    )
    first, later = league.stages.order_by("order")
    assert first.soccer_config.swiss_rounds == series.suggested_rounds(16)
    assert later.soccer_config.swiss_rounds == 3  # 4 teams: at most 3 rounds


def facet_wizard_uses_active_entries_in_a_saved_source(host_client, league):
    teams = _teams(league, 16)
    series.apply_series(league, [series.Row(name="First", rounds=3)], with_teams=False)
    first = league.stages.get()
    for team in teams[:4]:
        StageEntryFactory(stage=first, team=team)
    StageEntryFactory(stage=first, team=teams[4], status="withdrawn")
    data = {"s.SR.0.name": "First", "s.SR.0.id": first.pk, "s.SR.0.rounds": 3}
    url = _url(league.tournament)
    added = host_client.post(url, {**data, "add_stage": "SR"})
    final = _posted_rows(added)[1]
    assert (final.size, final.third) == ("2", False)

    data["s.SR.1.name"] = "Second"
    refused = host_client.post(url, {**data, "s.SR.1.rounds": 4})
    assert refused.context["sections"][0]["error"]
    host_client.post(url, data)
    assert league.stages.get(name="Second").soccer_config.swiss_rounds == 3


# -- the Swiss round count checked at creation (ST-057) -----------------------------------------


def facet_a_new_swiss_stage_with_too_many_rounds_is_refused():
    with pytest.raises(series.SeriesError, match="6 teams admits at most 5 rounds"):
        series.check([series.Row(name="Swiss", kind=series.SWISS, rounds=6)], team_count=6)
    series.check([series.Row(name="Swiss", kind=series.SWISS, rounds=5)], team_count=6)


def facet_a_later_swiss_stage_is_checked_before_the_league_has_teams():
    rows = [
        series.Row(name="Groups", kind=series.GROUPS, groups=2),
        series.Row(name="Top 2", kind=series.SWISS, rounds=4, intake=series.GROUP_TOP, n=2),
    ]
    with pytest.raises(series.SeriesError, match="Top 2: a Swiss stage with 4 teams"):
        series.check(rows)


def facet_the_wizard_refuses_too_many_swiss_rounds_on_save(host_client, league):
    _teams(league, 4)
    response = host_client.post(
        _url(league.tournament),
        {"save_league": "SR", "s.SR.0.name": "Swiss", "s.SR.0.kind": "swiss", "s.SR.0.rounds": "4"},
    )
    assert "4 teams admits at most 3 rounds" in response.content.decode()
    assert not league.stages.exists()


# -- the intake each stage is offered (ST-017) ---------------------------------------------------


@pytest.mark.parametrize(
    ("previous", "offered"),
    [(series.GROUPS, True), (series.SWISS, False), (series.ROUND_ROBIN, False)],
)
def test_top_k_of_each_group_is_accepted_only_after_a_group_phase(previous, offered):
    rows = [
        series.Row(name="First", kind=previous, rounds=3),
        series.Row(name="Next", kind=series.ROUND_ROBIN, intake=series.GROUP_TOP, n=2),
    ]
    if offered:
        series.check(rows)
    else:
        with pytest.raises(series.SeriesError, match="needs a group phase just before it"):
            series.check(rows)


# -- Add and Remove stay on the page until Save (F05) -------------------------------------------


def _posted_rows(response):
    return [item["row"] for item in response.context["sections"][0]["rows"]]


def facet_remove_drops_only_that_new_row_and_saves_nothing(host_client, league):
    series.apply_series(league, [series.Row(name="Opening", kind=series.SWISS, rounds=3)])
    saved = league.stages.get()
    response = host_client.post(
        _url(league.tournament),
        {
            "save_league": "SR",
            "remove_row": "SR.1",
            "s.SR.0.id": str(saved.pk),
            "s.SR.0.name": "Opening",
            "s.SR.0.kind": "swiss",
            "s.SR.0.rounds": "3",
            "s.SR.1.name": "Final",
            "s.SR.1.kind": "knockout",
            "s.SR.1.size": "2",
            "s.SR.2.name": "Extra",
            "s.SR.2.kind": "round_robin",
        },
    )
    assert response.status_code == 200
    assert [row.name for row in _posted_rows(response)] == ["Opening", "Extra"]
    assert list(league.stages.values_list("name", flat=True)) == ["Opening"]
    assert response.context["focus"] == "add-stage-SR"


def facet_remove_is_offered_on_new_rows_only_and_never_drops_a_saved_stage(host_client, league):
    series.apply_series(league, [series.Row(name="Opening", kind=series.SWISS, rounds=3)])
    saved = league.stages.get()
    post = {
        "save_league": "SR",
        "s.SR.0.id": str(saved.pk),
        "s.SR.0.name": "Opening",
        "s.SR.0.kind": "swiss",
    }
    html = host_client.post(_url(league.tournament), {**post, "add_stage": "SR"}).content.decode()
    assert 'name="remove_row" value="SR.1"' in html
    assert 'value="SR.0"' not in html
    response = host_client.post(_url(league.tournament), {**post, "remove_row": "SR.0"})
    assert [row.stage_id for row in _posted_rows(response)] == [saved.pk]
    assert league.stages.filter(pk=saved.pk).exists()


def facet_add_then_remove_keeps_the_last_round_tick_of_the_row_before(host_client, league):
    post = {
        "save_league": "SR",
        "s.SR.0.name": "Swiss",
        "s.SR.0.kind": "swiss",
        "s.SR.0.last_seen": "1",
        "s.SR.0.last": "1",
    }
    html = host_client.post(_url(league.tournament), {**post, "add_stage": "SR"}).content.decode()
    # Row 0 is no longer last: its tick rides along in hidden inputs, posted again by Remove.
    assert 'type="hidden"' in _input(html, "s.SR.0.last")
    assert 'value="1"' in _input(html, "s.SR.0.last")
    assert 'value="1"' in _input(html, "s.SR.0.last_seen")
    removed = {
        **post,
        "s.SR.1.name": "Final",
        "s.SR.1.kind": "knockout",
        "s.SR.1.size": "2",
        "remove_row": "SR.1",
    }
    response = host_client.post(_url(league.tournament), removed)
    assert [row.last for row in _posted_rows(response)] == [True]
    assert re.search(r'name="s\.SR\.0\.last"[^>]*checked', response.content.decode())


# -- the finals suggested after Swiss or round robin follow the teams (F06, X03) ---------------


@pytest.mark.parametrize(
    ("teams", "expected"),
    [
        (0, ("4", True)),  # not known yet: Semi-finals, Final and third place, as before
        (4, ("2", False)),
        (5, ("2", False)),  # up to 5: the Final, 1st v 2nd only
        (6, ("2", True)),
        (8, ("2", True)),  # 6 to 8: the Final and the third-place match, 3rd v 4th
        (9, ("4", True)),  # more: Semi-finals, Final and third-place match
    ],
)
def test_add_stage_after_swiss_suggests_the_finals_for_the_teams(teams, expected):
    row = series.next_row([series.Row(name="Swiss", kind=series.SWISS)], teams)
    assert (row.kind, row.size, series.third_for(row)) == (series.KNOCKOUT, *expected)


def facet_add_stage_after_a_round_robin_suggests_the_finals_a_swiss_would():
    # X03: 5 teams the Final, 6 the Final and the third-place match, 9 the bracket of 4.
    for teams in (5, 6, 9):
        rr = series.next_row([series.Row(name="RR", kind=series.ROUND_ROBIN)], teams)
        swiss = series.next_row([series.Row(name="Swiss", kind=series.SWISS)], teams)
        assert (rr.kind, rr.size, series.third_for(rr)) == (
            series.KNOCKOUT,
            swiss.size,
            series.third_for(swiss),
        )


def facet_add_stage_after_a_group_phase_still_suggests_the_bracket_of_4():
    row = series.next_row([series.Row(name="Groups", kind=series.GROUPS, groups=2)], 6)
    assert (row.kind, row.size, series.third_for(row)) == (series.KNOCKOUT, "4", True)


def facet_the_finals_after_a_later_swiss_follow_the_teams_it_plays_with():
    rows = [
        series.Row(name="Round robin", kind=series.ROUND_ROBIN),
        series.Row(name="Swiss", kind=series.SWISS, n=6),
    ]
    row = series.next_row(rows, 20)
    assert (row.size, series.third_for(row)) == ("2", True)


def facet_add_stage_on_the_page_uses_the_league_teams(host_client, league):
    _teams(league, 7)
    response = host_client.post(
        _url(league.tournament),
        {"save_league": "SR", "add_stage": "SR", "s.SR.0.name": "Swiss", "s.SR.0.kind": "swiss"},
    )
    added = _posted_rows(response)[1]
    assert (added.size, series.third_for(added)) == ("2", True)


# -- who may open it: whoever configures a soccer league (E-04) -------------------------------


def facet_the_soccer_committee_makes_its_stages_on_the_stages_step(client_for, league):
    committee = client_for("soccer.committee")
    assert committee.get(_url(league.tournament)).status_code == 200
    response = committee.post(
        _url(league.tournament),
        {"save_league": "SR", "s.SR.0.name": "Swiss", "s.SR.0.kind": "swiss", "s.SR.0.rounds": "3"},
    )
    assert response.status_code == 302
    assert list(league.stages.values_list("name", flat=True)) == ["Swiss"]


@pytest.mark.sweep
def test_the_stages_step(client, host, host_client, league, client_for):
    """The Stages step: one league per facet, each rolled back (run_facets), so the fixtures are paid for once."""
    run_facets(
        locals(),
        facet_a_new_stage_with_an_empty_name_is_refused_not_dropped,
        facet_new_rows_are_named_after_their_type_and_the_name_says_what_a_stage_is,
        facet_a_saved_stage_keeps_its_name_and_is_not_swapped,
        facet_the_stage_form_explains_the_name,
        facet_the_wizard_suggests_5_rounds_without_teams,
        facet_a_later_swiss_stage_is_suggested_the_rounds_for_the_teams_it_takes,
        facet_wizard_uses_active_entries_in_a_saved_source,
        facet_a_new_swiss_stage_with_too_many_rounds_is_refused,
        facet_a_later_swiss_stage_is_checked_before_the_league_has_teams,
        facet_the_wizard_refuses_too_many_swiss_rounds_on_save,
        facet_remove_drops_only_that_new_row_and_saves_nothing,
        facet_remove_is_offered_on_new_rows_only_and_never_drops_a_saved_stage,
        facet_add_then_remove_keeps_the_last_round_tick_of_the_row_before,
        facet_add_stage_after_a_round_robin_suggests_the_finals_a_swiss_would,
        facet_add_stage_after_a_group_phase_still_suggests_the_bracket_of_4,
        facet_the_finals_after_a_later_swiss_follow_the_teams_it_plays_with,
        facet_add_stage_on_the_page_uses_the_league_teams,
        facet_the_soccer_committee_makes_its_stages_on_the_stages_step,
    )
