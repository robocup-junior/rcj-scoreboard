"""Each receiving stage stores the places it takes from its source (#378)."""

import dataclasses
from types import SimpleNamespace as NS

import pytest
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone

from core.models import Stage, StageEntry
from core.tests.factories import (
    StageEntryFactory,
    StageFactory,
    StageRoundFactory,
    TeamFactory,
    UserFactory,
)
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    Match,
    SoccerStageConfig,
)
from soccer.results.place_overrides import set_qualify
from soccer.services.advance import advance_state
from soccer.services.auto_seed import auto_seed_from_source, selection_plan
from soccer.services.stage_source import expected_team_ids, source_status
from soccer.stages.intake import capacity, cut_for, group_lines, places_label, second_cut_for
from soccer.stages.run_state import get_stage_run_state
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory
from tests.facets import run_facets

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


@pytest.fixture
def swiss8(league):
    """A finished 8-team Swiss source (T1 > T2 > ... > T8) and its teams."""
    source = StageFactory(league=league, stage_type=STAGE_TYPE_SWISS, order=1, name="Swiss")
    SoccerStageConfigFactory(stage=source, swiss_rounds=1)
    teams = [TeamFactory(league=league, name=f"T{i}", start_number=i) for i in range(1, 9)]
    for team in teams:
        StageEntryFactory(stage=source, team=team)
    round_ = StageRoundFactory(stage=source, index=1)
    seq = 0
    for i, home in enumerate(teams):
        for away in teams[i + 1 :]:
            seq += 1
            MatchFactory(
                stage=source,
                sequence=seq,
                home_team=home,
                away_team=away,
                status=Match.Status.COMPLETED,
                home_goals=2,
                away_goals=0,
                home_points=3,
                away_points=0,
                reported_by=UserFactory(),
                reported_at=timezone.now(),
                stage_round=round_,
            )
    return source, teams


def _receiver(league, source, order, name, first, last, stage_type=STAGE_TYPE_SINGLE_ELIM, **kw):
    stage = StageFactory(league=league, stage_type=stage_type, order=order, name=name)
    config = {"se_bracket_size": 4} if stage_type == STAGE_TYPE_SINGLE_ELIM else {"rr_legs": 1}
    SoccerStageConfigFactory(
        stage=stage,
        seed_source_stage=source,
        takes_from_place=first,
        takes_to_place=last,
        **config,
        **kw,
    )
    return stage


def _names(stage):
    return [e.team.name for e in stage.entries.select_related("team").order_by("seed")]


def _withdraw(source, team):
    entry = StageEntry.objects.get(stage=source, team=team)
    entry.status = StageEntry.Status.WITHDRAWN
    entry.save()


def facet_receivers_cut_the_source_at_their_own_places_and_follow_the_hosts_picks(
    host_client, league, swiss8
):
    source, teams = swiss8
    assert cut_for(source) is None
    consolation = _receiver(league, source, 3, "Consolation", 5, 8)
    assert cut_for(source) == 8  # no receiver starts at 1: the first one decides
    run = get_stage_run_state(source)
    assert run.next_stage == consolation
    assert run.cut.capacity == 4
    assert run.cut.qualifying_team_ids == tuple(t.pk for t in teams[4:])
    assert set(run.cut.nonqualifying_team_ids) == {t.pk for t in teams[:4]}
    finals = _receiver(league, source, 2, "Finals", 1, 4)
    assert cut_for(source) == 4

    # The advance pick list pre-ticks the receiver's places.
    plan = selection_plan(consolation)
    assert [row.team.name for row in plan.suggested] == ["T5", "T6", "T7", "T8"]
    assert [c.team.name for c in plan.choices if c.ticked] == ["T5", "T6", "T7", "T8"]
    assert plan.note == ""
    # A receiver beyond the supply takes the teams there are.
    late = _receiver(league, source, 4, "Late", 7, 10, stage_type=STAGE_TYPE_ROUND_ROBIN)
    plan = selection_plan(late)
    assert [row.team.name for row in plan.suggested] == ["T7", "T8"]
    auto_seed_from_source(late)
    assert _names(late) == ["T7", "T8"]

    # Two receivers take their own places from one source; the host's ticks override the places.
    auto_seed_from_source(finals)
    assert _names(finals) == ["T1", "T2", "T3", "T4"]
    assert places_label(finals.soccer_config) == "places 1-4"
    assert places_label(consolation.soccer_config) == "places 5-8"
    chosen = [teams[i].pk for i in (0, 4, 5, 6)]  # T1 (outside 5-8) instead of T8
    auto_seed_from_source(consolation, selected_team_ids=chosen)
    assert _names(consolation) == ["T1", "T5", "T6", "T7"]

    # A withdrawal is not ticked.
    _withdraw(source, teams[1])
    plan = selection_plan(finals)
    assert [row.team.name for row in plan.suggested] == ["T1", "T3", "T4"]
    assert "4 qualify, 1 withdrawn (T2)" in plan.note
    # The host replaces T2 with the next ranked team: seeds still follow the standings.
    auto_seed_from_source(finals, selected_team_ids=[teams[i].pk for i in (0, 2, 3, 4)])
    assert _names(finals) == ["T1", "T3", "T4", "T5"]

    # Under-supply never blocks: the league page still offers advance with a hint.
    _withdraw(source, teams[0])
    _withdraw(source, teams[2])
    state = advance_state(Stage.objects.get(name="Finals"))
    assert state.is_eligible and "3 withdrawn" in state.plan.note
    page = reverse(
        "tournament:league_detail",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )
    html = host_client.get(page).content.decode()
    assert "advance/preview/" in html and "data-next-step-hint" in html
    assert "3 withdrawn" in html


