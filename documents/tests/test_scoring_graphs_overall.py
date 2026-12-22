"""A league's graph against its parts: the added or removed parts and rubric questions are flagged,
and one evaluation gives a team's total and what it lacks."""

from decimal import Decimal
from fractions import Fraction

import pytest

from core.models import Stage
from core.tests.factories import StageFactory, TeamFactory, make_rescue_league
from documents.graphs import bundled, overall, rubric
from documents.graphs.parts import parts_of
from documents.models import ReviewQuestion, ScoringGraph
from documents.tests.factories import ReviewQuestionFactory
from documents.tests.scoring_helpers import _scored_document

pytestmark = pytest.mark.django_db


@pytest.fixture
def rescue(tournament):
    league = make_rescue_league(tournament)
    StageFactory(league=league, league_app="rescue", stage_type="line", name="Main", order=1)
    return league


@pytest.fixture
def graph(rescue):
    """The league's graph with one document, adopted."""
    team = TeamFactory(league=rescue)
    _scored_document(rescue, "Poster", {team: 8})
    return overall.graph_of(rescue)


def codes(graph, league):
    return [(p.code, p.nodes) for p in overall.part_problems(graph, parts_of(league))]


def test_a_graph_built_from_the_parts_has_nothing_to_flag(rescue, graph):
    assert codes(graph, rescue) == []


def test_a_new_stage_gets_an_unwired_node_flagged_not_counted(rescue, graph):
    stage = StageFactory(
        league=rescue, league_app="rescue", stage_type="maze", name="Final", order=2
    )
    parts = parts_of(rescue)
    assert codes(graph, rescue) == [("part-not-counted", [])]  # no node yet

    synced = overall.sync_parts(graph, parts)
    assert codes(synced, rescue) == [("part-not-counted", [f"stage_{stage.pk}"])]
    assert overall.sync_parts(synced, parts) == synced  # nothing more to add
    assert len(synced["nodes"]) == len(graph["nodes"]) + 1  # the input graph is not changed


def test_a_removed_stage_is_flagged_and_counts_nothing(rescue, graph):
    Stage.objects.filter(league=rescue).delete()
    assert [c for c, _ in codes(graph, rescue)] == ["part-removed"]
    assert [row[:2] for row in overall.part_status(rescue, graph)] == [
        ("Poster", "counts"),
        ("Run stage 1", "removed from the league"),  # the library graph's own name for the node
    ]


def test_a_question_added_to_a_rubric_is_a_note_and_sync_adds_its_port(rescue, graph):
    document = next(p.item for p in parts_of(rescue) if p.kind == "document")
    added = ReviewQuestionFactory(
        review_block=document.review_blocks.get(), scale_least=0, scale_most=4, title="Extra"
    )
    problems = overall.part_problems(graph, parts_of(rescue))
    assert [p.code for p in problems] == ["question-added"]
    synced = overall.sync_parts(graph, parts_of(rescue))
    form = next(n for n in synced["nodes"] if n["type"] == "assessed")
    assert [(q["key"], q["top"]) for q in form["settings"]["questions"]][-1] == (str(added.pk), "4")
    assert overall.part_problems(synced, parts_of(rescue)) == []


def test_a_question_taken_out_of_a_rubric_keeps_its_port_and_is_flagged(rescue, graph):
    ReviewQuestion.objects.filter(review_block__document__league=rescue).delete()
    problems = overall.part_problems(graph, parts_of(rescue))
    assert [p.code for p in problems] == ["question-removed"]
    form = next(
        n for n in overall.sync_parts(graph, parts_of(rescue))["nodes"] if n["type"] == "assessed"
    )
    assert len(form["settings"]["questions"]) == 1


def test_one_evaluation_gives_the_total_the_flags_and_the_documents_score(rescue):
    reviewed, unreviewed = TeamFactory(league=rescue), TeamFactory(league=rescue)
    document = _scored_document(rescue, "Poster", {reviewed: 8})
    result = overall.evaluate(rescue)
    # Poster 8 of 10 = 80%; the graph has three document nodes, the other two unlinked (0 %), so the
    # documents' mean is 80 / 3, weighing 20%: 16 / 3. The run stage has no runs.
    assert result.totals == {reviewed.pk: Decimal(16) / 3, unreviewed.pk: Decimal(0)}
    assert result.incomplete == {
        reviewed.pk: ["no runs in Main"],
        unreviewed.pk: ["no runs in Main", "no scored document"],
    }
    scores = rubric.scores_for_document(document, result)
    assert scores[reviewed.pk] == {
        "score": Decimal("8.00"),
        "reviewed": True,
        "max_points": Decimal(10),
    }
    assert scores[unreviewed.pk]["reviewed"] is False


