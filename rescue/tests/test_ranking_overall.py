"""The Rescue Ranking page: the Overall ranking through the league's graph (run stages, Technical
Challenge, documents), the run counting, who may open it, and the archive lock."""

import re
from decimal import Decimal

import pytest
from django.urls import reverse
from django.utils import timezone

from core.tests.factories import LeagueFactory, StageFactory, TeamFactory, TournamentFactory
from documents.graphs import overall
from documents.models import RankingSettings, ScoringGraph
from documents.tests.scoring_helpers import _scored_document, fit_graph
from rescue.league_provisioning import provision_rescue_league
from rescue.models import RescueRankingConfig, RescueRun
from rescue.ranking_overall import compute_overall
from rescue.technical_challenge import RescueTechnicalChallengeScore
from rescue.tests.factories import RescueRunFactory
from rescue.tests.views_helpers import _member, _staff

pytestmark = pytest.mark.django_db


@pytest.fixture
def world():
    """A Line league (Main competition + Technical Challenge) with teams A and B."""
    tournament = TournamentFactory()
    league = LeagueFactory(tournament=tournament, league_type="rescue", abbrev="RL")
    provision_rescue_league(league, "line")
    main = league.stages.get(name="Main competition")
    challenge = StageFactory(
        league=league,
        name="Technical Challenge",
        league_app="rescue",
        stage_type="technical_challenge",
        order=2,
    )
    a, b = TeamFactory(league=league, name="A"), TeamFactory(league=league, name="B")
    return tournament, league, main, challenge, a, b


def _run(stage, team, score):
    return RescueRunFactory(stage=stage, team=team, score=score, status=RescueRun.Status.SCORED)


def _rows(league):
    return {row.team.name: row for row in compute_overall(league).rows}


def _url(tournament, name="rescue:ranking_overall"):
    return reverse(name, kwargs={"slug": tournament.slug})


def _weigh(league, weights):
    """Store the league's graph with ``weights`` (percent by part key, or ``documents``) in its
    weights node; a stage the library graph has no role for is wired in too."""
    parts = overall.parts_of(league)
    fit_graph(league)
    graph = overall.sync_parts(overall.graph_of(league, parts), parts)
    node = next(n for n in graph["nodes"] if n["type"] == "weighted")
    entries = node["settings"]["entries"]
    part_of = {n["id"]: n["settings"].get("part") for n in graph["nodes"]}
    node_of = {v: k for k, v in part_of.items()}
    for part in parts:
        key = node_of.get(part.key, part.key.replace(":", "_"))
        if part.stage and key not in {e["key"] for e in entries}:
            entries.append({"key": key, "label": part.label, "weight": "0"})
            part_of[key] = part.key
            graph["links"].append(
                {
                    "id": f"l_{key}",
                    "type": "number",
                    "from": {"node": key, "port": "score"},
                    "to": {"node": node["id"], "port": f"in.{key}"},
                }
            )
    for entry in entries:
        entry["weight"] = str(weights.get(part_of.get(entry["key"], entry["key"]), 0))
    row = ScoringGraph.objects.create(
        tournament=league.tournament,
        league_kind="rescue_line",
        year=2026,
        name=f"{league.abbrev} graph",
        definition=graph,
    )
    RankingSettings.objects.update_or_create(league=league, defaults={"scoring_graph": row})


def test_main_and_documents_are_weighted_80_20_without_a_challenge(world):
    _t, league, main, challenge, a, b = world
    challenge.delete()
    _run(main, a, 100)
    _run(main, b, 50)
    _scored_document(league, "TDP", {a: 10, b: 5})
    fit_graph(league)
    rows = _rows(league)
    assert rows["A"].total == Decimal(100)
    assert rows["B"].total == Decimal(50)  # 0.8 * 50 + 0.2 * 50
    assert rows["A"].incomplete == [] and rows["B"].incomplete == []


