"""The bundled scoring graphs: today's formulas as rule graphs.

Document and interview graphs are fixed and make the site library (``LIBRARY``); the first of each
kind is the default a document or interview uses until it gets its own copy. The Overall graphs
(Rescue, Soccer) are built from the league's parts (``overall_graph``) because the parts differ per
league.
"""

import copy
import re
from decimal import Decimal

from core.rule_graph import model
from core.rule_graph.catalogue import NODE_TYPES, port_of

YEAR = 2026
#: Today's Rescue Overall weights: the first run stage and the documents together.
DEFAULT_MAIN, DEFAULT_DOCUMENTS = Decimal(80), Decimal(20)
#: Table 1 of the published Soccer rubric and the maxima of the criteria (2026 RCJ rubric).
DEFAULT_SCORING = {"top_points": [Decimal(30), Decimal(27), Decimal(25)], "base": Decimal(28)}
DEFAULT_MAXIMA = {
    "documents": Decimal(13),
    "interviews": Decimal(5),
    "sportsmanship": Decimal(3),
    "community": Decimal(5),
}
COLUMN, ROW = 230, 130


def slug(text) -> str:
    """A readable node id fragment: ``stage:12`` -> ``stage_12``."""
    return re.sub(r"[^a-z0-9]+", "_", str(text).lower()).strip("_") or "x"


def number_text(value) -> str:
    """A setting number as text without exponent or trailing zeros (``Decimal(80)`` -> ``80``)."""
    return format(Decimal(str(value)).normalize(), "f")


class _Graph:
    """Nodes placed on a grid (column, row) and wired by ``"node.port"`` names."""

    def __init__(self, league: str, name: str):
        self.data = {
            "format": model.FORMAT,
            "version": model.VERSION,
            "name": name,
            "league": league,
            "nodes": [],
            "links": [],
        }

    def add(self, id, type, column, row, label="", **settings) -> str:
        spec = NODE_TYPES[type]
        node = {
            "id": id,
            "type": type,
            "label": label or spec.label,
            "settings": {**spec.defaults, **settings},
            "pos": {"x": 40 + column * COLUMN, "y": 40 + row * ROW},
        }
        if spec.kind == "input":
            node["binds"] = ""
        self.data["nodes"].append(node)
        return id

    def link(self, src: str, dst: str) -> None:
        a, port = src.split(".", 1)
        b, into = dst.split(".", 1)
        self.data["links"].append(
            {
                "id": f"l{len(self.data['links']) + 1}",
                "type": port_of(model.node(self.data, a), port).type,
                "from": {"node": a, "port": port},
                "to": {"node": b, "port": into},
            }
        )


def _rubric_graph(name, scope, combine, *, penalty: bool, **settings) -> dict:
    """``form.scores -> combine -> sum -> min(form.max) [-> penalty] -> result``."""
    g = _Graph(scope, name)
    g.add("form", "form", 0, 0, "Judges' scores")
    g.add("combine", combine, 1, 0, **settings)
    g.add("sum", "sum", 2, 0)
    g.add("cap", "min", 3, 0, "At most the rubric maximum")
    g.link("form.scores", "combine.scores")
    g.link("combine.value", "sum.in")
    g.link("sum.out", "cap.values")
    g.link("form.max", "cap.values")
    last = "cap.out"
    if penalty:
        g.add("percent", "penalty_percent", 3, 1)
        g.add("penalty", "penalty", 4, 0)
        g.link(last, "penalty.score")
        g.link("percent.percent", "penalty.percent")
        last = "penalty.result"
    g.add("result", "result", 5 if penalty else 4, 0)
    g.link(last, "result.score")
    return g.data


def document_graph(name="Document · trimmed average per question, late penalty", **trim) -> dict:
    return _rubric_graph(name, "document", "trim", penalty=True, **trim)


def interview_graph(name="Interview · trimmed average per question") -> dict:
    return _rubric_graph(name, "interview", "trim", penalty=False)