def test_nothing_wired_into_the_score_node_gives_no_score_not_0(league):
    team = TeamFactory(league=league)
    empty = overall.evaluate(league, bundled.empty_graph("Empty"))
    assert (empty.defined, empty.totals, empty.error) == (False, {team.pk: None}, "")

    graph = overall.graph_of(league)  # the library graph, then its Score node unwired
    graph["links"] = [k for k in graph["links"] if k["to"]["node"] != "result"]
    unwired = overall.evaluate(league, graph)
    assert (unwired.defined, unwired.totals) == (False, {team.pk: None})
    assert [r["now"] for r in overall.preview(league, graph)] == [None]
    assert overall.evaluate(league).defined  # the league's own graph is wired


def test_the_late_penalty_is_the_documents_own_setting_and_follows_a_change(rescue):
    from documents.models import Submission

    team = TeamFactory(league=rescue)
    document = _scored_document(rescue, "Poster", {team: 8}, late_penalty_percent=10)
    submission = Submission.objects.get(team=team, document=document)
    # A late hand-in takes the document's 10 % (documents.submit); the graph reads it, no constant.
    submission.late, submission.penalty_percent = True, document.late_penalty_percent
    submission.save()
    assert rubric.scores_for_document(document)[team.pk]["score"] == Decimal("7.20")  # 8 * 90 / 100
    submission.penalty_percent = 25  # the host changes the team's penalty: the score follows
    submission.save()
    assert rubric.scores_for_document(document)[team.pk]["score"] == Decimal("6.00")  # 8 * 75 / 100


def test_a_review_only_document_is_scored_by_its_own_bundled_chain(rescue):
    team = TeamFactory(league=rescue)
    document = _scored_document(rescue, "Optional", {team: 7}, counts=False)
    assert rubric.scores_for_document(document)[team.pk]["score"] == Decimal("7.00")


def test_soccer_total_and_flags_with_a_computed_and_a_typed_in_interview_score(league):
    from interviews.tests.factories import InterviewFactory, interviewer_user, score_by_title
    from soccer.models import AwardScore

    scored, typed = TeamFactory(league=league), TeamFactory(league=league)
    _scored_document(league, "Poster", {scored: 8})
    interview = InterviewFactory(league=league)
    score_by_title(
        interview,
        scored,
        interviewer_user(league.tournament),
        {"Design": 3, "Code": 3, "Teamwork": 5},
    )
    AwardScore.objects.create(team=typed, criterion="interview", points=Decimal(3))

    result = overall.evaluate(league)
    # No gameplay place. scored: the documents' mean is 80 / 3 % (two of the three document nodes are
    # unlinked, 0 %) of 13 = 52 / 15; the interview 11 of 22 = 50% of 5 = 2.5. typed: the typed-in 3
    # instead of a computed score.
    assert result.totals == {scored.pk: Decimal(52) / 15 + Decimal("2.5"), typed.pk: Decimal(3)}
    assert result.incomplete == {
        scored.pk: ["no gameplay place"],
        typed.pk: ["no gameplay place", "no scored document"],
    }


