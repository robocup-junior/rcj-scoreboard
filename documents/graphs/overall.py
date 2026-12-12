"""The Overall graph of a league: its parts, their values per team, and the total through the graph.

A *part* is one thing the league scores: a run stage or Technical Challenge (Rescue), the gameplay
place (Soccer), a counting document, the interviews. The graph (the league's own, else the bundled
one built from its parts) wires the parts into one number per team; the part provider decides what
is missing (that flags a team incomplete), the graph does not know "incomplete".
"""

import copy
from collections import Counter
from dataclasses import dataclass, field, replace
from decimal import Decimal
from fractions import Fraction

from core.rule_graph import model
from core.rule_graph.check import Problem, check, errors
from core.rule_graph.evaluate import evaluate_scores
from documents.graphs import bundled, rubric
from documents.models import RankingSettings
from documents.scoring import counting_documents
from interviews.ranking import interview_counts, interview_values
from rescue.ranking_stages import stage_values, stages_of
from soccer.models import AwardScore
from soccer.results.gameplay import gameplay_places

RUN, CHALLENGE, DOCUMENT, INTERVIEWS, GAMEPLAY = (
    "run",
    "challenge",
    "document",
    "interviews",
    "gameplay",
)
INTERVIEWS_KEY, GAMEPLAY_KEY = "interviews", "gameplay"
UNITS = {RUN: "%", CHALLENGE: "%", DOCUMENT: "points", INTERVIEWS: "%", GAMEPLAY: "place"}


@dataclass(frozen=True)
class Part:
    key: str  # "stage:<pk>", "document:<pk>", "interviews" or "gameplay"
    label: str
    kind: str
    stage: object = None
    document: object = None


@dataclass
class PartValues:
    #: ``{part key: {team id: Fraction | None}}``; ``None``: the team has no value in the part.
    scores: dict = field(default_factory=dict)
    #: ``{part key: Fraction | None}``: the rubric maximum of a document, else ``None``.
    maxes: dict = field(default_factory=dict)
    #: ``{team id: [part key, ...]}``: what the team lacks, as the old Overall flagged it.
    missing: dict = field(default_factory=dict)
    hand: dict = field(default_factory=dict)  # {team id: {criterion: Fraction}}


def parts_of(league) -> list[Part]:
    """The league's parts in display order: run stages and Technical Challenges (Rescue) or the
    gameplay place (Soccer), the counting documents, the interviews when they count."""
    if league.league_type == "rescue":
        parts = [
            Part(
                f"stage:{stage.pk}",
                stage.name,
                RUN if stage.stage_type != "technical_challenge" else CHALLENGE,
                stage=stage,
            )
            for stage in stages_of(league)
        ]
    else:
        parts = [Part(GAMEPLAY_KEY, "Gameplay", GAMEPLAY)]
    parts += [
        Part(f"document:{d.pk}", d.name, DOCUMENT, document=d) for d in counting_documents(league)
    ]
    if interview_counts(league):
        parts.append(Part(INTERVIEWS_KEY, "Interviews", INTERVIEWS))
    return parts


def _next_to(graph, node_id, port):
    """The ``(node, port)`` ends the output ``node_id.port`` is wired to."""
    return [
        (link["to"]["node"], link["to"]["port"])
        for link in model.links_from(graph, node_id)
        if link["from"]["port"] == port
    ]


def scale_of(graph, node) -> Fraction | None:
    """What the interviews part is scaled to: the ``to`` of the Normalize it feeds, the interview
    maximum in Soccer (points are rounded to 0.01 there, as they always were)."""
    for target, port in _next_to(graph, node["id"], "score"):
        n = model.node(graph, target)
        if n["type"] == "normalize" and port == "value":
            to = Fraction(str(n["settings"].get("to") or 0))
            return to if to > 0 else None
    return None


def _round_points(share: Fraction, scale: Fraction | None) -> Fraction:
    """A 0..100 share as the points of ``scale``, to 0.01, back as a share."""
    if not scale:
        return share
    return round(share * scale / 100, 2) * 100 / scale


