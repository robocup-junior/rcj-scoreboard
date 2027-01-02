"""A league's scoring graph in use: the graph, the numbers its inputs read, the totals, the flags.

The graph is the league's own (``RankingSettings.scoring_graph``), bound to its parts. With
nothing wired into its Score node, or when it cannot be worked out, the score is undefined: every
total is ``None``, never 0. The part providers (``documents.graphs.parts``) decide what a team
lacks, which flags it incomplete; the graph does not know "incomplete".
"""

import copy
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from decimal import Decimal
from fractions import Fraction
from graphlib import CycleError, TopologicalSorter

from core.rule_graph import model
from core.rule_graph.catalogue import (
    COMBINE_TYPES,
    NODE_TYPES,
    form_questions,
    weighted_entries,
)
from core.rule_graph.check import Problem
from core.rule_graph.evaluate import NodeError, evaluate_scores
from core.rule_graph.nodes import ELEMENTWISE, RuleError
from documents.graphs import adopt as adopting
from documents.graphs import bundled
from documents.graphs.adopt import (
    Index,
    add_missing,
    carriers_of,
    item_nodes,
    merge_questions,
    stage_carriers_of,
)
from documents.graphs.bundled import ROLE, TEMPLATE_ROLE
from documents.graphs.parts import (
    CHALLENGE,
    DOCUMENT,
    GAMEPLAY,
    INTERVIEW,
    ITEMS,
    RUN,
    Part,
    judged_input,
    parts_of,
    question_rows,
)
from soccer.models import AwardScore

EMPTY_ASSESSED = {"factor": Fraction(1), "questions": [], "max": Fraction(0)}
MISSING = {
    DOCUMENT: "no scored document",
    INTERVIEW: "no interview score",
    GAMEPLAY: "no gameplay place",
    CHALLENGE: "no {} score",
    RUN: "no runs in {}",
}


@dataclass
class PartValues:
    #: ``{part key: {team id: Fraction}}`` of the stages and the gameplay (a place), for the teams
    #: that have a value there.
    scores: dict = field(default_factory=dict)
    #: ``{part key: JudgedInput}`` of the documents and interviews.
    judged: dict = field(default_factory=dict)
    #: ``{part key: compute_ranking rows}`` of the run stages (not the Technical Challenge): what
    #: "All run stages" averages, and what breaks ties in the Overall.
    run_rows: dict = field(default_factory=dict)
    #: ``{team id: {typed-in key: Fraction}}`` (``AwardScore``).
    hand: dict = field(default_factory=dict)
    #: ``{team id: [part key, ...]}``: what the team has no value in, as the old rankings flagged it.
    missing: dict = field(default_factory=dict)


#: A stage's 0 to 100 value is rounded to this many decimals (half to even) where it enters the
#: graph. It is a quotient with 28 digits (a mean, a share of the best); two of them normalized
#: and added would pass the 40 digits a number may have, and every total would be undefined.
STAGE_DECIMALS = Decimal(1).scaleb(-6)


def stage_value(value: Decimal) -> Fraction:
    """A run stage's or the Technical Challenge's value as the graph reads it (6 decimals)."""
    return Fraction(value.quantize(STAGE_DECIMALS))


def values(league, parts, team_ids=None) -> PartValues:
    """Every part's input values per team and what each team lacks."""
    team_ids = list(league.teams.values_list("pk", flat=True)) if team_ids is None else team_ids
    out = PartValues()
    from rescue.ranking_stages import run_stage_ranking, stage_values
    from soccer.results.stage_ranking import gameplay_places

    for part in parts:
        if part.kind in (RUN, CHALLENGE):
            ranking = None
            if part.kind == RUN:
                ranking = run_stage_ranking(part.stage)
                out.run_rows[part.key] = ranking[0]
            found = stage_values(part.stage, ranking)
            out.scores[part.key] = {t: stage_value(v) for t, v in found.items()}
        elif part.kind == GAMEPLAY:
            out.scores[part.key] = {t: Fraction(p) for t, p in gameplay_places(league).items()}
        else:
            out.judged[part.key] = judged_input(part, team_ids)
    out.hand = {t: {} for t in team_ids}
    for team_id, criterion, points in AwardScore.objects.filter(team__league=league).values_list(
        "team_id", "criterion", "points"
    ):
        out.hand[team_id][criterion] = Fraction(points)
    for team_id in team_ids:
        lacking = []
        for part in parts:
            if part.judged:
                same = [p for p in parts if p.kind == part.kind]
                if not any(team_id in out.judged[p.key].scored for p in same):
                    lacking.append(part.key)
            elif team_id not in out.scores[part.key]:
                lacking.append(part.key)
        out.missing[team_id] = lacking
    return out


