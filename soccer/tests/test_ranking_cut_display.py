"""Configured group ties and bracket places must reach qualification previews."""

import re

import pytest
from django.urls import reverse

from core.models import TournamentMembership
from core.setup import wizard
from core.tests.factories import LeagueFactory, StageFactory, TeamFactory, UserFactory
from soccer import stage_series as series
from soccer.services import auto_seed
from soccer.tests.factories import SoccerStageConfigFactory, report_match
from soccer.tests.test_ranking import knockout

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    "criteria,tied_count",
    [([], 6), (["goal_difference"], 4), (["goal_difference", "goals_scored"], 0)],
)
def test_group_cut_confirmation_follows_configured_criteria(criteria, tied_count):
    league = LeagueFactory(tiebreak_order=criteria)
    wizard.enable(league.tournament)
    for i in range(1, 7):
        TeamFactory(league=league, seed=i, start_number=i)
    series.apply_series(
        league,
        [
            series.Row(name="Groups", kind=series.GROUPS, groups=2),
            series.Row(name="Final", kind=series.KNOCKOUT, size="2", intake=series.GROUP_TOP, n=1),
        ],
    )
    source, target = league.stages.order_by("order")
    for group in (1, 2):
        ids = list(
            source.entries.filter(group=group).order_by("seed").values_list("team_id", flat=True)
        )
        scores = {(ids[0], ids[1]): (1, 0), (ids[1], ids[2]): (2, 0), (ids[2], ids[0]): (3, 0)}
        for match in source.matches.filter(group=group):
            score = scores.get((match.home_team_id, match.away_team_id))
            if score is None:
                score = tuple(reversed(scores[(match.away_team_id, match.home_team_id)]))
            report_match(match, *score)
    plan = auto_seed.selection_plan(target)
    assert len(plan.tied_run) == tied_count
    assert (plan.snapshot is not None) == bool(tied_count)
    if tied_count:
        with pytest.raises(auto_seed.AutoSeedTieAtCut):
            auto_seed.auto_seed_from_source(target)
        assert not target.entries.exists()
    else:
        assert len(auto_seed.auto_seed_from_source(target).entries) == 2


@pytest.mark.parametrize("third,seeded", [(True, True), (False, True), (False, False)])
def test_knockout_source_display_uses_bracket_places_in_advance_page(client, third, seeded):
    bracket = knockout(4, third=third)
    bracket.play(upsets={"SF2", "F"})
    if third:
        match = bracket.stage.matches.filter(is_bye=False).order_by("sequence").last()
        report_match(match, *((9, 0) if match.home_team_id == bracket.team[2].pk else (0, 9)))
    if not seeded:
        for entry in bracket.stage.entries.all():
            entry.seed = None
            entry.save(update_fields=["seed"])
    target = StageFactory(
        league=bracket.stage.league, order=bracket.stage.order + 1, stage_type="single_elim"
    )
    SoccerStageConfigFactory(stage=target, se_bracket_size=2, seed_source_stage=bracket.stage)
    host = UserFactory()
    tournament = bracket.stage.league.tournament
    TournamentMembership.objects.create(tournament=tournament, user=host, role="host")
    client.force_login(host)
    response = client.get(
        reverse(
            "soccer:advance_preview",
            kwargs={
                "slug": tournament.slug,
                "abbrev": bracket.stage.league.abbrev,
                "pk": target.pk,
            },
        )
    )
    assert response.status_code == 200
    rows = response.context["state"].rows
    expected = [1, 2, 3, 4] if seeded else [1, 2, 3, 3]
    assert [row.place for row in rows] == expected
    assert [row.shared for row in rows] == ([False] * 4 if seeded else [False, False, True, True])
    shown = re.findall(r'<td class="mono st-rank">(\d+)', response.content.decode())
    assert shown == [str(place) for place in expected]
    assert [row.team.pk for row in rows[:2]] == [bracket.team[3].pk, bracket.team[1].pk]