def test_the_challenge_counts_with_its_weight_as_a_share_of_the_best_raw_score(world):
    _t, league, main, challenge, a, b = world
    _run(main, a, 100)
    _run(main, b, 50)
    _scored_document(league, "TDP", {a: 10, b: 5})
    RescueTechnicalChallengeScore.objects.create(stage=challenge, team=a, score=10)
    RescueTechnicalChallengeScore.objects.create(stage=challenge, team=b, score=20)
    _weigh(league, {f"stage:{main.pk}": 50, f"stage:{challenge.pk}": 30, "documents": 20})
    rows = _rows(league)
    # A: 0.5 * 100 + 0.3 * 50 + 0.2 * 100; B: 0.5 * 50 + 0.3 * 100 + 0.2 * 50.
    assert rows["A"].total == Decimal(85)
    assert rows["B"].total == Decimal(65)
    assert [r.team.name for r in compute_overall(league).rows] == ["A", "B"]


def test_each_technical_challenge_is_its_own_part_with_its_own_weight(world):
    _t, league, main, challenge, a, b = world
    second = StageFactory(
        league=league,
        name="Technical Challenge 2",
        league_app="rescue",
        stage_type="technical_challenge",
        order=3,
    )
    _run(main, a, 100)
    _run(main, b, 100)
    for stage, score_a, score_b in ((challenge, 10, 20), (second, 20, 10)):
        RescueTechnicalChallengeScore.objects.create(stage=stage, team=a, score=score_a)
        RescueTechnicalChallengeScore.objects.create(stage=stage, team=b, score=score_b)
    _weigh(
        league,
        {
            f"stage:{main.pk}": 40,
            f"stage:{challenge.pk}": 10,
            f"stage:{second.pk}": 50,
            "documents": 0,
        },
    )
    rows = _rows(league)
    # A: 0.4 * 100 + 0.1 * 50 + 0.5 * 100; B: 0.4 * 100 + 0.1 * 100 + 0.5 * 50.
    assert rows["A"].total == Decimal(95)
    assert rows["B"].total == Decimal(75)


def test_a_team_without_runs_scores_zero_for_main_and_is_incomplete(world):
    _t, league, main, _challenge, a, b = world
    _run(main, a, 100)
    _scored_document(league, "TDP", {a: 10, b: 10})
    fit_graph(league)
    rows = _rows(league)
    assert rows["B"].values[f"stage:{main.pk}"] == 0
    assert rows["B"].incomplete == ["no runs in Main competition", "no Technical Challenge score"]
    assert rows["B"].total == Decimal(20)


def test_a_part_without_weight_never_makes_a_team_incomplete(world):
    _t, league, main, challenge, a, _b = world
    _run(main, a, 100)
    _scored_document(league, "TDP", {a: 10})
    _weigh(league, {f"stage:{main.pk}": 80, f"stage:{challenge.pk}": 0, "documents": 20})
    # B has no runs, no document; the challenge weighs 0.
    assert _rows(league)["B"].incomplete == ["no runs in Main competition", "no scored document"]
    assert "no Technical Challenge score" not in _rows(league)["B"].incomplete


def test_a_weighted_challenge_without_a_score_is_incomplete(world):
    _t, league, main, challenge, a, _b = world
    _run(main, a, 100)
    _weigh(league, {f"stage:{main.pk}": 70, f"stage:{challenge.pk}": 30, "documents": 0})
    assert "no Technical Challenge score" in _rows(league)["A"].incomplete


def test_the_overall_page_summarizes_each_part_with_its_weight_and_status(client, world):
    tournament, league, main, challenge, _a, _b = world
    _scored_document(league, "TDP", {})
    _weigh(league, {f"stage:{main.pk}": 100, f"stage:{challenge.pk}": 0, "documents": 0})
    client.force_login(_staff(tournament, "rescue.committee"))
    graph = client.get(_url(tournament)).context["cards"][0]["summary"]
    assert graph["summary"].startswith("Main competition 100%")
    assert [(r["label"], r["status"], r["weight"]) for r in graph["rows"]] == [
        ("Main competition", "counts", "100%"),
        ("Technical Challenge", "in the graph, weight 0", "0%"),
        ("TDP", "in the graph, weight 0", "0%"),
    ]
    assert graph["problems"] == []
    # Only the Overall tab describes the graph.
    page = client.get(_url(tournament)).content.decode()
    assert "Open the Scoring graph" in page
    for name in ("rescue:ranking_runs", "rescue:ranking_documents", "rescue:ranking_interviews"):
        assert "Open the Scoring graph" not in client.get(_url(tournament, name)).content.decode()


