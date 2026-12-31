"""The soccer Overall ranking (#402): the award total, in points, from the league's scoring graph.

The total and its parts come from the league's scoring graph (``documents.graphs.overall``): the
gameplay points from its Places node (Table 1), the documents from what it feeds the total's
``documents`` entry, the interview, sportsmanship and community scores from its Typed-in score
nodes (the interview's computed value is what is wired into the interview node's ``else`` input).
Ties go to the better gameplay place. A team with no gameplay place, no scored document or no
interview score is incomplete (it counts 0 for that part).

Two hand overrides sit on top (D-V4-14): a team's total, and a team's gameplay points, which
replace the Places node's points for that team (``overall.evaluate`` pins them) while the rest of
the graph runs as usual.
"""

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from core.concurrency import snapshot_token
from core.models import League, Team
from core.rule_graph.evaluate import evaluate_scores
from core.rule_graph.nodes import decimal_or_zero
from documents.graphs import overall
from documents.graphs.parts import INTERVIEW
from soccer.models import AwardScore


def override_token(team, tournament, key):
    stored = (tournament.award_scoring or {}).get(key) or {}
    return snapshot_token(team, {key: stored.get(str(team.pk))})


def _decimal_overrides(tournament, store_key: str, value_field: str) -> dict[int, dict]:
    out = {}
    for key, value in ((tournament.award_scoring or {}).get(store_key) or {}).items():
        try:
            out[int(key)] = {
                value_field: Decimal(str(value[value_field])),
                "reason": value["reason"],
            }
        except KeyError, ValueError, InvalidOperation, TypeError:
            continue
    return out


def overrides_for(tournament) -> dict[int, dict]:
    """``{team id: {"total": Decimal, "reason": str}}``: totals an organizer set by hand."""
    return _decimal_overrides(tournament, "overrides", "total")


def gameplay_overrides_for(tournament) -> dict[int, dict]:
    """``{team id: {"points": Decimal, "reason": str}}``: gameplay points set by hand."""
    return _decimal_overrides(tournament, "gameplay_overrides", "points")


def maxima_of(graph: dict) -> dict[str, Decimal]:
    """``{criterion: highest score}`` of the typed-in scores the graph reads (its Typed-in score
    nodes). A criterion the graph has no node for has no entry."""
    found = {
        n["settings"].get("key"): overall.decimal_of(decimal_or_zero(n["settings"].get("max")))
        for n in graph["nodes"]
        if n["type"] == "hand"
    }
    return {c: found[c] for c in AwardScore.Criterion.values if c in found}


def _source(graph: dict, node_id: str, port: str) -> tuple[str, str] | None:
    """The ``(node id, port)`` wired into input ``port`` of node ``node_id``."""
    for link in graph["links"]:
        if link["to"]["node"] == node_id and link["to"]["port"] == port:
            return link["from"]["node"], link["from"]["port"]
    return None


def _node_source(graph: dict, node_type: str, port: str):
    """``_source`` of input ``port`` of the first ``node_type`` node that is wired in."""
    for node in graph["nodes"]:
        if node["type"] == node_type:
            found = _source(graph, node["id"], port)
            if found:
                return found
    return None


def _computed_interview(graph: dict) -> tuple[str, str] | None:
    """The ``(node id, port)`` the interview points come from: what an If takes in place of the
    typed-in interview score (``then`` is that Typed-in score; ``else`` is the computed number)."""
    for hand in graph["nodes"]:
        if hand["type"] == "hand" and hand["settings"].get("key") == AwardScore.Criterion.INTERVIEW:
            for node in graph["nodes"]:
                if node["type"] == "if" and _source(graph, node["id"], "then") == (
                    hand["id"],
                    "value",
                ):
                    return _source(graph, node["id"], "else")
    return None


