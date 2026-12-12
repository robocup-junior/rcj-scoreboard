"""The soccer Overall ranking (#402): the award total, in points, from the league's Overall graph.

The total and its parts come from the league's Overall graph (``documents.graphs.overall``): the
gameplay points from its Places node (Table 1), the documents part and the interview, sportsmanship
and community scores from what it wires into the total. The graph is edited on the Overall tab
(bundled: gameplay + documents + the interview, sportsmanship and community scores). Hand-entered
scores are the inputs of its Typed-in score nodes, and the interview is computed from the league's
interview when it counts toward the ranking (a score entered by hand overrides it). Ties go to the
better gameplay place. A team with no gameplay place, no scored document or no interview score is
incomplete (it counts 0 for that part).

Two hand overrides sit on top (D-V4-14): a team's total, and a team's gameplay points, which
replace the Places node's points for that team while the rest of the graph runs as usual.
"""

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from fractions import Fraction

from core.models import League, Team
from core.rule_graph.evaluate import evaluate_scores
from documents.graphs import overall
from interviews.ranking import interview_values
from soccer.models import AwardScore


def overrides_for(tournament) -> dict[int, dict]:
    """``{team id: {"total": Decimal, "reason": str}}``: totals an organizer set by hand."""
    out = {}
    for key, value in ((tournament.award_scoring or {}).get("overrides") or {}).items():
        try:
            out[int(key)] = {"total": Decimal(str(value["total"])), "reason": value["reason"]}
        except KeyError, ValueError, InvalidOperation, TypeError:
            continue
    return out


def gameplay_overrides_for(tournament) -> dict[int, dict]:
    """``{team id: {"points": Decimal, "reason": str}}``: gameplay points set by hand."""
    out = {}
    for key, value in ((tournament.award_scoring or {}).get("gameplay_overrides") or {}).items():
        try:
            out[int(key)] = {"points": Decimal(str(value["points"])), "reason": value["reason"]}
        except KeyError, ValueError, InvalidOperation, TypeError:
            continue
    return out


def maxima_of(graph: dict) -> dict[str, Decimal]:
    """``{criterion: highest score}`` of the hand-entered scores the graph reads: a Typed-in score
    node's maximum, and for the interview, when it is computed, what the interviews part is scaled
    to. A criterion the graph does not read has no entry."""
    found = {}
    for node in graph["nodes"]:
        settings = node["settings"]
        if node["type"] == "hand":
            found[settings.get("key")] = Decimal(str(settings.get("max") or 0))
        elif node["type"] == "part" and settings.get("part") == overall.INTERVIEWS_KEY:
            scale = overall.scale_of(graph, node)
            if scale:
                found[AwardScore.Criterion.INTERVIEW.value] = overall.decimal_of(scale)
    return {c: found[c] for c in AwardScore.Criterion.values if c in found}


def _fed_by(graph: dict, node_type: str, port: str) -> tuple[str, str] | None:
    """The ``(node id, port)`` wired into ``port`` of the first node of ``node_type``."""
    for link in graph["links"]:
        target = link["to"]
        if target["port"] == port and any(
            n["id"] == target["node"] and n["type"] == node_type for n in graph["nodes"]
        ):
            return link["from"]["node"], link["from"]["port"]
    return None


@dataclass
class AwardRow:
    team: Team
    place: int | None
    #: The Places node's points (Table 1), or the organizer's hand-set value.
    gameplay: Decimal
    #: What the graph's documents part adds to the total, in points.
    document_points: Decimal = Decimal(0)
    hand_saved: dict = field(default_factory=dict)  # criterion -> Decimal, None when not entered
    total: Decimal = Decimal(0)
    rank: int | None = None
    #: What is missing ("no gameplay place", "no scored document", "no interview score"): that
    #: part counts 0.
    incomplete: list = field(default_factory=list)
    #: D-V4-14: the computed total, kept when an organizer overrode it by hand.
    computed_total: Decimal | None = None
    override_reason: str = ""
    #: The computed gameplay points, kept when an organizer overrode them by hand.
    computed_gameplay: Decimal | None = None
    gameplay_reason: str = ""
    #: The interview points computed from the interviewers' scores (``None``: none, or the
    #: league's interview does not count); a hand-entered interview score overrides them.
    computed_interview: Decimal | None = None

    @property
    def overridden(self) -> bool:
        return bool(self.override_reason)


