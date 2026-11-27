"""Each receiving stage stores the places it takes from its source (#378)."""

import pytest
from django.urls import reverse
from django.utils import timezone

from core.models import Stage, StageEntry, Team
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
from soccer.results.standings import compute
from soccer.services.advance import advance_state
from soccer.services.auto_seed import auto_seed_from_source, selection_plan
from soccer.stages.intake import capacity, cut_for, places_label, second_cut_for
from soccer.stages.run_state import get_stage_run_state
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory

pytestmark = pytest.mark.django_db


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


def test_two_receivers_take_their_own_places_from_one_swiss_source(league, swiss8):
    source, _teams = swiss8
    finals = _receiver(league, source, 2, "Finals", 1, 4)
    consolation = _receiver(league, source, 3, "Consolation", 5, 8)

    auto_seed_from_source(finals)
    auto_seed_from_source(consolation)

    assert _names(finals) == ["T1", "T2", "T3", "T4"]
    assert _names(consolation) == ["T5", "T6", "T7", "T8"]
    assert places_label(finals.soccer_config) == "places 1-4"
    assert places_label(consolation.soccer_config) == "places 5-8"


def test_the_source_cut_line_follows_the_receiver_that_starts_at_the_top(league, swiss8):
    source, _teams = swiss8
    assert cut_for(source) is None
    _receiver(league, source, 3, "Consolation", 5, 8)
    assert cut_for(source) == 8  # no receiver starts at 1: the first one decides
    _receiver(league, source, 2, "Finals", 1, 4)
    assert cut_for(source) == 4
    assert [row.qualifies for row in compute(source)] == [True] * 4 + [False] * 4


def test_run_state_cuts_each_receiver_at_its_own_places(league, swiss8):
    source, teams = swiss8
    consolation = _receiver(league, source, 2, "Consolation", 5, 8)
    run = get_stage_run_state(source)
    assert run.next_stage == consolation
    assert run.cut.capacity == 4
    assert run.cut.qualifying_team_ids == tuple(t.pk for t in teams[4:])
    assert set(run.cut.nonqualifying_team_ids) == {t.pk for t in teams[:4]}


def test_the_advance_pick_list_pre_ticks_the_receivers_places(league, swiss8):
    source, _teams = swiss8
    _receiver(league, source, 2, "Finals", 1, 4)
    consolation = _receiver(league, source, 3, "Consolation", 5, 8)

    plan = selection_plan(consolation)

    assert [row.team.name for row in plan.suggested] == ["T5", "T6", "T7", "T8"]
    ticked = [c.team.name for c in plan.choices if c.ticked]
    assert ticked == ["T5", "T6", "T7", "T8"]
    assert plan.note == ""


def test_a_withdrawal_in_the_places_is_not_ticked_and_the_host_can_pick_another(league, swiss8):
    source, teams = swiss8
    finals = _receiver(league, source, 2, "Finals", 1, 4)
    entry = StageEntry.objects.get(stage=source, team=teams[1])
    entry.status = StageEntry.Status.WITHDRAWN
    entry.save()

    plan = selection_plan(finals)
    assert [row.team.name for row in plan.suggested] == ["T1", "T3", "T4"]
    assert "4 qualify, 1 withdrawn (T2)" in plan.note

    # The host replaces T2 with the next ranked team: seeds still follow the standings.
    chosen = [teams[i].pk for i in (0, 2, 3, 4)]
    auto_seed_from_source(finals, selected_team_ids=chosen)
    assert _names(finals) == ["T1", "T3", "T4", "T5"]


def test_the_host_pick_list_overrides_the_places(league, swiss8):
    source, teams = swiss8
    consolation = _receiver(league, source, 2, "Consolation", 5, 8)
    # Tick T1 (a place outside 5-8) instead of T8.
    chosen = [teams[i].pk for i in (0, 4, 5, 6)]
    auto_seed_from_source(consolation, selected_team_ids=chosen)
    assert _names(consolation) == ["T1", "T5", "T6", "T7"]


def test_a_receiver_beyond_the_supply_takes_the_teams_there_are(league, swiss8):
    source, _teams = swiss8
    late = _receiver(league, source, 2, "Late", 7, 10, stage_type=STAGE_TYPE_ROUND_ROBIN)
    plan = selection_plan(late)
    assert [row.team.name for row in plan.suggested] == ["T7", "T8"]
    assert "fewer" not in plan.note.lower() or "2" in plan.note
    auto_seed_from_source(late)
    assert _names(late) == ["T7", "T8"]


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


def test_the_receiving_stage_derives_its_places_from_its_size(host_client, league, swiss8):
    source, _teams = swiss8
    finals = _receiver(league, source, 2, "Finals", 1, 2)
    assert _edit(host_client, league, finals, source).status_code == 302
    config = SoccerStageConfig.objects.get(stage=finals)
    assert (config.takes_from_place, config.takes_to_place, config.takes_left_out) == (1, 4, False)
    kwargs = {"slug": league.tournament.slug, "abbrev": league.abbrev, "pk": source.pk}
    page = host_client.get(reverse("tournament:stage_edit", kwargs=kwargs)).content.decode()
    assert "takes places 1-4" in page