@dataclass
class AwardRow:
    team: Team
    place: int | None
    #: The Places node's points (Table 1), or the organizer's hand-set value; ``None`` when the
    #: graph has no Places node.
    gameplay: Decimal | None
    #: What the graph's documents part adds to the total, in points; ``None`` when the graph
    #: feeds no documents into its weights.
    document_points: Decimal | None = None
    hand_saved: dict = field(default_factory=dict)  # criterion -> Decimal, None when not entered
    #: ``None`` while the league's score is undefined (``AwardRanking.defined``) and no total was
    #: set by hand for the team.
    total: Decimal | None = Decimal(0)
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

    gameplay_token: str = ""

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
    #: Whether the league's graph works out a score (else no total, no rank, teams by name: a
    #: total an organizer set by hand still counts) and, when it could not be worked out, why.
    defined: bool = True
    error: str = ""

    @property
    def criteria(self) -> list[str]:
        return list(self.maxima)


def award_ranking(league: League, evaluation=None) -> AwardRanking:
    """The league's ranking, through the league's scoring graph. ``evaluation`` is an
    ``overall.evaluate`` of the league the caller already has."""
    teams = list(league.teams.order_by("name"))
    ev = evaluation or overall.evaluate(league)
    graph, pv = ev.graph, ev.values
    places_node = next((n["id"] for n in graph["nodes"] if n["type"] == "places"), None)
    gameplay_over = gameplay_overrides_for(league.tournament) if places_node else {}
    computed = {}
    if gameplay_over and not ev.error:
        # What Places gives the overridden teams without the override, for "Computed N". A graph
        # that cannot be worked out has none: the ranking is undefined, as the Overall shows.
        ids = [t.pk for t in teams]
        free = {}
        try:
            evaluate_scores(graph, overall.runs_of(graph, pv, ids), node_outputs=free)
        except overall.EVALUATION_ERRORS:
            free = {}
        computed = {t: free[t][places_node]["points"] for t in gameplay_over if t in free}

    maxima = maxima_of(graph)
    documents = _node_source(graph, "weighted", "in.documents")
    interview = _computed_interview(graph)
    interviewed = set().union(*(pv.judged[p.key].scored for p in ev.parts if p.kind == INTERVIEW))

    total_over = overrides_for(league.tournament)
    rows = []
    for team in teams:
        out = ev.outputs[team.pk]
        place = pv.scores.get("gameplay", {}).get(team.pk)
        row = AwardRow(
            team=team,
            place=None if place is None else int(place),
            gameplay=(
                overall.decimal_of(out[places_node]["points"]) if places_node in out else None
            ),
            hand_saved={
                c: overall.decimal_of(pv.hand[team.pk][c]) if c in pv.hand[team.pk] else None
                for c in maxima
            },
            incomplete=ev.incomplete[team.pk],
        )
        hand_gameplay = gameplay_over.get(team.pk)
        if hand_gameplay is not None and team.pk in computed:
            row.computed_gameplay = overall.decimal_of(computed[team.pk])
            row.gameplay_reason = hand_gameplay["reason"]
        if documents:
            row.document_points = overall.decimal_of(out.get(documents[0], {}).get(documents[1]))
        if interview and team.pk in interviewed:
            row.computed_interview = overall.decimal_of(out.get(interview[0], {}).get(interview[1]))
        row.total = row.computed_total = ev.totals[team.pk]  # None: undefined
        override = total_over.get(team.pk)
        if override is not None:
            row.total, row.override_reason = override["total"], override["reason"]
        rows.append(row)

    # Highest total first; a tie goes to the better gameplay place (no place: last). A team that
    # is incomplete or has a total of 0 gets no rank (``None``) and is listed after the ranked.
    def ranked(row):
        return row.total is not None and not row.incomplete and row.total > 0

    rows.sort(
        key=lambda r: (
            not ranked(r),
            -(r.total or 0),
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
    return AwardRanking(
        rows, maxima, bool(pv.scores.get("gameplay")), interview is not None, ev.defined, ev.error
    )
