"""The bundled scoring graphs: today's formulas as one rule graph per league.

A league's graph holds a chain per document and per interview (its judges' form, trimmed average,
penalty and rounding), a node per run stage, Technical Challenge and gameplay place, and the nodes
that weigh them into the ranking score. The library rows (``LIBRARY``) are written for a typical
league of each catalog kind with *role keys* (``run#1``, ``document#2``, ``interview#1``,
``gameplay``); ``documents.graphs.adopt`` rebinds them to a league's real parts.
"""

import copy
import re
from decimal import Decimal

from core.league_catalog import BY_KEY, CATALOG
from core.rule_graph import model
from core.rule_graph.catalogue import NODE_TYPES, port_of
from documents.graphs.parts import CHALLENGE, DOCUMENT, GAMEPLAY, GAMEPLAY_KEY, INTERVIEW, RUN, Part

YEAR = 2026
COLUMN, ROW = 230, 120
#: The weights of Rescue's percent graph: the first run stage and the documents together.
MAIN_WEIGHT, DOCUMENTS_WEIGHT = "80", "20"
SOCCER_MAXIMA = {"documents": "13", "interview": "5", "sportsmanship": "3", "community": "5"}

ROLE = re.compile(r"^(run|challenge|document|interview)#(\d+)$")
#: A document or interview named by its template's ``uid`` (``documents.graphs.templates``): the
#: part is whichever of the league's documents was made from that template.
UID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
TEMPLATE_ROLE = re.compile(rf"^(document|interview)#({UID})$")


def slug(text) -> str:
    """A readable node id fragment: ``stage:12`` -> ``stage_12``, ``run#1`` -> ``run_1``."""
    return re.sub(r"[^a-z0-9]+", "_", str(text).lower()).strip("_") or "x"


def number_text(value) -> str:
    """A setting number as text without exponent or trailing zeros (``Decimal(80)`` -> ``80``)."""
    return format(Decimal(str(value)).normalize(), "f")


def new_graph(name: str) -> dict:
    return {
        "format": model.FORMAT,
        "version": model.VERSION,
        "name": name,
        "league": "ranking",
        "nodes": [],
        "links": [],
    }


def node_of(id, type, x, y, label="", **settings) -> dict:
    """A node with the catalogue's defaults under ``settings``, placed on the grid (``x``, ``y``
    are columns and rows)."""
    spec = NODE_TYPES[type]
    node = {
        "id": id,
        "type": type,
        "label": label or spec.label,
        "settings": {**copy.deepcopy(spec.defaults), **settings},
        "pos": {"x": 40 + int(x * COLUMN), "y": 40 + int(y * ROW)},
    }
    if spec.kind == "input":
        node["binds"] = ""
    return node


def connect(graph: dict, src: str, dst: str) -> None:
    """Wire ``"node.port"`` to ``"node.port"``; the link type comes from the source port."""
    a, port = src.split(".", 1)
    b, into = dst.split(".", 1)
    taken = {link["id"] for link in graph["links"]}
    number = len(taken) + 1
    while f"l{number}" in taken:
        number += 1
    graph["links"].append(
        {
            "id": f"l{number}",
            "type": port_of(model.node(graph, a), port).type,
            "from": {"node": a, "port": port},
            "to": {"node": b, "port": into},
        }
    )


def add_chain(graph: dict, chain: dict) -> None:
    graph["nodes"].extend(chain["nodes"])
    for src, dst in chain["wires"]:
        connect(graph, src, dst)