def test_the_runs_tab_sets_how_runs_count(client, world):
    tournament, league, main, _challenge, _a, _b = world
    client.force_login(_staff(tournament, "rescue.committee"))
    prefix = f"stage-{main.pk}"
    response = client.post(
        _url(tournament, "rescue:ranking_runs"),
        {
            "action": "save_runs",
            "league": league.pk,
            "stage": main.pk,
            f"{prefix}-count_mode": "mean",
            f"{prefix}-best_n": "3",
        },
    )
    assert response.status_code == 302
    config = RescueRankingConfig.objects.get(stage=main)
    assert (config.count_mode, config.best_n) == ("mean", 3)


@pytest.mark.parametrize("saved_before", [False, True])
def test_two_autosaves_of_a_runs_card_in_one_visit_both_save(client, world, saved_before):
    """The card's token is prefixed; the first answer hands back the one the second save needs."""
    tournament, league, main, _challenge, _a, _b = world
    client.force_login(_staff(tournament, "rescue.committee"))
    if saved_before:
        RescueRankingConfig.objects.create(stage=main, count_mode="sum", best_n=2)
    url = _url(tournament, "rescue:ranking_runs")
    name = f"stage-{main.pk}-token"
    [token] = re.findall(rf'name="{name}" value="([^"]*)"', client.get(url).content.decode())
    post = {"action": "save_runs", "league": league.pk, "stage": main.pk}
    for best_n in ("3", "4"):
        response = client.post(
            url,
            {
                **post,
                f"stage-{main.pk}-count_mode": "sum",
                f"stage-{main.pk}-best_n": best_n,
                name: token,
            },
            HTTP_ACCEPT="application/json",
        )
        assert response.status_code == 200, response.content
        token = response.json()["tokens"][name]
    assert RescueRankingConfig.objects.get(stage=main).best_n == 4


@pytest.mark.parametrize("name", ["rescue:ranking_runs", "rescue:ranking_documents"])
def test_the_committee_and_the_host_open_every_tab(client, world, name):
    tournament = world[0]
    client.force_login(_staff(tournament, "rescue.committee"))
    assert client.get(_url(tournament, name)).status_code == 200
    client.force_login(_member(tournament, "host"))
    assert client.get(_url(tournament, name)).status_code == 200


@pytest.mark.parametrize(
    "name",
    [
        "rescue:ranking_overall",
        "rescue:ranking_runs",
        "rescue:ranking_documents",
        "rescue:ranking_interviews",
    ],
)
@pytest.mark.parametrize("role", ["rescue.reviewer", "rescue.judge"])
def test_reviewers_judges_and_inspectors_get_403(client, world, name, role):
    tournament, league, _main, _challenge, _a, _b = world
    client.force_login(_staff(tournament, role))
    assert client.get(_url(tournament, name)).status_code == 403
    post = {"action": "publish_overall", "league": league.pk}
    assert client.post(_url(tournament, name), post).status_code == 403
    league.refresh_from_db()
    assert league.final_ranking_published_at is None


def test_an_archived_tournament_reads_but_refuses_every_save(client, world):
    tournament, league, main, _challenge, _a, _b = world
    client.force_login(_staff(tournament, "rescue.committee"))
    tournament.is_archived = True
    tournament.archived_at = timezone.now()
    tournament.save()
    page = client.get(_url(tournament))
    assert page.status_code == 200
    post = {"action": "publish_overall", "league": league.pk}
    assert client.post(_url(tournament), post).status_code == 423
    runs = {"action": "save_runs", "league": league.pk, "stage": main.pk}
    assert client.post(_url(tournament, "rescue:ranking_runs"), runs).status_code == 423
    league.refresh_from_db()
    assert league.final_ranking_published_at is None
    assert not RescueRankingConfig.objects.exists()


def _main_only(league, main):
    _weigh(league, {f"stage:{main.pk}": 100, "documents": 0})