def values(league, parts, graph=None) -> PartValues:
    """Every part's value per team and what each team lacks. ``graph`` only tells Soccer's
    interview points what they are scaled to."""
    team_ids = list(league.teams.values_list("pk", flat=True))
    out = PartValues()
    hand = {team_id: {} for team_id in team_ids}
    for team_id, criterion, points in AwardScore.objects.filter(team__league=league).values_list(
        "team_id", "criterion", "points"
    ):
        hand[team_id][criterion] = Fraction(str(points))
    out.hand = hand
    soccer = league.league_type != "rescue"
    docs = [p for p in parts if p.kind == DOCUMENT]
    reviewed_anywhere = set()
    for part in parts:
        scores, out.maxes[part.key] = {}, None
        if part.kind in (RUN, CHALLENGE):
            scores = {t: Fraction(str(v)) for t, v in stage_values(part.stage).items()}
        elif part.kind == DOCUMENT:
            rows = rubric.scores_for_document(part.document)
            scores = {t: Fraction(str(r["score"])) for t, r in rows.items()}
            reviewed_anywhere |= {t for t, r in rows.items() if r["reviewed"]}
            out.maxes[part.key] = Fraction(
                str(next(iter(rows.values()))["max_points"] if rows else 0)
            )
        elif part.kind == INTERVIEWS:
            node = next(
                (
                    n
                    for n in (graph or {}).get("nodes", [])
                    if n["type"] == "part" and n["settings"].get("part") == part.key
                ),
                None,
            )
            scale = scale_of(graph, node) if soccer and node else None
            scores = {
                t: _round_points(Fraction(str(v)), scale if soccer else None)
                for t, v in interview_values(league).items()
            }
            if soccer and scale:
                for team_id, saved in ((t, h.get("interview")) for t, h in hand.items()):
                    if saved is not None:
                        scores[team_id] = saved * 100 / scale
        elif part.kind == GAMEPLAY:
            scores = {t: Fraction(p) for t, p in gameplay_places(league).items()}
        out.scores[part.key] = scores
    for team_id in team_ids:
        no_document = bool(docs) and team_id not in reviewed_anywhere
        out.missing[team_id] = [
            p.key
            for p in parts
            if (no_document if p.kind == DOCUMENT else team_id not in out.scores[p.key])
        ]
    return out


def counted_keys(graph, parts, *, nonzero=False) -> set[str]:
    """The keys of the parts that lead to Final; with ``nonzero`` not through a weight of 0."""
    keys = {p.key for p in parts}
    results = {n["id"] for n in graph["nodes"] if n["type"] == "result"}
    counted = set()
    for node in graph["nodes"]:
        key = node["settings"].get("part") if node["type"] == "part" else None
        if key in keys and key not in counted and _reaches(graph, node["id"], results, nonzero):
            counted.add(key)
    return counted


def _reaches(graph, start, goals, nonzero) -> bool:
    seen, stack = set(), [start]
    while stack:
        current = stack.pop()
        if current in goals:
            return True
        if current in seen:
            continue
        seen.add(current)
        for link in model.links_from(graph, current):
            target = model.node(graph, link["to"]["node"])
            if (
                nonzero
                and target
                and target["type"] == "weighted"
                and link["to"]["port"].startswith("in.")
            ):
                entry = next(
                    (
                        e
                        for e in target["settings"].get("entries", [])
                        if e["key"] == link["to"]["port"][3:]
                    ),
                    None,
                )
                if entry is None or Fraction(str(entry["weight"])) == 0:
                    continue
            stack.append(link["to"]["node"])
    return False


MISSING = {
    DOCUMENT: "no scored document",
    INTERVIEWS: "no interview score",
    GAMEPLAY: "no gameplay place",
    CHALLENGE: "no {} score",
    RUN: "no runs in {}",
}