def runs_of(graph, pv, team_ids) -> dict:
    """``{team id: {input node id: value}}`` for the input nodes of ``graph``."""
    runs = {t: {} for t in team_ids}
    stage_keys = list(pv.run_rows)
    for node in graph["nodes"]:
        kind, settings = node["type"], node["settings"]
        key = settings.get("part")
        judged = pv.judged.get(key)
        for team_id in team_ids:
            if kind == "assessed":
                value = judged.assessed[team_id] if judged else EMPTY_ASSESSED
            elif kind == "competition":
                value = {"score": pv.scores.get(key, {}).get(team_id), "max": None}
            elif kind == "hand":
                value = pv.hand[team_id].get(settings.get("key"))
            elif kind == "allstages":
                total = sum((pv.scores[k].get(team_id) or 0 for k in stage_keys), Fraction(0))
                value = (
                    total / len(stage_keys)
                    if stage_keys and settings.get("combine") != "sum"
                    else total
                )
            else:
                continue
            runs[team_id][node["id"]] = value
    return runs


def _result_ids(graph) -> set[str]:
    return {n["id"] for n in graph["nodes"] if n["type"] == "result"}


def _weight_of_entry(target, port):
    return next((e for e in weighted_entries(target) if e["key"] == port[3:]), None)


def _reaches(graph, starts, nonzero, index) -> bool:
    """Whether a wire leads from one of ``starts`` to the result; with ``nonzero`` not through a
    weights entry of 0."""
    goals = _result_ids(graph)
    seen, stack = set(), list(starts)
    while stack:
        current = stack.pop()
        if current in goals:
            return True
        if current in seen:
            continue
        seen.add(current)
        for target_id, port in index.out.get(current, []):
            target = index.by_id.get(target_id)
            if nonzero and target and target["type"] == "weighted" and port.startswith("in."):
                entry = _weight_of_entry(target, port)
                if entry is None or Fraction(str(entry["weight"])) == 0:
                    continue
            stack.append(target_id)
    return False


def counted_keys(graph, parts, *, nonzero=False) -> set[str]:
    """The keys of the parts a wire leads from to the result; with ``nonzero`` not only through a
    weight of 0."""
    index = Index(graph)
    return {
        p.key
        for p in parts
        if _reaches(graph, [n["id"] for n in stage_carriers_of(graph, p, index)], nonzero, index)
    }


def incomplete(graph, parts, pv) -> dict[int, list[str]]:
    """``{team id: [what is missing]}`` for the parts that count, each sentence once. A typed-in
    interview score stands for a missing interview."""
    counted = counted_keys(graph, parts, nonzero=True)
    by_key = {p.key: p for p in parts}
    out = {}
    for team_id, lacking in pv.missing.items():
        sentences = []
        for key in lacking:
            part = by_key[key]
            if part.kind == INTERVIEW and "interview" in pv.hand[team_id]:
                continue
            text = MISSING[part.kind].format(part.label)
            if key in counted and text not in sentences:
                sentences.append(text)
        out[team_id] = sentences
    return out


def decimal_of(value) -> Decimal:
    """A part value or total as a ``Decimal`` (28 digits); ``None`` is 0."""
    if value is None:
        return Decimal(0)
    value = Fraction(value)
    return Decimal(value.numerator) / Decimal(value.denominator)


def result_is_wired(graph) -> bool:
    """Whether anything is wired into the graph's Score node: without it no number is worked out."""
    results = _result_ids(graph)
    return any(link["to"]["node"] in results for link in graph["links"])


def graph_and_problem(league, parts=None) -> tuple[dict, str]:
    """``(graph, problem)``: the league's own graph bound to its parts, and a sentence when it
    cannot be read at all. A league with no graph yet (made before graphs came with the league)
    gets one now when the library has a graph for its kind (``library.read_graph``)."""
    from documents.graphs import library

    definition = library.read_graph(league).definition
    try:
        return adopting.bind(model.read(definition), league, parts), ""
    except model.GraphFormatError as error:
        return bundled.empty_graph(f"{league.name} · scoring graph"), (
            f"The scoring graph cannot be read: {error}"
        )


def graph_of(league, parts=None) -> dict:
    """The league's own graph, bound to its parts."""
    return graph_and_problem(league, parts)[0]