def test_a_graph_that_passes_the_check_but_grows_too_large_leaves_the_score_undefined_and_says_so(
    league,
):
    from core.rule_graph.check import check, errors
    from soccer.models import AwardScore

    team = TeamFactory(league=league)
    AwardScore.objects.create(team=team, criterion="sportsmanship", points=Decimal(5))
    graph = bundled.new_graph("Huge")
    graph["nodes"].append(bundled.node_of("hand", "hand", 0, 0, key="sportsmanship"))
    source = "hand.value"
    for n in range(
        7
    ):  # five squared seven times: 5 ** 128, far over the 40 digits a number may have
        graph["nodes"] += [
            bundled.node_of(f"same{n}", "add", 1, n),
            bundled.node_of(f"square{n}", "multiply", 2, n),
        ]
        bundled.connect(graph, source, f"same{n}.terms")
        bundled.connect(graph, source, f"square{n}.factors")
        bundled.connect(graph, f"same{n}.out", f"square{n}.factors")
        source = f"square{n}.out"
    graph["nodes"].append(bundled.node_of("result", "result", 3, 0))
    bundled.connect(graph, source, "result.score")
    assert errors(check(graph)) == []

    result = overall.evaluate(league, graph)
    assert "too large" in result.error
    assert result.defined is False and result.totals == {team.pk: None}  # not 0, not a fallback
    assert [
        r["error"] == result.error and r["now"] is None for r in overall.preview(league, graph)
    ] == [True]


def test_a_forged_question_list_is_ignored_not_raised_on(rescue, graph):
    form = next(n for n in graph["nodes"] if n["type"] == "assessed")
    form["settings"]["questions"] = ["junk", {"key": 7}, {"label": "no key"}]
    parts = parts_of(rescue)
    assert [p.code for p in overall.part_problems(graph, parts)] == ["question-added"]
    synced = overall.sync_parts(graph, parts)
    assert (
        len(next(n for n in synced["nodes"] if n["type"] == "assessed")["settings"]["questions"])
        == 1
    )


def test_a_library_row_scores_a_league_only_once_it_is_copied_into_it(rescue):
    from documents.graphs import library

    team = TeamFactory(league=rescue)
    for name in ("Poster", "Paper", "Video"):  # the library graph has three document chains
        _scored_document(rescue, name, {team: 8})
    row = bundled.default_definition("rescue")
    for node in row["nodes"]:
        if node["type"] == "weighted":
            for entry in node["settings"]["entries"]:
                if entry["key"] == "documents":
                    entry["weight"] = "50"  # the documents count 50%
    library_row = ScoringGraph.objects.create(
        league_kind=rescue.catalog_key or "rescue", year=2026, name="Mine", definition=row
    )
    # No graph of its own: the bundled graph (documents 20% of 80 = 16), whatever the library holds.
    assert overall.evaluate(rescue).totals[team.pk] == 16
    library_row.name = "Edited in the library"
    library_row.save()
    assert overall.evaluate(rescue).totals[team.pk] == 16
    # Chosen for the league (copied into it): now the library row's weights count (50% of 80).
    library.copy_to_league(library_row, rescue)
    assert overall.evaluate(rescue).totals[team.pk] == 40
    # A later change of the library row does not rescore the league.
    library_row.definition = bundled.default_definition("rescue")
    library_row.save()
    assert overall.evaluate(rescue).totals[team.pk] == 40


def test_a_stored_graph_with_the_old_typed_in_link_is_upgraded_and_scores_not_the_default(league):
    """The check refuses a link into a typed-in score; a stored graph from before is upgraded first,
    so the league is still scored with its own graph (7 for a team with nothing typed in)."""
    from documents.models import RankingSettings

    old = bundled.new_graph("Old")
    old["nodes"] = [
        bundled.node_of("n", "number", 0, 0, value="7"),
        bundled.node_of("h", "hand", 1, 0, key="interview", max="5"),
        bundled.node_of("r", "result", 2, 0),
    ]
    old["links"] = [
        {"id": "a", "type": "number", "from": {"node": "n", "port": "value"},
         "to": {"node": "h", "port": "else"}},
        {"id": "b", "type": "number", "from": {"node": "h", "port": "value"},
         "to": {"node": "r", "port": "score"}},
    ]  # fmt: skip
    graph = RankingSettings.objects.get(league=league).scoring_graph  # made with the league
    graph.definition = old
    graph.save()
    team = TeamFactory(league=league)

    evaluated = overall.evaluate(league)

    assert [n["type"] for n in evaluated.graph["nodes"]] == ["number", "hand", "result", "if"]
    assert evaluated.totals[team.pk] == 7


def test_a_bug_in_the_inputs_is_not_taken_for_a_broken_graph(league, monkeypatch):
    """Only the graph's own evaluation falls back; a provider error must surface."""

    def broken(*args):
        raise KeyError("provider")

    monkeypatch.setattr(overall, "runs_of", broken)
    with pytest.raises(KeyError):
        overall.evaluate(league)