def chain_for(part, questions=None, *, prefix=None, x=0, y=0) -> dict:
    """The nodes of one document's or interview's chain, placed from column ``x``, row ``y``:
    ``assessed.scores -> trim(drop 1, from 5) -> sum -> min(assessed.max) -> [multiply(assessed.factor),
    "Late penalty" ->] round(2, even) -> part_score -> normalize(max = assessed.max, to 100)``. A
    document has the late penalty, an interview none.

    ``part``: a ``Part`` (kind ``document`` or ``interview``); ``questions``: the rubric's
    ``{key, label, top}`` rows (``parts.question_rows``) for the ``assessed`` node. Returns
    ``{"nodes", "wires", "id": the prefix, "score": the part score node id, "out": the
    ``node.port`` of the normalized value}``; ``add_chain`` puts it in a graph."""
    prefix = prefix or slug(part.key)
    label = part.label
    penalty = part.kind == DOCUMENT
    n = lambda suffix: f"{prefix}_{suffix}"  # noqa: E731
    nodes = [
        node_of(n("item"), "assessed", x, y, label, part=part.key, questions=list(questions or [])),
        node_of(n("trim"), "trim", x + 1, y),
        node_of(n("sum"), "sum", x + 2, y),
        node_of(n("cap"), "min", x + 3, y, "At most the rubric maximum"),
        node_of(n("round"), "round", x + 5, y, "Round to 0.01", decimals=2, mode="even"),
        node_of(n("score"), "part_score", x + 6, y, "Score on its pages"),
        node_of(
            n("norm"), "normalize", x + 7, y, f"{label} in %", mode="max", maximum="100", to="100"
        ),
    ]
    wires = [
        (n("item") + ".scores", n("trim") + ".scores"),
        (n("trim") + ".value", n("sum") + ".in"),
        (n("sum") + ".out", n("cap") + ".values"),
        (n("item") + ".max", n("cap") + ".values"),
        (n("round") + ".out", n("score") + ".value"),
        (n("score") + ".score", n("norm") + ".value"),
        (n("item") + ".max", n("norm") + ".maximum"),
    ]
    if penalty:
        nodes.append(node_of(n("penalty"), "multiply", x + 4, y, "Late penalty"))
        wires += [
            (n("cap") + ".out", n("penalty") + ".factors"),
            (n("item") + ".factor", n("penalty") + ".factors"),
            (n("penalty") + ".out", n("round") + ".in"),
        ]
    else:
        wires.append((n("cap") + ".out", n("round") + ".in"))
    return {
        "id": prefix,
        "nodes": nodes,
        "wires": wires,
        "score": n("score"),
        "out": n("norm") + ".normalized",
    }


def part_node(part, x, y) -> dict:
    """The input node of a run stage, a Technical Challenge or the gameplay place."""
    return node_of(slug(part.key), "competition", x, y, part.label, part=part.key)


def _add_chains(graph, parts, row, questions) -> tuple[int, list[str]]:
    """The chains of ``parts`` one under the other from ``row``; returns the next row and each
    chain's normalized output."""
    outs = []
    for part in parts:
        chain = chain_for(part, questions.get(part.key), x=0, y=row)
        add_chain(graph, chain)
        outs.append(chain["out"])
        row += 2
    return row, outs


def _mean(graph, id, label, sources, x, y) -> str:
    graph["nodes"].append(node_of(id, "mean", x, y, label))
    for src in sources:
        connect(graph, src, f"{id}.terms")
    return f"{id}.out"


def _weighted(graph, id, label, mode, entries, x, y) -> None:
    """``entries``: ``(key, label, weight, source)``."""
    graph["nodes"].append(
        node_of(
            id,
            "weighted",
            x,
            y,
            label,
            mode=mode,
            entries=[{"key": k, "label": lab, "weight": str(w)} for k, lab, w, _src in entries],
        )
    )
    for key, _label, _weight, src in entries:
        connect(graph, src, f"{id}.in.{key}")