@dataclass
class Evaluated:
    parts: list[Part]
    graph: dict
    values: PartValues
    #: ``{team id: total}``, unrounded (28 digits); ``None`` for every team when the score is
    #: undefined: nothing is wired into the graph's Score node, or the graph cannot be worked out.
    totals: dict[int, Decimal | None]
    #: ``{team id: [what is missing]}``: the sentences that flag a team incomplete.
    incomplete: dict[int, list[str]]
    #: ``{team id: {node id: {port: value}}}`` of the evaluation.
    outputs: dict
    #: A plain sentence when the graph could not be worked out: the totals are then undefined.
    error: str = ""

    @property
    def defined(self) -> bool:
        """Whether the graph gives every team a score; else every total is ``None``."""
        return all(total is not None for total in self.totals.values())

    def points(self, key) -> dict | None:
        """``{team id: Fraction}``: the value of the part score node of the part ``key`` (a
        document's or interview's points to 0.01); ``None`` when the graph has none."""
        node = next((n for n in carriers_of(self.graph, key) if n["type"] == "part_score"), None)
        if node is None:
            return None
        return {team: out.get(node["id"], {}).get("score") for team, out in self.outputs.items()}


def _pins(league, graph, team_ids) -> dict:
    """Gameplay points an organizer typed in for a team replace what Places gives it."""
    places = [n["id"] for n in graph["nodes"] if n["type"] == "places"]
    if not places:
        return {}
    from soccer.results.award_ranking import gameplay_overrides_for

    over = gameplay_overrides_for(league.tournament)
    return {
        team: {node: {"points": Fraction(over[team]["points"])} for node in places}
        for team in team_ids
        if team in over
    }


#: What a graph that passes the check can still raise when it is worked out.
EVALUATION_ERRORS = (
    NodeError,
    RuleError,
    model.GraphFormatError,
    ArithmeticError,
    ValueError,
    TypeError,
    KeyError,
)


def _evaluate(league, graph, pv, team_ids):
    """``(pins, totals, error)``. Only the graph's own evaluation is caught: a bug in the inputs
    (``_pins``, ``runs_of``) is not a broken graph and must surface."""
    outputs = _pins(league, graph, team_ids)
    runs = runs_of(graph, pv, team_ids)
    try:
        return outputs, evaluate_scores(graph, runs, node_outputs=outputs), None
    except EVALUATION_ERRORS as error:
        return outputs, None, error


def run(league, graph, parts, pv, team_ids, problem="") -> Evaluated:
    """``graph`` worked out for every team. The score is undefined (every total ``None``, never 0)
    when nothing is wired into the Score node, and when the graph cannot be worked out (``error``
    says why); every other node's values are still worked out, for the pages that read them."""
    message = problem
    if message:
        outputs, totals = _pins(league, graph, team_ids), None
    else:
        outputs, totals, error = _evaluate(league, graph, pv, team_ids)
        if error is not None:
            message = (
                str(error)
                if isinstance(error, NodeError)
                else f"The graph could not be worked out ({type(error).__name__}: {error})."
            )
        elif not result_is_wired(graph):
            totals = None
    for team in team_ids:
        outputs.setdefault(team, {})  # a graph that could not be worked out has no values
    return Evaluated(
        parts,
        graph,
        pv,
        {t: None if totals is None else decimal_of(totals[t]) for t in team_ids},
        incomplete(graph, parts, pv),
        outputs,
        message,
    )


def evaluate(league, graph=None) -> Evaluated:
    """The league's parts, their values and the totals through its graph (``graph``: a draft
    instead), for every team."""
    parts = parts_of(league)
    team_ids = list(league.teams.values_list("pk", flat=True))
    problem = ""
    if graph is None:
        graph, problem = graph_and_problem(league, parts)
    return run(league, graph, parts, values(league, parts, team_ids), team_ids, problem)


def preview(league, graph) -> list[dict]:
    """``[{"team", "now", "saved", "error"}]`` by team name: the total under the draft ``graph`` and
    under the league's saved graph. ``error`` is the sentence of a draft that cannot be worked
    out (``Evaluated.error``; ``now`` is then ``None``), else ``""``."""
    parts = parts_of(league)
    teams = list(league.teams.order_by("name"))
    team_ids = [t.pk for t in teams]
    pv = values(league, parts, team_ids)
    now = run(league, graph, parts, pv, team_ids)
    saved = run(league, graph_of(league, parts), parts, pv, team_ids).totals
    return [
        {"team": t, "now": now.totals[t.pk], "saved": saved[t.pk], "error": now.error}
        for t in teams
    ]