def incomplete(graph, parts, pv) -> dict[int, list[str]]:
    """``{team id: [what is missing]}`` for the parts that count, each sentence once."""
    counted = counted_keys(graph, parts, nonzero=True)
    by_key = {p.key: p for p in parts}
    out = {}
    for team_id, lacking in pv.missing.items():
        sentences = []
        for key in lacking:
            part = by_key[key]
            text = MISSING[part.kind].format(part.label)
            if key in counted and text not in sentences:
                sentences.append(text)
        out[team_id] = sentences
    return out


def default_graph(league) -> dict:
    """The bundled Overall graph of the league's sport, built from its parts."""
    parts = parts_of(league)
    if league.league_type == "rescue":
        return bundled.overall_graph("rescue", parts)
    return bundled.overall_graph("soccer", parts)


def graph_of(league, parts=None) -> dict:
    """The league's own graph when it has one that passes the check, else the bundled one."""
    row = RankingSettings.objects.filter(league=league).select_related("scoring_graph").first()
    if row and row.scoring_graph_id:
        try:
            definition = row.scoring_graph.definition
            if not errors(check(model.read(definition))):
                return definition
        except model.GraphFormatError:
            pass
    return default_graph(league)


def runs_of(graph, parts, pv, team_ids) -> dict:
    """``{team id: {input node id: value}}`` for the part, hand-entered and all-stages nodes."""
    run_keys = [p.key for p in parts if p.kind == RUN]
    runs = {t: {} for t in team_ids}
    for node in graph["nodes"]:
        settings = node["settings"]
        for team_id in team_ids:
            if node["type"] == "part":
                key = settings.get("part")
                score = pv.scores.get(key, {}).get(team_id)
                runs[team_id][node["id"]] = {"score": score, "max": pv.maxes.get(key)}
            elif node["type"] == "hand":
                runs[team_id][node["id"]] = pv.hand[team_id].get(settings.get("key"))
            elif node["type"] == "allstages":
                total = sum((pv.scores[k].get(team_id) or 0 for k in run_keys), Fraction(0))
                count = len(run_keys)
                runs[team_id][node["id"]] = (
                    total / count if count and settings.get("combine") != "sum" else total
                )
    return runs


def decimal_of(value) -> Decimal:
    """A part value or total as a ``Decimal`` (28 digits); ``None`` is 0."""
    if value is None:
        return Decimal(0)
    value = Fraction(value)
    return Decimal(value.numerator) / Decimal(value.denominator)


@dataclass
class Evaluated:
    parts: list[Part]
    values: PartValues
    #: ``{team id: total}``, unrounded (28 digits).
    totals: dict[int, Decimal]
    #: ``{team id: [what is missing]}``: the sentences that flag a team incomplete.
    incomplete: dict[int, list[str]]


def evaluate(league) -> Evaluated:
    """The league's parts, their values and the totals through its Overall graph, for every team."""
    parts = parts_of(league)
    graph = graph_of(league)
    pv = values(league, parts, graph)
    team_ids = list(league.teams.values_list("pk", flat=True))
    totals = evaluate_scores(graph, runs_of(graph, parts, pv, team_ids))
    return Evaluated(
        parts, pv, {t: decimal_of(totals[t]) for t in team_ids}, incomplete(graph, parts, pv)
    )


def results(league) -> tuple[dict[int, Decimal], dict[int, list[str]]]:
    """``({team id: total}, {team id: what is missing})``: the totals unrounded and the sentences
    that flag a team incomplete, for every team of the league."""
    evaluated = evaluate(league)
    return evaluated.totals, evaluated.incomplete


def compute(league) -> dict[int, Decimal]:
    """``{team id: total}`` of the league's Overall graph."""
    return results(league)[0]


def _has_node(graph, key) -> list[dict]:
    return [n for n in graph["nodes"] if n["type"] == "part" and n["settings"].get("part") == key]