def test_part_status_says_counts_weight_zero_or_missing_and_names_the_node(rescue):

    StageFactory(
        league=rescue,
        league_app="rescue",
        stage_type="technical_challenge",
        name="Challenge",
        order=5,
    )
    StageFactory(league=rescue, league_app="rescue", stage_type="maze", name="Second", order=6)
    graph = overall.graph_of(rescue)
    weights = next(n for n in graph["nodes"] if n["type"] == "weighted")
    for entry in weights["settings"]["entries"]:
        if entry["key"] == "challenge_1":
            entry["weight"] = "0"
        elif entry["key"] == "run_1":
            entry["weight"] = "80"
    main, _challenge, _second = parts_of(rescue)
    rows = {label: (status, node) for label, status, node in overall.part_status(rescue, graph)}
    assert rows["Main"][0] == "counts"
    assert rows["Challenge"][0] == "in the graph, weight 0"
    assert rows["Second"][0] == "missing from the graph"
    assert rows["Second"][1] == ""  # no node: "Add the missing parts" adds one
    assert rows["Main"][1] == next(
        n["id"] for n in graph["nodes"] if n["settings"].get("part") == f"stage:{main.stage.pk}"
    )


def test_breakdowns_show_the_averages_and_the_score_before_the_late_penalty(rescue):
    from documents.models import Submission

    team = TeamFactory(league=rescue)
    document = _scored_document(rescue, "Poster", {team: 8})
    submission = Submission.objects.get(team=team, document=document)
    submission.penalty_percent = 25
    submission.save()
    row = rubric.breakdowns(document)[team.pk]
    # One question: the average 8; 8 * 75 / 100 = 6 after the 25 % late penalty.
    assert (row["averages"], row["before_penalty"], row["score"]) == (
        [Decimal("8.00")],
        Decimal("8.00"),
        Decimal("6.00"),
    )


# --- "All run stages": the main competition's run stages only ----------------------------------


@pytest.fixture
def staged(rescue):
    """A Line league with its Main stage and a Technical Challenge; team A has a run (score 50) in
    Main and the Challenge score 40 (of a best of 40: 100%), team B has neither."""
    from rescue.models import RescueRun
    from rescue.technical_challenge import RescueTechnicalChallengeScore
    from rescue.tests.factories import RescueRunFactory

    challenge = StageFactory(
        league=rescue,
        league_app="rescue",
        stage_type="technical_challenge",
        name="Challenge",
        order=2,
    )
    a, b = TeamFactory(league=rescue, name="A"), TeamFactory(league=rescue, name="B")
    main = rescue.stages.get(name="Main")
    RescueRunFactory(stage=main, team=a, score=50, status=RescueRun.Status.SCORED)
    RescueTechnicalChallengeScore.objects.create(stage=challenge, team=a, score=40)
    return main, challenge, a, b


def _all_stages_graph(combine="average"):
    graph = bundled.new_graph("Stages")
    graph["nodes"] += [
        bundled.node_of("all", "allstages", 0, 0, combine=combine),
        bundled.node_of("result", "result", 1, 0),
    ]
    bundled.connect(graph, "all.score", "result.score")
    return graph


def test_all_run_stages_leaves_the_technical_challenge_out(rescue, staged):
    main, _challenge, a, _b = staged
    from rescue.ranking_stages import stage_values

    graph = _all_stages_graph()
    # Main alone: A's one run is the best of the league, so 100; the Challenge's 100% is not
    # averaged in (it would still give 100 here, so make it differ below).
    assert stage_values(main)[a.pk] == 100
    assert overall.evaluate(rescue, graph).totals[a.pk] == 100
    # A second run stage halves the average for A (no run there: 0); the Challenge still adds nothing.
    StageFactory(league=rescue, league_app="rescue", stage_type="line", name="Second", order=3)
    assert overall.evaluate(rescue, graph).totals[a.pk] == 50  # (100 + 0) / 2, not / 3