def facet_the_teams_advance_entered_are_the_expected_ones(league, swiss8):
    """A13: an organizer's marks and a withdrawal decide who qualifies, on the Fixtures page too."""
    source, teams = swiss8
    finals = _receiver(league, source, 2, "Finals", 1, 4, stage_type=STAGE_TYPE_ROUND_ROBIN)
    set_qualify(source, teams[2], False, "Jury", UserFactory())
    set_qualify(source, teams[4], True, "Jury", UserFactory())
    _withdraw(source, teams[1])
    assert expected_team_ids(finals) == ({teams[i].pk for i in (0, 3, 4)}, source)
    status = source_status(finals)
    assert "Swiss has 3 teams for the 4 places" in status.notice
    auto_seed_from_source(finals)
    assert _names(finals) == ["T1", "T4", "T5"]
    assert source_status(finals).notice is None
    # Another team instead of one that qualified is still named.
    auto_seed_from_source(finals, selected_team_ids=[teams[i].pk for i in (0, 3, 5)])
    assert source_status(finals).notice


def _edit(host_client, league, stage, source, **extra):
    kwargs = {"slug": league.tournament.slug, "abbrev": league.abbrev, "pk": stage.pk}
    return host_client.post(
        reverse("tournament:stage_edit", kwargs=kwargs),
        {
            "name": stage.name,
            "stage_type": STAGE_TYPE_SINGLE_ELIM,
            "se_bracket_size": 4,
            "seed_source_stage": source.pk,
            **extra,
        },
    )


def facet_a_stage_edit_derives_its_places_and_the_reset_lists_the_pick_list(
    host_client, league, swiss8
):
    source, teams = swiss8
    finals = _receiver(league, source, 2, "Finals", 1, 2)
    assert _edit(host_client, league, finals, source).status_code == 302
    config = SoccerStageConfig.objects.get(stage=finals)
    assert (config.takes_from_place, config.takes_to_place, config.takes_left_out) == (1, 4, False)
    kwargs = {"slug": league.tournament.slug, "abbrev": league.abbrev, "pk": source.pk}
    page = host_client.get(reverse("tournament:stage_edit", kwargs=kwargs)).content.decode()
    assert "takes places 1-4" in page

    # A left-out tick takes the next places after the earlier stage; unticking puts it back.
    consolation = _receiver(league, source, 3, "Consolation", 1, 4)
    assert _edit(host_client, league, consolation, source, takes_left_out="on").status_code == 302
    config = SoccerStageConfig.objects.get(stage=consolation)
    assert (config.takes_from_place, config.takes_to_place, config.takes_left_out) == (5, 8, True)
    assert _edit(host_client, league, consolation, source).status_code == 302
    config.refresh_from_db()
    assert (config.takes_from_place, config.takes_to_place, config.takes_left_out) == (1, 4, False)
    # Without a source the tick is refused.
    kwargs = {"slug": league.tournament.slug, "abbrev": league.abbrev, "pk": finals.pk}
    response = host_client.post(
        reverse("tournament:stage_edit", kwargs=kwargs),
        {
            "name": "Finals",
            "stage_type": STAGE_TYPE_SINGLE_ELIM,
            "se_bracket_size": 4,
            "seed_source_stage": "",
            "takes_left_out": "on",
        },
    )
    assert response.status_code == 400
    assert SoccerStageConfig.objects.get(stage=finals).takes_to_place == 4
    assert _edit(host_client, league, consolation, source, takes_left_out="on").status_code == 302

    # The reset page lists the pick list with the places ticked; a plain post uses them, a post
    # with the host's ticks overrides them.
    url = reverse(
        "tournament:entry_populate_from_source",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev, "pk": consolation.pk},
    )
    body = host_client.get(url).content.decode()
    assert 'name="advance"' in body and 'name="selection"' in body
    assert body.count('aria-label="Advance') == 8
    assert body.count("checked") >= 4
    host_client.post(url)
    assert _names(consolation) == ["T5", "T6", "T7", "T8"]
    host_client.post(url, {"selection": "1", "advance": [teams[i].pk for i in (0, 5, 6, 7)]})
    assert _names(consolation) == ["T1", "T6", "T7", "T8"]