def sync_parts(graph, parts) -> dict:
    """A copy of ``graph`` with an unwired ``part`` node for each league part it has none for."""
    graph = copy.deepcopy(graph)
    taken = {n["id"] for n in graph["nodes"]}
    y = max((n.get("pos", {}).get("y", 0) for n in graph["nodes"]), default=0)
    for part in parts:
        if _has_node(graph, part.key):
            continue
        node_id, n = f"part_{bundled.slug(part.key)}", 1
        while node_id in taken:
            n += 1
            node_id = f"part_{bundled.slug(part.key)}_{n}"
        taken.add(node_id)
        y += bundled.ROW
        graph["nodes"].append(
            {
                "id": node_id,
                "type": "part",
                "label": part.label,
                "settings": {"part": part.key, "unit": UNITS[part.kind]},
                "pos": {"x": 40, "y": y},
                "binds": "",
            }
        )
    return graph


def part_problems(graph, parts) -> list[Problem]:
    """What is wrong with the graph's parts: a league part that does not count, a part node of a
    part the league no longer has."""
    keys = {p.key for p in parts}
    counted = counted_keys(graph, parts)
    problems = []
    for part in parts:
        nodes = _has_node(graph, part.key)
        if not nodes:
            message = f"{part.label} has no node in this graph, so it adds nothing."
        elif part.key not in counted:
            message = f"{part.label} is not counted: no wire leads from it to the final score."
        else:
            continue
        problems.append(
            Problem("note", "part-not-counted", message, nodes=[n["id"] for n in nodes])
        )
    for node in graph["nodes"]:
        if node["type"] == "part" and node["settings"].get("part") not in keys:
            problems.append(
                Problem(
                    "note",
                    "part-removed",
                    f"“{node.get('label') or node['id']}” is a part the league no longer has; "
                    "it counts 0 until the node is taken out.",
                    nodes=[node["id"]],
                )
            )
    return problems


def part_status(league, graph, parts=None) -> list[tuple[str, str]]:
    """``[(label, status)]`` for the League parts card: each league part, then removed ones.
    ``parts``: ``parts_of(league)`` when the caller already has it."""
    parts = parts_of(league) if parts is None else parts
    counted = counted_keys(graph, parts)
    rows = [
        (
            p.label,
            "counts"
            if p.key in counted
            else "not counted"
            if _has_node(graph, p.key)
            else "no node",
        )
        for p in parts
    ]
    rows += [
        (n.get("label") or n["id"], "removed from the league")
        for n in graph["nodes"]
        if n["type"] == "part" and n["settings"].get("part") not in {p.key for p in parts}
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
    part's wires (through Normalize and arithmetic) to the entry of the weights node it feeds."""
    found = {}
    for part in parts:
        node = next(iter(_has_node(graph, part.key)), None)
        found[part.key] = _weight_of(graph, node["id"]) if node else (PartWeight(), "")
    feeders = Counter(entry for _weight, entry in found.values() if entry)
    out = {}
    for key, (weight, entry) in found.items():
        if entry and feeders[entry] > 1 and weight.weight:
            weight = replace(weight, weight=f"{weight.weight} shared by {feeders[entry]} parts")
        out[key] = weight
    return out


def _weight_of(graph, start) -> tuple[PartWeight, str]:
    seen, stack, modes = set(), [start], []
    while stack:
        current = stack.pop()
        if current in seen:
            continue
        seen.add(current)
        node = model.node(graph, current)
        if node["type"] == "normalize" and node["settings"].get("mode") in NORMALIZE_TEXT:
            modes.append(NORMALIZE_TEXT[node["settings"]["mode"]])
        for link in model.links_from(graph, current):
            target = model.node(graph, link["to"]["node"])
            port = link["to"]["port"]
            if target["type"] == "weighted" and port.startswith("in."):
                entry = next(
                    (e for e in target["settings"].get("entries", []) if e["key"] == port[3:]),
                    None,
                )
                if entry is not None:
                    unit = "%" if target["settings"].get("mode") == "percent" else ""
                    text = f"{entry['weight']}%" if unit else f"x {entry['weight']}"
                    return PartWeight(text, " and ".join(dict.fromkeys(modes))), entry["key"]
            else:
                stack.append(link["to"]["node"])
    return PartWeight(), ""