def test_a_stage_wired_through_all_run_stages_counts_on_the_parts_card(rescue, staged):
    graph = _all_stages_graph()
    parts = parts_of(rescue)
    status = {label: state for label, state, _node in overall.part_status(rescue, graph, parts)}
    assert status == {"Main": "counts", "Challenge": "missing from the graph"}
    # The card's row for the stage selects the All run stages node.
    nodes = {label: node for label, _state, node in overall.part_status(rescue, graph, parts)}
    assert nodes["Main"] == "all"
    assert [p.code for p in overall.part_problems(graph, parts)] == ["part-not-counted"]
    # "Add the missing parts" adds a node for the Challenge only, not for a covered stage.
    synced = overall.sync_parts(graph, parts)
    assert [n["settings"].get("part") for n in synced["nodes"] if n["type"] == "competition"] == [
        f"stage:{staged[1].pk}"
    ]


def test_a_team_without_a_run_in_a_stage_wired_through_all_run_stages_is_incomplete(rescue, staged):
    _main, _challenge, a, b = staged
    result = overall.evaluate(rescue, _all_stages_graph())
    assert result.incomplete[b.pk] == ["no runs in Main"]
    assert result.incomplete[a.pk] == []
    # Unwired, the node counts nothing and flags nothing.
    graph = _all_stages_graph()
    graph["links"] = []
    assert overall.evaluate(rescue, graph).incomplete[b.pk] == []


def test_two_stages_with_endless_quotients_normalized_and_weighed_stay_defined():
    """Mean mode and a share of the best give 28-digit quotients; normalized to the best team and
    added they used to pass the 40 digits a number may have, and every total was undefined."""
    from core.rule_graph.check import check, errors
    from core.rule_graph.evaluate import NodeError, evaluate_scores

    third, sixth = Decimal(1) / 3 * 100, Decimal(5) / 7 * 100  # 33.33..., 71.4285714...
    assert overall.stage_value(third) == Fraction(33333333, 1000000)
    graph = bundled.new_graph("Two stages")
    for n, stage in enumerate(("a", "b")):
        graph["nodes"] += [
            bundled.node_of(stage, "competition", 0, n),
            bundled.node_of(f"n{stage}", "normalize", 1, n, mode="best", to="100"),
        ]
        bundled.connect(graph, f"{stage}.score", f"n{stage}.value")
    graph["nodes"] += [
        bundled.node_of(
            "w",
            "weighted",
            2,
            0,
            entries=[
                {"key": "a", "label": "A", "weight": "40"},
                {"key": "b", "label": "B", "weight": "40"},
            ],
        ),
        bundled.node_of("result", "result", 3, 0),
    ]
    bundled.connect(graph, "na.normalized", "w.in.a")
    bundled.connect(graph, "nb.normalized", "w.in.b")
    bundled.connect(graph, "w.total", "result.score")
    assert errors(check(graph)) == []
    four7 = Decimal(4) / 7 * 100  # 57.14285714...
    best = (Decimal("80.12345678901234567890123457"), Decimal("90.98765432109876543210987654"))
    scores = {1: (third, sixth), 2: (four7, third), 3: best}  # per team: stage a, stage b

    def runs_of(read):
        return {
            team: {s: {"score": read(v), "max": None} for s, v in zip("ab", pair, strict=True)}
            for team, pair in scores.items()
        }

    totals = evaluate_scores(graph, runs_of(overall.stage_value))  # no TooLarge
    with pytest.raises(NodeError, match="too large"):  # the 28-digit quotients themselves
        evaluate_scores(graph, runs_of(Fraction))
    # Team 3 is the best in both stages: 0.4 * 100 + 0.4 * 100.
    assert round(float(totals[3]), 4) == 80.0


def test_a_documents_scores_survive_a_league_graph_that_cannot_be_worked_out(rescue, monkeypatch):
    from core.rule_graph.evaluate import NodeError

    team = TeamFactory(league=rescue)
    document = _scored_document(rescue, "Poster", {team: 8})
    real = overall._evaluate
    monkeypatch.setattr(
        overall, "_evaluate", lambda *args: (real(*args)[0], None, NodeError("n", "is too large."))
    )

    scores = rubric.scores_for_document(document)  # used to leave every team out

    assert scores[team.pk]["score"] == Decimal("8.00") and scores[team.pk]["reviewed"]