@dataclass
class AwardRanking:
    rows: list[AwardRow]
    #: The hand-entered scores the league's graph reads, with their highest value.
    maxima: dict
    has_gameplay: bool
    #: The league's interview counts toward the ranking: its points are computed.
    interview_computed: bool = False

    @property
    def criteria(self) -> list[str]:
        return list(self.maxima)


def award_ranking(league: League) -> AwardRanking:
    """The league's ranking, through the league's Overall graph."""
    parts = overall.parts_of(league)
    graph = overall.graph_of(league)
    pv = overall.values(league, parts, graph)
    teams = list(league.teams.order_by("name"))
    runs = overall.runs_of(graph, parts, pv, [team.pk for team in teams])
    outputs: dict = {}
    totals = evaluate_scores(graph, runs, node_outputs=outputs)
    missing = overall.incomplete(graph, parts, pv)

    # A hand-set gameplay value replaces the Places node's points for that team, and the graph
    # runs again from there (so the total follows it, through whatever weight the graph gives).
    places_nodes = [n["id"] for n in graph["nodes"] if n["type"] == "places"]
    computed_points = (
        {team_id: out[places_nodes[0]]["points"] for team_id, out in outputs.items()}
        if places_nodes
        else {}
    )
    gameplay_over = gameplay_overrides_for(league.tournament) if places_nodes else {}
    gameplay_over = {t: o for t, o in gameplay_over.items() if t in runs}
    if gameplay_over:
        outputs = {
            t: {n: {"points": Fraction(o["points"])} for n in places_nodes}
            for t, o in gameplay_over.items()
        }
        totals = evaluate_scores(graph, runs, node_outputs=outputs)

    maxima = maxima_of(graph)
    documents = _fed_by(graph, "weighted", "in.documents")
    interview_key = AwardScore.Criterion.INTERVIEW.value
    interview_computed = interview_key in maxima and any(
        p.key == overall.INTERVIEWS_KEY for p in parts
    )
    interview_scale = maxima.get(interview_key)
    hand_saved = {
        t: {c: None for c in maxima} | {c: overall.decimal_of(v) for c, v in h.items()}
        for t, h in pv.hand.items()
    }
    if interview_computed and any(h.get(interview_key) is not None for h in hand_saved.values()):
        # An entered score replaced the interview's value in the graph; the computed one is shown beside it.
        shares = {t: overall.decimal_of(v) for t, v in interview_values(league).items()}
    else:
        shares = {
            t: overall.decimal_of(v) for t, v in pv.scores.get(overall.INTERVIEWS_KEY, {}).items()
        }

    total_over = overrides_for(league.tournament)
    rows = []
    for team in teams:
        place = pv.scores[overall.GAMEPLAY_KEY].get(team.pk)
        row = AwardRow(
            team=team,
            place=None if place is None else int(place),
            gameplay=overall.decimal_of(
                outputs[team.pk][places_nodes[0]]["points"] if places_nodes else None
            ),
            hand_saved=hand_saved[team.pk],
            incomplete=missing[team.pk],
        )
        hand_gameplay = gameplay_over.get(team.pk)
        if hand_gameplay is not None:
            row.computed_gameplay = overall.decimal_of(computed_points[team.pk])
            row.gameplay_reason = hand_gameplay["reason"]
        if documents:
            row.document_points = overall.decimal_of(
                outputs[team.pk][documents[0]].get(documents[1])
            )
        if interview_computed and team.pk in shares:
            row.computed_interview = (shares[team.pk] / 100 * interview_scale).quantize(
                Decimal("0.01")
            )
        row.total = row.computed_total = overall.decimal_of(totals[team.pk])
        override = total_over.get(team.pk)
        if override is not None:
            row.total, row.override_reason = override["total"], override["reason"]
        rows.append(row)

    # Highest total first; a tie goes to the better gameplay place (no place: last). A team that
    # is incomplete or has a total of 0 gets no rank (``None``) and is listed after the ranked.
    def ranked(row):
        return not row.incomplete and row.total > 0

    rows.sort(
        key=lambda r: (
            not ranked(r),
            -r.total,
            (r.place if r.place is not None else float("inf")) if ranked(r) else 0,
            r.team.name,
        )
    )
    rank, previous = 0, None
    for index, row in enumerate(rows, start=1):
        if not ranked(row):
            row.rank = None
            continue
        key = (row.total, row.place)
        if key != previous:
            rank, previous = index, key
        row.rank = rank
    return AwardRanking(rows, maxima, bool(pv.scores[overall.GAMEPLAY_KEY]), interview_computed)
