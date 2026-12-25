"""A round robin with any number of legs (REQ-ST-003): a triple round robin can be set up."""

from collections import Counter

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.urls import reverse

from core.setup import wizard
from core.setup.apply_template import apply_template
from core.tests.factories import LeagueFactory, StageFactory, TeamFactory
from soccer.fixtures.generate import generate_fixtures
from soccer.fixtures.round_robin import _berger_pairings_for_group
from soccer.models import STAGE_TYPE_ROUND_ROBIN, Match, SoccerStageConfig
from soccer.stages import series
from soccer.stages.forms import StageForm
from soccer.stages.summary import fixture_summaries
from soccer.tests.factories import make_soccer_stage
from soccer.views.fixtures import build_plan
from tests.facets import run_facets

RR = STAGE_TYPE_ROUND_ROBIN


class _Seat:
    def __init__(self, seed):
        self.seed = seed


def _pairings(n, legs):
    seats = [_Seat(seed) for seed in range(1, n + 1)]
    return [(rnd, h.seed, a.seed) for rnd, h, a in _berger_pairings_for_group(seats, rr_legs=legs)]


@pytest.mark.sweep
@pytest.mark.parametrize("n", [2, 3, 4, 5, 6])
def test_three_legs_play_every_pair_three_times_and_swap_home_each_leg(n):
    pairs = _pairings(n, 3)
    per_leg = len(pairs) // 3
    leg_rounds = n - 1 if n % 2 == 0 else n
    assert {rnd for rnd, _, _ in pairs} == set(range(3 * leg_rounds))
    assert set(Counter(frozenset({h, a}) for _, h, a in pairs).values()) == {3}
    first, second, third = pairs[:per_leg], pairs[per_leg : 2 * per_leg], pairs[2 * per_leg :]
    assert second == [(rnd + leg_rounds, a, h) for rnd, h, a in first]
    assert third == [(rnd + 2 * leg_rounds, h, a) for rnd, h, a in first]


def facet_a_triple_round_robin_generates_and_summarises_its_matches():
    stage, _ = make_soccer_stage(entries=4, rr_legs=3)
    plan = build_plan(stage)
    assert (plan.preview.proposal.match_count, plan.preview.proposal.round_count) == (18, 9)
    format_row = next(p for p in plan.preconditions if p.label == "Round-robin format")
    assert format_row.status == "ok" and "3 times" in format_row.detail
    generate_fixtures(stage)
    matches = Match.objects.filter(stage=stage)
    assert matches.count() == 18
    assert (
        Counter(frozenset({m.home_team_id, m.away_team_id}) for m in matches).most_common(1)[0][1]
        == 3
    )
    assert fixture_summaries([stage])[stage.pk].round_count == 9


@pytest.mark.django_db
@pytest.mark.parametrize(("legs", "valid"), [(3, True), (10, True), (0, False), (11, False)])
def test_the_model_accepts_any_number_of_legs_within_the_bound(legs, valid):
    config = SoccerStageConfig(stage=StageFactory(stage_type=RR), rr_legs=legs)
    if valid:
        config.full_clean()
    else:
        with pytest.raises(ValidationError) as exc:
            config.full_clean()
        assert set(exc.value.message_dict) == {"rr_legs"}


def facet_the_database_stores_three_legs_and_refuses_zero():
    config = SoccerStageConfig.objects.create(stage=StageFactory(stage_type=RR), rr_legs=3)
    config.refresh_from_db()
    assert config.rr_legs == 3
    with pytest.raises(IntegrityError):
        SoccerStageConfig.objects.create(stage=StageFactory(stage_type=RR), rr_legs=0)


@pytest.mark.django_db
@pytest.mark.parametrize(("legs", "valid"), [(3, True), (11, False)])
def test_the_stage_form_takes_a_number_of_legs(legs, valid):
    data = {"name": "Groups", "stage_type": RR, "rr_legs": legs}
    form = StageForm(data=data, instance=StageFactory())
    assert form.is_valid() is valid
    assert ("rr_legs" in form.errors) is not valid


def facet_the_wizard_reads_a_typed_number_of_legs():
    post = {"s.SR.0.name": "League", "s.SR.0.kind": series.ROUND_ROBIN, "s.SR.0.legs": "3"}
    (row,) = series.parse_rows(post, "SR")
    assert row.legs == 3
    series.check([row])


@pytest.mark.parametrize("legs", [0, 11])
def test_the_wizard_refuses_legs_outside_the_bound(legs):
    row = series.Row(name="League", kind=series.GROUPS, groups=2, legs=legs)
    with pytest.raises(series.SeriesError, match="1 to 10 legs"):
        series.check([row])


def facet_the_wizard_saves_a_triple_round_robin_and_shows_it_again(host_client, tournament):
    apply_template(tournament)
    wizard.enable(tournament, steps={"basics": wizard.DONE})
    league = LeagueFactory(tournament=tournament, abbrev="SV")
    for seed in range(1, 5):
        TeamFactory(league=league, seed=seed)
    url = reverse("tournament:stage_series", kwargs={"slug": tournament.slug})
    data = {"s.SV.0.name": "League", "s.SV.0.kind": series.ROUND_ROBIN, "s.SV.0.legs": "3"}
    assert host_client.post(url, data).status_code == 302
    stage = league.stages.get()
    assert stage.soccer_config.rr_legs == 3
    assert stage.matches.count() == 18
    assert series.rows_for(league)[0].legs == 3
    html = host_client.get(url).content.decode()
    assert 'name="s.SV.0.legs" type="number" min="1" max="10" value="3"' in html


@pytest.mark.sweep
def test_the_round_robin_legs(client, host, host_client, tournament):
    """Round-robin legs: one world per facet, each rolled back (run_facets)."""
    run_facets(
        locals(),
        facet_a_triple_round_robin_generates_and_summarises_its_matches,
        facet_the_database_stores_three_legs_and_refuses_zero,
        facet_the_wizard_reads_a_typed_number_of_legs,
        facet_the_wizard_saves_a_triple_round_robin_and_shows_it_again,
    )