def test_incomplete_and_zero_teams_get_no_rank_and_sit_last(world):
    _t, league, main, challenge, _a, _b = world
    # Main and the challenge weigh 50 each: X has no challenge score (incomplete, total 50),
    # Z is complete with a low total of 15, Y has the best of both.
    x, y, z = (TeamFactory(league=league, name=n) for n in "XYZ")
    _run(main, x, 100)
    _run(main, y, 100)
    _run(main, z, 20)
    RescueTechnicalChallengeScore.objects.create(stage=challenge, team=y, score=10)
    RescueTechnicalChallengeScore.objects.create(stage=challenge, team=z, score=1)
    _weigh(league, {f"stage:{main.pk}": 50, f"stage:{challenge.pk}": 50, "documents": 0})
    rows = compute_overall(league).rows
    assert [(r.team.name, r.rank) for r in rows] == [
        ("Y", 1),
        ("Z", 2),
        ("X", None),
        ("A", None),
        ("B", None),
    ]
    assert rows[2].total == 50 and rows[3].total == 0


def test_a_complete_team_with_a_total_of_zero_gets_no_rank(world):
    _t, league, main, _challenge, a, b = world
    _main_only(league, main)
    _run(main, a, 100)
    _run(main, b, 0)
    assert [(r.team.name, r.rank) for r in compute_overall(league).rows] == [("A", 1), ("B", None)]


def test_a_tie_goes_to_the_higher_run_part_then_the_shorter_run_time(world):
    _t, league, main, _challenge, a, b = world
    c = TeamFactory(league=league, name="C")
    _main_only(league, main)
    RescueRankingConfig.objects.create(stage=main, count_mode="sum", best_n=20)
    # The stage sums its runs: every team totals 100. Run part: the mean share of
    # each run's best in its group; A 1.0 in g1, B 0.5 and 0.5 in g2, C 1.0 in g2.
    RescueRunFactory(
        stage=main,
        team=a,
        score=100,
        time_seconds=50,
        normalization_group="g1",
        status=RescueRun.Status.SCORED,
    )
    for _ in range(2):
        RescueRunFactory(
            stage=main,
            team=b,
            score=50,
            time_seconds=10,
            normalization_group="g2",
            status=RescueRun.Status.SCORED,
        )
    RescueRunFactory(
        stage=main,
        team=c,
        score=100,
        time_seconds=20,
        normalization_group="g2",
        status=RescueRun.Status.SCORED,
    )
    rows = compute_overall(league).rows
    assert [r.total for r in rows] == [100, 100, 100]
    assert [(r.team.name, r.rank) for r in rows] == [("C", 1), ("A", 2), ("B", 3)]


def test_teams_tied_on_everything_share_a_rank(world):
    _t, league, main, _challenge, a, b = world
    _main_only(league, main)
    _run(main, a, 100)
    _run(main, b, 100)
    assert [r.rank for r in compute_overall(league).rows] == [1, 1]


def test_an_undefined_score_gives_no_total_no_rank_and_a_note_on_the_page(client, world):
    from documents.tests.scoring_helpers import give_empty_graph

    tournament, league, main, _challenge, _a, b = world
    _run(main, b, 100)
    give_empty_graph(league)

    ranking = compute_overall(league)

    assert ranking.defined is False
    assert [(r.team.name, r.total, r.rank) for r in ranking.rows] == [
        ("A", None, None),
        ("B", None, None),
    ]
    client.force_login(_staff(tournament, "rescue.committee"))
    html = client.get(_url(tournament)).content.decode()
    assert "has no parts yet, so no score is worked out" in html and "&mdash;" in html


def test_the_overall_page_works_the_graph_out_once_per_league(client, world, monkeypatch):
    tournament, *_ = world
    calls = []
    real = overall.evaluate
    monkeypatch.setattr(
        overall, "evaluate", lambda *args, **kw: calls.append(1) or real(*args, **kw)
    )
    client.force_login(_staff(tournament, "rescue.committee"))

    assert client.get(_url(tournament)).status_code == 200

    assert len(calls) == 1