def build(sport: str, parts, *, name=None, questions=None) -> dict:
    """The bundled graph of ``sport`` (``rescue`` or ``soccer``) for ``parts``: ``Part`` roles for a
    library row, a league's concrete parts for an in-memory default. ``questions``:
    ``{part key: question rows}`` for the assessed nodes."""
    questions = questions or {}
    by = lambda kind: [p for p in parts if p.kind == kind]  # noqa: E731
    stages = [p for p in parts if p.kind in (RUN, CHALLENGE)]
    graph = new_graph(name or ("Rescue ranking" if sport == "rescue" else "Soccer ranking"))
    entries = []
    if sport == "rescue":
        for row, part in enumerate(stages):
            graph["nodes"].append(part_node(part, 0, row))
            main = part.kind == RUN and part is next(p for p in stages if p.kind == RUN)
            entries.append(
                (
                    slug(part.key),
                    part.label,
                    MAIN_WEIGHT if main else "0",
                    f"{slug(part.key)}.score",
                )
            )
        row = len(stages)
    else:
        gameplay = by(GAMEPLAY)
        row = 0
        if gameplay:
            graph["nodes"].append(part_node(gameplay[0], 0, 0))
            graph["nodes"].append(node_of("places", "places", 1, 0, "Gameplay points"))
            connect(graph, f"{slug(gameplay[0].key)}.score", "places.place")
            entries.append(("gameplay", "Gameplay", "1", "places.points"))
            row = 1
    docs = by(DOCUMENT)
    start = row
    row, doc_outs = _add_chains(graph, docs, row, questions)
    interviews = by(INTERVIEW)
    first_interview = row
    row, interview_outs = _add_chains(graph, interviews, row, questions)
    interview_source = ""
    if sport == "rescue":
        if docs:
            source = _mean(graph, "documents_mean", "Documents", doc_outs, 8, start)
            entries.append(("documents", "Documents", DOCUMENTS_WEIGHT, source))
        if interviews:
            mean = _mean(graph, "interviews_mean", "Interviews", interview_outs, 8, first_interview)
            graph["nodes"].append(
                node_of(
                    "interviews_round",
                    "round",
                    9,
                    first_interview,
                    "Round to 0.01",
                    decimals=2,
                    mode="even",
                )
            )
            connect(graph, mean, "interviews_round.in")
            entries.append(("interviews", "Interviews", "0", "interviews_round.out"))
        mode, x = "percent", 11
    else:
        if docs:
            source = _mean(graph, "documents_mean", "Documents", doc_outs, 8, start)
            graph["nodes"].append(
                node_of(
                    "documents_points",
                    "normalize",
                    9,
                    start,
                    "Documents in points",
                    mode="max",
                    maximum="100",
                    to=SOCCER_MAXIMA["documents"],
                )
            )
            connect(graph, source, "documents_points.value")
            entries.append(("documents", "Documents", "1", "documents_points.normalized"))
        if interviews:
            mean = _mean(graph, "interviews_mean", "Interviews", interview_outs, 8, first_interview)
            graph["nodes"] += [
                node_of(
                    "interviews_round",
                    "round",
                    9,
                    first_interview,
                    "Round to 0.01",
                    decimals=2,
                    mode="even",
                ),
                node_of(
                    "interviews_points",
                    "normalize",
                    10,
                    first_interview,
                    "Interview in points",
                    mode="max",
                    maximum="100",
                    to=SOCCER_MAXIMA["interview"],
                ),
                node_of(
                    "interviews_points_round",
                    "round",
                    11,
                    first_interview,
                    "Round to 0.01",
                    decimals=2,
                    mode="even",
                ),
            ]
            connect(graph, mean, "interviews_round.in")
            connect(graph, "interviews_round.out", "interviews_points.value")
            connect(graph, "interviews_points.normalized", "interviews_points_round.in")
            interview_source = "interviews_points_round.out"
        for i, key in enumerate(("interview", "sportsmanship", "community")):
            graph["nodes"].append(
                node_of(
                    f"hand_{key}",
                    "hand",
                    12,
                    start + i * 0.6,
                    key.capitalize(),
                    key=key,
                    max=SOCCER_MAXIMA[key],
                )
            )
            source = f"hand_{key}.value"
            if key == "interview" and interview_source:
                # A typed-in interview score wins; for a team with none, the computed points count.
                graph["nodes"].append(
                    node_of("hand_interview_pick", "if", 13, start, "Typed-in score, else computed")
                )
                connect(graph, "hand_interview.typed", "hand_interview_pick.condition")
                connect(graph, "hand_interview.value", "hand_interview_pick.then")
                connect(graph, interview_source, "hand_interview_pick.else")
                source = "hand_interview_pick.out"
            entries.append((key, key.capitalize(), "1", source))
        mode, x = "points", 14
    _weighted(graph, "weighted", "Weights", mode, entries, x, 0)
    graph["nodes"].append(node_of("result", "result", x + 1, 0))
    connect(graph, "weighted.total", "result.score")
    return graph


def roles(sport: str) -> list[Part]:
    """The parts of a typical league of ``sport``, as role keys: Rescue one run stage, one
    Technical Challenge, three documents, one interview; Soccer the gameplay, three documents and
    one interview."""
    parts = []
    if sport == "rescue":
        parts += [
            Part("run#1", "Run stage 1", RUN),
            Part("challenge#1", "Technical Challenge", CHALLENGE),
        ]
    else:
        parts.append(Part(GAMEPLAY_KEY, "Gameplay", GAMEPLAY))
    parts += [Part(f"document#{n}", f"Document {n}", DOCUMENT) for n in (1, 2, 3)]
    parts.append(Part("interview#1", "Interview", INTERVIEW))
    return parts


