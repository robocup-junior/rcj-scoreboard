"""Rescue round publishing: what the committee ticks on the Ranking page's Runs tab and Overall
tab is what the league's public full standings page shows, nothing else."""

from datetime import UTC, datetime

import pytest
from django.test import Client
from django.urls import reverse

from core.tests.factories import LeagueFactory, StageFactory, TeamFactory, TournamentFactory
from rescue.constants import RESCUE_APP_LABEL, RESCUE_STAGE_TYPE_LINE
from rescue.models import RescueRankingConfig, RescueRun
from rescue.ranking import compute_ranking
from rescue.tests.factories import RescueRoundFactory, RescueRunFactory
from tests.helpers import make_caller
from tests.world import module_world

pytestmark = pytest.mark.django_db

#: The points of the counting runs, as the Runs tab saves them in `_publish_rounds`.
_SUM = RescueRankingConfig(count_mode="sum", best_n=20)


def build_world():
    tournament = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    stage = StageFactory(
        league=league, league_app=RESCUE_APP_LABEL, stage_type=RESCUE_STAGE_TYPE_LINE
    )
    r1, r2 = (RescueRoundFactory(stage=stage, name=n) for n in ("R1", "R2"))
    return {
        "tournament": tournament,
        "league": league,
        "stage": stage,
        "r1": r1,
        "r2": r2,
        "slug": tournament.slug,
    }


world = module_world(build_world)


def _as(role, world):
    """A client signed in as ``role`` on the world's tournament."""
    client = Client()
    client.force_login(make_caller(role, world["tournament"]))
    return client


def _run(world, team, round_, score, **kwargs):
    kwargs.setdefault("status", RescueRun.Status.SCORED)
    return RescueRunFactory(stage=world["stage"], team=team, round=round_, score=score, **kwargs)


def _standings(client, world):
    url = reverse("soccer:league_standings", kwargs={"slug": world["slug"], "abbrev": "RL"})
    return client.get(url).content.decode()


def _post(client, world, tab, **data):
    url = reverse(f"rescue:ranking_{tab}", kwargs={"slug": world["slug"]})
    return client.post(url, {"league": world["league"].pk, **data})


def _publish_rounds(client, world, *rounds):
    stage = world["stage"]
    return _post(
        client,
        world,
        "runs",
        action="save_runs",
        stage=stage.pk,
        **{f"stage-{stage.pk}-count_mode": "sum", f"stage-{stage.pk}-best_n": 20},
        published_rounds=[r.pk for r in rounds],
    )


@pytest.mark.sweep
def test_ticked_round_shows_its_scores_with_team_names_and_unticked_rounds_stay_hidden(
    client, world
):
    alpha, beta = (
        TeamFactory(league=world["league"], name="Alpha"),
        TeamFactory(league=world["league"], name="beta"),
    )
    _run(world, beta, world["r1"], 110)
    _run(world, alpha, world["r1"], 90)
    _run(world, alpha, world["r2"], 777)
    assert "Alpha" not in _standings(client, world)

    _publish_rounds(_as("rescue.committee", world), world, world["r1"])

    html = _standings(client, world)
    assert html.index("Alpha") < html.index("beta")
    assert ">R1<" in html and ">110<" in html and ">90<" in html
    assert ">R2<" not in html and ">777<" not in html

    _publish_rounds(_as("rescue.committee", world), world)
    assert "Alpha" not in _standings(client, world)


def test_rerun_rule_decides_which_run_of_a_round_shows_and_counts(client, world):
    team = TeamFactory(league=world["league"], name="Alpha")
    _run(world, team, world["r1"], 100, start_time=datetime(2026, 1, 1, 9, tzinfo=UTC))
    _run(world, team, world["r1"], 60, start_time=datetime(2026, 1, 1, 10, tzinfo=UTC))
    committee = _as("rescue.committee", world)
    _publish_rounds(committee, world, world["r1"])
    assert ">100<" in _standings(client, world) and ">60<" not in _standings(client, world)

    _post(
        committee,
        world,
        "runs",
        action="save_publishing",
        **{
            f"publish-{world['league'].pk}-score_display": "points",
            f"publish-{world['league'].pk}-rerun_rule": "last",
        },
    )

    assert ">60<" in _standings(client, world) and ">100<" not in _standings(client, world)
    assert compute_ranking(world["stage"], config=_SUM)[0][0].final_score == 60


@pytest.mark.sweep
def test_normalized_display_shows_the_share_of_the_groups_best_run(client, world):
    for name, score in (("Alpha", 100), ("Beta", 50)):
        team = TeamFactory(league=world["league"], name=name)
        _run(world, team, world["r1"], score, normalization_group="A")
    committee = _as("rescue.committee", world)
    _publish_rounds(committee, world, world["r1"])
    _post(
        committee,
        world,
        "runs",
        action="save_publishing",
        **{
            f"publish-{world['league'].pk}-score_display": "normalized",
            f"publish-{world['league'].pk}-rerun_rule": "best",
        },
    )

    html = _standings(client, world)
    assert ">1.00<" in html and ">0.50<" in html and ">100<" not in html


@pytest.mark.sweep
def test_overall_ranking_is_public_only_once_published(client, world):
    team = TeamFactory(league=world["league"], name="Alpha")
    _run(world, team, world["r1"], 100)
    overall = "Overall ranking"
    assert overall not in _standings(client, world)

    _post(_as("rescue.committee", world), world, "overall", action="publish_overall")
    html = _standings(client, world)
    assert overall in html and "Alpha" in html

    _post(_as("rescue.committee", world), world, "overall", action="unpublish_overall")
    assert overall not in _standings(client, world)


@pytest.mark.sweep
def test_each_stage_publishes_and_ranks_its_own_rounds(client, world):
    final = StageFactory(
        league=world["league"], league_app=RESCUE_APP_LABEL, stage_type=RESCUE_STAGE_TYPE_LINE
    )
    final_r1 = RescueRoundFactory(stage=final, name="R1")
    team = TeamFactory(league=world["league"], name="Alpha")
    _run(world, team, world["r1"], 40)
    _run(world, team, world["r2"], 30)
    RescueRunFactory(
        stage=final, team=team, round=final_r1, score=99, status=RescueRun.Status.SCORED
    )

    # A round of another stage posted with this stage's form is not published.
    _publish_rounds(_as("rescue.committee", world), world, world["r1"], final_r1)

    assert list(world["stage"].rescue_published_rounds.values_list("round", flat=True)) == [
        world["r1"].pk
    ]
    html = _standings(client, world)
    assert ">40<" in html and ">99<" not in html
    # One counting run per (team, round): the stages' two R1 rounds never merge.
    assert compute_ranking(world["stage"], config=_SUM)[0][0].final_score == 70
    assert compute_ranking(final, config=_SUM)[0][0].final_score == 99