def test_a_left_out_tick_takes_the_next_places_after_the_earlier_stage(host_client, league, swiss8):
    source, _teams = swiss8
    _receiver(league, source, 2, "Finals", 1, 4)
    consolation = _receiver(league, source, 3, "Consolation", 1, 4)
    assert _edit(host_client, league, consolation, source, takes_left_out="on").status_code == 302
    config = SoccerStageConfig.objects.get(stage=consolation)
    assert (config.takes_from_place, config.takes_to_place, config.takes_left_out) == (5, 8, True)
    # Unticking puts it back on the top places.
    assert _edit(host_client, league, consolation, source).status_code == 302
    config.refresh_from_db()
    assert (config.takes_from_place, config.takes_to_place, config.takes_left_out) == (1, 4, False)


def test_a_left_out_tick_without_a_source_is_refused(host_client, league, swiss8):
    source, _teams = swiss8
    finals = _receiver(league, source, 2, "Finals", 1, 4)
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


class TestUnderSupplyNeverBlocks:
    def test_the_league_page_still_offers_advance_with_a_hint(self, host_client, league, swiss8):
        source, teams = swiss8
        _receiver(league, source, 2, "Finals", 1, 4)
        for team in teams[:3]:
            entry = StageEntry.objects.get(stage=source, team=team)
            entry.status = StageEntry.Status.WITHDRAWN
            entry.save()
        state = advance_state(Stage.objects.get(name="Finals"))
        assert state.is_eligible and "3 withdrawn" in state.plan.note
        page = host_client.get(
            reverse(
                "tournament:league_detail",
                kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
            )
        ).content.decode()
        assert "advance/preview/" in page and "data-next-step-hint" in page
        assert "3 withdrawn" in page


class TestResetToSourcePickList:
    def _url(self, stage):
        return reverse(
            "tournament:entry_populate_from_source",
            kwargs={
                "slug": stage.league.tournament.slug,
                "abbrev": stage.league.abbrev,
                "pk": stage.pk,
            },
        )

    def test_the_page_lists_the_pick_list_with_the_places_ticked(self, host_client, league, swiss8):
        source, _teams = swiss8
        consolation = _receiver(league, source, 2, "Consolation", 5, 8)
        body = host_client.get(self._url(consolation)).content.decode()
        assert 'name="advance"' in body and 'name="selection"' in body
        assert body.count('aria-label="Advance') == 8
        assert body.count("checked") >= 4

    def test_a_plain_post_uses_the_pre_ticked_places(self, host_client, league, swiss8):
        source, _teams = swiss8
        consolation = _receiver(league, source, 2, "Consolation", 5, 8)
        host_client.post(self._url(consolation))
        assert _names(consolation) == ["T5", "T6", "T7", "T8"]

    def test_a_post_with_the_hosts_ticks_overrides_them(self, host_client, league, swiss8):
        source, teams = swiss8
        consolation = _receiver(league, source, 2, "Consolation", 5, 8)
        host_client.post(
            self._url(consolation),
            {"selection": "1", "advance": [teams[i].pk for i in (0, 5, 6, 7)]},
        )
        assert _names(consolation) == ["T1", "T6", "T7", "T8"]


def test_the_hint_names_how_many_qualify_of_the_places(league, swiss8):
    source, teams = swiss8
    _receiver(league, source, 2, "Finals", 1, 4)
    assert get_stage_run_state(source).fewer_qualify == ""
    for team in (teams[0], teams[2]):
        entry = StageEntry.objects.get(stage=source, team=team)
        entry.status = StageEntry.Status.WITHDRAWN
        entry.save()
    assert get_stage_run_state(source).fewer_qualify == "Fewer qualify than planned: 2 of 4."
    assert Team.objects.filter(league=league).count() == 8


def test_capacity_is_one_rule_for_knockouts_and_other_stages():
    from types import SimpleNamespace as NS

    rows = list(range(8))
    assert capacity(STAGE_TYPE_SINGLE_ELIM, 4, None, rows) == 4
    assert capacity(STAGE_TYPE_SINGLE_ELIM, 8, NS(takes_from_place=1, takes_to_place=4), rows) == 4
    assert capacity(STAGE_TYPE_SINGLE_ELIM, 4, NS(takes_from_place=5, takes_to_place=12), rows) == 4
    assert capacity("round_robin", None, NS(takes_from_place=5, takes_to_place=None), rows) == 4
    assert capacity("round_robin", None, NS(takes_from_place=1, takes_to_place=6), rows) == 6
    assert capacity("round_robin", None, None, rows) == 8


def test_a_left_out_stage_draws_the_second_cut_line_after_its_last_place(league, swiss8):
    source, _teams = swiss8
    _receiver(league, source, 2, "Finals", 1, 4)
    assert second_cut_for(source) is None
    _receiver(league, source, 3, "Consolation", 5, 8, takes_left_out=True)
    assert cut_for(source) == 4 and second_cut_for(source) == 8
    assert get_stage_run_state(source).cut.second_after == 8


def test_the_standings_table_marks_the_second_line_on_the_row_below_it(league, swiss8):
    import dataclasses

    from django.template.loader import render_to_string

    source, _teams = swiss8
    _receiver(league, source, 2, "Finals", 1, 4)
    run = get_stage_run_state(source)
    cut = dataclasses.replace(run.cut, second_after=6)
    html = render_to_string(
        "soccer/standings/_table.html", {"rows": run.standings_overall, "cut": cut}
    )
    assert html.count('data-cut="true"') == 1 and html.count('data-cut2="true"') == 1
    assert 'data-cut2="true"' not in render_to_string(
        "soccer/standings/_table.html", {"rows": run.standings_overall, "cut": run.cut}
    )