LIBRARY = [
    {
        "kind": "document",
        "name": "Document · trimmed average per question, late penalty",
        "year": YEAR,
        "notes": "Per question the reviewers' average without the highest and lowest score "
        "from five reviewers on; summed, at most the rubric maximum, less the late penalty.",
        "definition": document_graph(),
    },
    {
        "kind": "document",
        "name": "Document · plain average, late penalty",
        "year": YEAR,
        "notes": "Per question the plain average of the reviewers' scores; no trimming.",
        "definition": _rubric_graph(
            "Document · plain average, late penalty", "document", "avg", penalty=True
        ),
    },
    {
        "kind": "document",
        "name": "Document · drop highest and lowest, always",
        "year": YEAR,
        "notes": "Per question the average without the highest and lowest score, from three "
        "reviewers on.",
        "definition": document_graph(
            "Document · drop highest and lowest, always", **{"drop": 1, "from": 3}
        ),
    },
    {
        "kind": "interview",
        "name": "Interview · trimmed average per question",
        "year": YEAR,
        "notes": "Per question the interviewers' average without the highest and lowest score "
        "from five interviewers on; summed, at most the rubric maximum.",
        "definition": interview_graph(),
    },
]


def default_definition(kind: str) -> dict:
    """The bundled graph of ``kind`` (``document`` or ``interview``), a fresh copy."""
    entry = next(e for e in LIBRARY if e["kind"] == kind)
    return copy.deepcopy(entry["definition"])


def _documents(g, parts, column, row, *, to) -> str | None:
    """Each document normalized to its rubric maximum (``to``: 100 for a percent), averaged into
    one number. Returns its ``node.port``, or ``None`` without documents."""
    docs = [p for p in parts if p.kind == "document"]
    for i, part in enumerate(docs):
        key = slug(part.key)
        g.add(f"part_{key}", "part", column, row + i, part.label, part=part.key, unit="points")
        g.add(f"norm_{key}", "normalize", column + 1, row + i, mode="max", maximum="100", to=to)
        g.link(f"part_{key}.score", f"norm_{key}.value")
        g.link(f"part_{key}.max", f"norm_{key}.maximum")
    if not docs:
        return None
    if len(docs) == 1:
        return f"norm_{slug(docs[0].key)}.normalized"
    g.add("docs_sum", "add", column + 2, row, "Documents added")
    g.add("docs_count", "number", column + 2, row + 1, "Number of documents", value=str(len(docs)))
    g.add("documents", "divide", column + 3, row, "Documents average")
    for part in docs:
        g.link(f"norm_{slug(part.key)}.normalized", "docs_sum.terms")
    g.link("docs_sum.out", "documents.a")
    g.link("docs_count.value", "documents.b")
    return "documents.out"


def _entries(g, node, entries) -> None:
    """The ``weighted`` node ``node`` with ``entries`` = ``[(key, label, weight, source)]``."""
    model.node(g.data, node)["settings"]["entries"] = [
        {"key": key, "label": label, "weight": number_text(weight)}
        for key, label, weight, _src in entries
    ]
    for key, _label, _weight, src in entries:
        g.link(src, f"{node}.in.{key}")


def _rescue_overall(parts, weights, name) -> dict:
    g = _Graph("overall", name)
    runs = [p for p in parts if p.kind in ("run", "challenge")]
    first_run = next((p for p in runs if p.kind == "run"), None)
    entries, row = [], 0
    for part in runs:
        key = slug(part.key)
        g.add(f"part_{key}", "part", 0, row, part.label, part=part.key, unit="%")
        default = DEFAULT_MAIN if part is first_run else Decimal(0)
        entries.append((key, part.label, weights.get(part.key, default), f"part_{key}.score"))
        row += 1
    source = _documents(g, parts, 0, row, to="100")
    if source:
        default = DEFAULT_DOCUMENTS if first_run else Decimal(100)
        entries.append(("documents", "Documents", weights.get("documents", default), source))
        row += sum(1 for p in parts if p.kind == "document")
    interviews = next((p for p in parts if p.kind == "interviews"), None)
    if interviews:
        g.add("part_interviews", "part", 0, row, interviews.label, part=interviews.key, unit="%")
        g.add("norm_interviews", "normalize", 1, row, mode="max", maximum="100", to="100")
        g.link("part_interviews.score", "norm_interviews.value")
        entries.append(
            (
                "interviews",
                interviews.label,
                weights.get("interviews", Decimal(0)),
                "norm_interviews.normalized",
            )
        )
    g.add("weighted", "weighted", 5, 0, "Weights", mode="percent")
    g.add("result", "result", 6, 0)
    _entries(g, "weighted", entries)
    g.link("weighted.total", "result.score")
    return g.data