def facet_capacity_is_one_rule_for_knockouts_and_other_stages():
    rows = list(range(8))
    assert capacity(STAGE_TYPE_SINGLE_ELIM, 4, None, rows) == 4
    assert capacity(STAGE_TYPE_SINGLE_ELIM, 8, NS(takes_from_place=1, takes_to_place=4), rows) == 4
    assert capacity(STAGE_TYPE_SINGLE_ELIM, 4, NS(takes_from_place=5, takes_to_place=12), rows) == 4
    assert capacity("round_robin", None, NS(takes_from_place=5, takes_to_place=None), rows) == 4
    assert capacity("round_robin", None, NS(takes_from_place=1, takes_to_place=6), rows) == 6
    assert capacity("round_robin", None, None, rows) == 8


def facet_groups_are_cut_place_by_place():
    """``(sure, possible)`` places per group."""
    assert group_lines(4, {1: 4, 2: 4}) == {1: (2, 2), 2: (2, 2)}
    assert group_lines(4, {1: 3, 2: 3, 3: 3}) == {1: (1, 2), 2: (1, 2), 3: (1, 2)}
    assert group_lines(2, {1: 3, 2: 3, 3: 3}) == {1: (0, 1), 2: (0, 1), 3: (0, 1)}
    assert group_lines(6, {1: 6, 2: 2}) == {1: (4, 4), 2: (2, 2)}  # a full group sends no more
    assert group_lines(9, {1: 3, 2: 2}) == {1: (3, 3), 2: (2, 2)}


def facet_a_left_out_stage_draws_the_second_cut_line_after_its_last_place_and_its_row(
    league, swiss8
):
    source, _teams = swiss8
    _receiver(league, source, 2, "Finals", 1, 4)
    assert second_cut_for(source) is None
    _receiver(league, source, 3, "Consolation", 5, 8, takes_left_out=True)
    assert cut_for(source) == 4 and second_cut_for(source) == 8
    run = get_stage_run_state(source)
    assert run.cut.second_after == 8
    # The standings table marks the second line on the row below it.
    cut = dataclasses.replace(run.cut, second_after=6)
    html = render_to_string(
        "soccer/standings/_table.html", {"rows": run.standings_overall, "cut": cut}
    )
    assert html.count('data-cut="true"') == 1 and html.count('data-cut2="true"') == 1
    assert 'data-cut2="true"' not in render_to_string(
        "soccer/standings/_table.html", {"rows": run.standings_overall, "cut": run.cut}
    )


def test_the_stage_intake(client, host, host_client, league, swiss8):
    """Receiving stages take their places from a source: one source, each facet rolled back (run_facets), so the Swiss source is built once."""
    run_facets(
        locals(),
        facet_receivers_cut_the_source_at_their_own_places_and_follow_the_hosts_picks,
        facet_the_teams_advance_entered_are_the_expected_ones,
        facet_groups_are_cut_place_by_place,
        facet_a_stage_edit_derives_its_places_and_the_reset_lists_the_pick_list,
        facet_capacity_is_one_rule_for_knockouts_and_other_stages,
        facet_a_left_out_stage_draws_the_second_cut_line_after_its_last_place_and_its_row,
    )