def sync_parts(graph, parts) -> dict:
    """A copy of ``graph`` with an unwired chain or node for each league part it has none for and
    each assessed node's question list in step with its rubric."""
    graph = copy.deepcopy(graph)
    add_missing(graph, parts)
    merge_questions(graph, parts)
    return graph


def _is_role(key) -> bool:
    return bool(ROLE.match(key) or TEMPLATE_ROLE.match(key))


def _removed(graph, parts) -> dict[str, list[dict]]:
    """``{part key: nodes}`` of the parts the graph has nodes for and the league no longer has."""
    keys = {p.key for p in parts}
    out: dict = {}
    for node in graph["nodes"]:
        key = node["settings"].get("part") if node["type"] in ITEMS else None
        # A node that names a role or template is unlinked, not removed: ``templates.unlinked_problems``.
        if isinstance(key, str) and key and key not in keys and not _is_role(key):
            out.setdefault(key, []).append(node)
    return out


def _removed_label(nodes) -> str:
    return nodes[0].get("label") or nodes[0]["id"]


def part_problems(graph, parts) -> list[Problem]:
    """What is wrong with the graph's parts. Notes: a league part that does not count or has no
    node, a node of a part the league no longer has, a rubric question the form lacks and one the
    rubric no longer has. Errors: per-question values of different length combined."""
    counted = counted_keys(graph, parts)
    problems = []
    for part in parts:
        nodes = stage_carriers_of(graph, part)
        if not nodes:
            message = f"{part.label} is missing from the graph, so it adds nothing."
        elif part.key not in counted:
            message = (
                f"{part.label} is in the graph but not counted: no wire leads from it to the "
                "final score."
            )
        else:
            message = ""
        if message:
            problems.append(
                Problem("note", "part-not-counted", message, nodes=[n["id"] for n in nodes])
            )
        if part.judged:
            problems += _question_problems(graph, part)
    for nodes in _removed(graph, parts).values():
        problems.append(
            Problem(
                "note",
                "part-removed",
                f"“{_removed_label(nodes)}” is a part the league no longer has; it counts 0 until "
                "its nodes are taken out.",
                nodes=[n["id"] for n in nodes],
            )
        )
    return problems + _length_problems(graph, parts)


def _length_problems(graph, parts) -> list[Problem]:
    """An error for each node that combines per-question columns of different length, which the
    engine refuses (``evaluate._lift``). The Average, Trimmed mean or Median of a document or
    interview has one row per question of its current rubric, and none when it is no part of the
    league; of a single question's port it has one row."""
    by_key = {p.key: p for p in parts if p.judged}
    nodes = {n["id"]: n for n in graph["nodes"]}
    into = defaultdict(list)
    for link in graph["links"]:
        if link["from"]["node"] in nodes and link["to"]["node"] in nodes:
            into[link["to"]["node"]].append(link["from"])
    try:
        order = list(
            TopologicalSorter(
                {i: [end["node"] for end in into.get(i, ())] for i in nodes}
            ).static_order()
        )
    except CycleError:
        return []  # the check reports the loop
    columns: dict[str, tuple[int, str]] = {}  # node id: (rows, whose questions)
    problems = []
    for node_id in order:
        kind, sources = nodes[node_id]["type"], into.get(node_id, [])
        if kind in COMBINE_TYPES and sources:
            source = nodes[sources[0]["node"]]
            if source["type"] != "assessed":
                continue
            key = source["settings"].get("part")
            part = by_key.get(key) if isinstance(key, str) else None  # a forged list is no key
            if sources[0]["port"] != "scores":
                rows = 1
            else:
                rows = len(question_rows(part.item)) if part else 0
            name = part.label if part else source.get("label") or source["id"]
            columns[node_id] = (rows, name)
        elif kind in ELEMENTWISE or kind in ("running_count", "running_sum"):
            found = {}
            for end in sources:
                if column := columns.get(end["node"]):
                    found.setdefault(column[0], column[1])
            if len(found) == 1:
                columns[node_id] = next(iter(found.items()))
            elif found:
                (rows, name), (other, other_name) = list(found.items())[:2]
                label = nodes[node_id].get("label") or NODE_TYPES[kind].label
                problems.append(
                    Problem(
                        "error",
                        "question-count",
                        f"“{label}” combines “{name}” with {_questions(rows)} and "
                        f"“{other_name}” with {other}; they must have the same questions.",
                        nodes=[node_id],
                    )
                )
    return problems