def _soccer_overall(parts, maxima, scoring, name) -> dict:
    maxima = {**DEFAULT_MAXIMA, **maxima}
    scoring = scoring or DEFAULT_SCORING
    g = _Graph("overall", name)
    entries = []
    gameplay = next((p for p in parts if p.kind == "gameplay"), None)
    if gameplay:
        g.add("part_gameplay", "part", 0, 0, gameplay.label, part=gameplay.key, unit="place")
        g.add(
            "places",
            "places",
            1,
            0,
            top=", ".join(number_text(p) for p in scoring["top_points"]),
            base=number_text(scoring["base"]),
        )
        g.link("part_gameplay.score", "places.place")
        entries.append(("gameplay", "Gameplay", Decimal(1), "places.points"))
    docs_rows = sum(1 for p in parts if p.kind == "document")
    source = _documents(g, parts, 0, 1, to="100")
    if source:
        g.add(
            "docs_scaled",
            "normalize",
            4,
            1,
            "Documents in points",
            mode="max",
            maximum="100",
            to=number_text(maxima["documents"]),
        )
        g.link(source, "docs_scaled.value")
        entries.append(("documents", "Documents", Decimal(1), "docs_scaled.normalized"))
    row = 1 + docs_rows
    interviews = next((p for p in parts if p.kind == "interviews"), None)
    if interviews:
        g.add("part_interviews", "part", 0, row, interviews.label, part=interviews.key, unit="%")
        g.add(
            "norm_interviews",
            "normalize",
            1,
            row,
            "Interviews in points",
            mode="max",
            maximum="100",
            to=number_text(maxima["interviews"]),
        )
        g.link("part_interviews.score", "norm_interviews.value")
        entries.append(("interviews", "Interviews", Decimal(1), "norm_interviews.normalized"))
    else:
        g.add(
            "hand_interview",
            "hand",
            0,
            row,
            "Interview",
            key="interview",
            max=number_text(maxima["interviews"]),
        )
        entries.append(("interviews", "Interviews", Decimal(1), "hand_interview.value"))
    for i, criterion in enumerate(("sportsmanship", "community")):
        g.add(
            f"hand_{criterion}",
            "hand",
            0,
            row + 1 + i,
            criterion.capitalize(),
            key=criterion,
            max=number_text(maxima[criterion]),
        )
        entries.append((criterion, criterion.capitalize(), Decimal(1), f"hand_{criterion}.value"))
    g.add("weighted", "weighted", 5, 0, "Award total", mode="points")
    g.add("result", "result", 6, 0)
    _entries(g, "weighted", entries)
    g.link("weighted.total", "result.score")
    return g.data


def overall_graph(sport, parts, weights=None, *, maxima=None, scoring=None, name=None) -> dict:
    """The bundled Overall graph of a league of ``sport`` ('rescue' | 'soccer') made from its
    ``parts`` (``overall.Part``).

    Rescue: ``weights`` = ``{part key: percent}``, plus ``documents`` (all documents together,
    averaged) and ``interviews``; default: the first run stage 80, the documents 20, the rest 0.
    Soccer: ``maxima`` = what the documents and interviews give at most, ``scoring`` = Table 1
    (``top_points``, ``base``), both as ``award_ranking`` has them.
    """
    if sport == "rescue":
        return _rescue_overall(parts, weights or {}, name or "Rescue Overall")
    return _soccer_overall(parts, maxima or {}, scoring, name or "Soccer Overall")
