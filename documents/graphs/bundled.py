"""The bundled scoring graphs, one rule graph per sport (``rcj-scoring-graphs.json``), and the
pieces a graph is built from.

A league's graph holds a chain per document and per interview (its judges' form, trimmed average,
penalty and rounding), a node per run stage, Technical Challenge and gameplay place, and the nodes
that weigh them into the ranking score. The library rows (``LIBRARY``) are written for a typical
league of each catalog kind with *role keys* (``run#1``, ``document#2``, ``interview#1``,
``gameplay``); ``documents.graphs.adopt`` rebinds them to a league's real parts.
"""

import copy
import json
import re
from pathlib import Path

from core.league_catalog import BY_KEY, CATALOG, catalog_entry_for
from core.rule_graph import model
from core.rule_graph.catalogue import NODE_TYPES, port_of
from documents.graphs.parts import DOCUMENT

YEAR = 2026
COLUMN, ROW = 230, 120

ROLE = re.compile(r"^(run|challenge|document|interview)#(\d+)$")
#: A document or interview named by its template's ``uid`` (``documents.graphs.templates``): the
#: part is whichever of the league's documents was made from that template.
UID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
TEMPLATE_ROLE = re.compile(rf"^(document|interview)#({UID})$")


def names_role(part: str) -> bool:
    """Whether a node's ``part`` names a position or a template, not a league's own part."""
    return bool(ROLE.match(part) or TEMPLATE_ROLE.match(part))


def slug(text) -> str:
    """A readable node id fragment: ``stage:12`` -> ``stage_12``, ``run#1`` -> ``run_1``."""
    return re.sub(r"[^a-z0-9]+", "_", str(text).lower()).strip("_") or "x"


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


#: ``{sport: its graph}``, with a typical league's parts as role keys: Rescue one run stage, one
#: Technical Challenge, three documents and one interview; Soccer the gameplay, three documents
#: and one interview.
GRAPHS = json.loads(Path(__file__).with_name("rcj-scoring-graphs.json").read_text("utf-8"))


def _notes(entry) -> str:
    if entry.league_type != "rescue":
        return (
            "Gameplay points (Table 1), the documents out of 13, the interview out of 5, "
            "sportsmanship out of 3 and community out of 5."
        )
    if entry.key == "rescue_simulation":
        return (
            "One run stage (the first counts 80%), the documents together 20%; the Technical "
            "Challenge and the interview count 0 until given a weight."
        )
    return (
        "One run stage (the first counts 80%, or 60% once a Technical Challenge is added, which "
        "then counts 20%), the documents together 20%; the interview counts 0 until given a "
        "weight."
    )


#: The site library's rows: the sport's graph for each league of the catalog.
LIBRARY = [
    {
        "name": (name := f"{entry.name} · scoring graph"),
        "league_kind": entry.key,
        "year": YEAR,
        "notes": _notes(entry),
        "definition": {**GRAPHS[entry.league_type], "name": name},
    }
    for entry in CATALOG
    if entry.selectable
]

# A league gets its graph before its stages exist. Only a bundled graph whose weights are
# untouched may pick up the challenge weight later, when the challenge role binds.
_RESCUE_NAMES = {
    GRAPHS["rescue"]["name"],
    *(row["name"] for row in LIBRARY if row["league_kind"].startswith("rescue_")),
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
    weights = _weights_of(graph)
    if str(graph.get("name")) not in _RESCUE_NAMES or weights != _weights_of(GRAPHS["rescue"]):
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
    if isinstance(kind, str):
        entry, sport = BY_KEY.get(kind), kind
    else:
        entry, sport = catalog_entry_for(kind), kind.league_type
    row = next((r for r in LIBRARY if entry and r["league_kind"] == entry.key), None)
    if row is not None:
        return copy.deepcopy(row["definition"])
    if entry is not None:
        sport = entry.league_type
    return copy.deepcopy(GRAPHS["rescue" if sport == "rescue" else "soccer"])