def _questions(count: int) -> str:
    return f"{count} question{'' if count == 1 else 's'}"


def _question_problems(graph, part) -> list[Problem]:
    rubric = {row["key"]: row for row in question_rows(part.item)}
    out = []
    for form in item_nodes(graph, part.key):
        if form["type"] != "assessed":
            continue
        known = {q["key"]: q for q in form_questions(form)}
        for key, row in rubric.items():
            if key not in known:
                out.append(
                    Problem(
                        "note",
                        "question-added",
                        f"“{row['label']}” of {part.label} is not in the graph yet: "
                        "add the missing parts to wire it.",
                        nodes=[form["id"]],
                    )
                )
        for key, question in known.items():
            if key not in rubric:
                out.append(
                    Problem(
                        "note",
                        "question-removed",
                        f"“{question.get('label') or key}” is no longer in the rubric of "
                        f"{part.label}; it counts 0 until its port is taken out.",
                        nodes=[form["id"]],
                    )
                )
    return out


def part_status(league, graph, parts=None) -> list[tuple[str, str, str]]:
    """``[(label, status, node id)]`` for the League parts card: each league part, then removed
    ones. Status: ``counts``, ``in the graph, weight 0`` (wired to the result only through a weight
    of 0), ``missing from the graph`` (no node, or not wired to the result) or ``removed from the
    league``. The node id is the part's ``assessed`` or ``competition`` node (``""`` without)."""
    parts = parts_of(league) if parts is None else parts
    reaches = counted_keys(graph, parts)
    counts = counted_keys(graph, parts, nonzero=True)

    def node_id(part):
        nodes = item_nodes(graph, part.key) or stage_carriers_of(graph, part)
        return nodes[0]["id"] if nodes else ""

    rows = [
        (
            p.label,
            "counts"
            if p.key in counts
            else "in the graph, weight 0"
            if p.key in reaches
            else "missing from the graph",
            node_id(p),
        )
        for p in parts
    ]
    rows += [
        (_removed_label(nodes), "removed from the league", nodes[0]["id"])
        for nodes in _removed(graph, parts).values()
    ]
    return rows


@dataclass(frozen=True)
class PartWeight:
    #: What the part counts with in the weights node: ``"80%"`` or ``"x 1"``; ``""`` when it feeds none.
    weight: str = ""
    #: How its value is normalized on the way: ``"to the maximum"``, ``"to the best team"`` or ``""``.
    normalize: str = ""


NORMALIZE_TEXT = {"max": "to the maximum", "best": "to the best team"}


def part_weights(graph, parts) -> dict[str, PartWeight]:
    """``{part key: PartWeight}``: what each part counts with, read from the graph by following the
    part's wires (through Normalize, Mean and arithmetic) to the entry of the weights node it feeds;
    parts that share an entry say so."""
    found = {}
    index = Index(graph)
    for part in parts:
        nodes = stage_carriers_of(graph, part, index)
        node = next(
            (
                n
                for t in ("part_score", "competition", "allstages", "assessed")
                for n in nodes
                if n["type"] == t
            ),
            None,
        )
        found[part.key] = _weight_of(node["id"], index) if node else (PartWeight(), "")
    feeders = Counter(entry for _weight, entry in found.values() if entry)
    out = {}
    for key, (weight, entry) in found.items():
        if entry and feeders[entry] > 1 and weight.weight:
            weight = replace(weight, weight=f"{weight.weight} shared by {feeders[entry]} parts")
        out[key] = weight
    return out


def _weight_of(start, index) -> tuple[PartWeight, str]:
    seen, stack, modes = set(), [start], []
    while stack:
        current = stack.pop(0)
        if current in seen:
            continue
        seen.add(current)
        node = index.by_id[current]
        if node["type"] == "normalize" and node["settings"].get("mode") in NORMALIZE_TEXT:
            modes.append(NORMALIZE_TEXT[node["settings"]["mode"]])
        for target_id, port in index.out.get(current, []):
            target = index.by_id.get(target_id)
            if target and target["type"] == "weighted" and port.startswith("in."):
                entry = _weight_of_entry(target, port)
                if entry is not None:
                    percent = target["settings"].get("mode") == "percent"
                    text = f"{entry['weight']}%" if percent else f"x {entry['weight']}"
                    return PartWeight(text, " and ".join(dict.fromkeys(modes))), entry["key"]
            else:
                stack.append(target_id)
    return PartWeight(), ""