def rescue_graph(parts=None, **kwargs) -> dict:
    return build("rescue", parts or roles("rescue"), **kwargs)


def soccer_graph(parts=None, **kwargs) -> dict:
    return build("soccer", parts or roles("soccer"), **kwargs)


SPORT_BUILDERS = {"rescue": rescue_graph, "soccer": soccer_graph}


def _library() -> list[dict]:
    rows = []
    for entry in CATALOG:
        if not entry.selectable:
            continue
        name = f"{entry.name} · scoring graph"
        sport = entry.league_type
        rows.append(
            {
                "name": name,
                "league_kind": entry.key,
                "year": YEAR,
                "notes": (
                    "One run stage (the first counts 80%), the documents together 20%; the Technical "
                    "Challenge and the interview count 0 until given a weight."
                    if entry.key == "rescue_simulation"
                    else "One run stage (the first counts 80%, or 60% once a Technical Challenge "
                    "is added, which then counts 20%), the documents together 20%; the interview "
                    "counts 0 until given a weight."
                    if sport == "rescue"
                    else "Gameplay points (Table 1), the documents out of 13, the interview out of 5, "
                    "sportsmanship out of 3 and community out of 5."
                ),
                "definition": SPORT_BUILDERS[sport](name=name),
            }
        )
    return rows


LIBRARY = _library()

# A league gets its graph before its stages exist. Only a bundled graph whose weights are
# untouched may pick up the challenge weight later, when the challenge role binds.
_RESCUE_DEFAULTS = {
    row["name"]: row["definition"] for row in LIBRARY if row["league_kind"].startswith("rescue_")
}
_RESCUE_DEFAULTS["Rescue ranking"] = {
    **next(iter(_RESCUE_DEFAULTS.values())),
    "name": "Rescue ranking",
}


def _weights_of(graph):
    """The Weights node's settings and wiring, or None without one: what a host changes to make
    the bundled graph weigh its parts differently. Binding parts does not change it."""
    node = next((n for n in graph["nodes"] if n["type"] == "weighted"), None)
    if node is None:
        return None
    wires = sorted(
        (link["from"]["node"], link["from"]["port"], link["to"]["node"], link["to"]["port"])
        for link in graph["links"]
        if node["id"] in (link["from"]["node"], link["to"]["node"])
    )
    return node["settings"], wires


def bind_challenge_weights(graph, main_stage) -> None:
    """Give the first challenge its share of a stock Line or Maze graph whose weights and their
    wiring nobody changed. Its parts may be bound already: the graph was stored after they were
    made."""
    from rescue.ranking import MEAN_DEFAULT_STAGE_TYPES

    if main_stage.stage_type not in MEAN_DEFAULT_STAGE_TYPES:
        return
    stock = _RESCUE_DEFAULTS.get(str(graph.get("name")))
    weights = _weights_of(graph)
    if stock is None or weights is None or weights != _weights_of(stock):
        return
    for entry in weights[0]["entries"]:
        if entry["key"] == "run_1":
            entry["weight"] = "60"
        elif entry["key"] == "challenge_1":
            entry["weight"] = "20"


def empty_graph(name: str) -> dict:
    """A graph with only the Score node, nothing wired: what a league gets when the site library
    has no graph for its kind. It works out no score (``overall.Evaluated.defined``)."""
    graph = new_graph(name)
    graph["nodes"].append(node_of("result", "result", 0, 0))
    return graph


def default_definition(kind) -> dict:
    """A copy of the bundled graph for ``kind``: a league (its catalog league's library graph, else
    its sport's), a catalog league key (``rescue_line``) or a sport (``rescue``, ``soccer``). Role
    keys, not bound; ``adopt.bind`` binds them to a league's parts."""
    if not isinstance(kind, str):
        from core.league_catalog import catalog_entry_for

        entry = catalog_entry_for(kind)
        key = (
            entry.key
            if entry and entry.selectable
            else ("rescue" if kind.league_type == "rescue" else "soccer")
        )
    else:
        key = kind
    row = next((r for r in LIBRARY if r["league_kind"] == key), None)
    if row is not None:
        return copy.deepcopy(row["definition"])
    if key in SPORT_BUILDERS:
        return SPORT_BUILDERS[key]()
    entry = BY_KEY.get(key)
    return SPORT_BUILDERS["rescue" if entry and entry.league_type == "rescue" else "soccer"]()
