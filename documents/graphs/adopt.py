"""Starting a league from a library graph: bind the graph's role keys to the league's real parts.

A library graph is written for a typical league (``run#1``, ``document#1``..``#3``, ``interview#1``,
``gameplay``); a document or interview may instead be named by its template (``document#<uid>``).
``adopt`` gives each role the league's part of that kind in order (a template role: the one part
made from that template, none when there are none or several), renames the nodes
to the part names, takes out the chains of roles the league has no part for (and what only they
fed), adds unwired chains for league parts the graph lacks and reads the rubric questions into the
assessed nodes.
"""

import copy
import re
from collections import Counter

from core.rule_graph import model
from core.rule_graph.catalogue import form_questions, ports_of, weighted_entries
from documents.graphs import bundled
from documents.graphs.bundled import ROLE, ROW, TEMPLATE_ROLE, slug
from documents.graphs.parts import (
    CHALLENGE,
    DOCUMENT,
    GAMEPLAY,
    GAMEPLAY_KEY,
    INTERVIEW,
    ITEMS,
    RUN,
    parts_of,
    question_rows,
)
from documents.graphs.templates import made_from

PLACEHOLDER_IN = re.compile(r"^(Document|Interview)( \d+)? in %$")


class Index:
    """The nodes of a graph by id and the wires leaving each node, built once for the readers that
    walk the graph many times: ``out[node id]`` is ``[(target node id, target port)]``."""

    def __init__(self, graph):
        self.by_id = {n["id"]: n for n in graph["nodes"]}
        self.out: dict = {}
        for link in graph["links"]:
            self.out.setdefault(link["from"]["node"], []).append(
                (link["to"]["node"], link["to"]["port"])
            )


def item_nodes(graph, key) -> list[dict]:
    """The ``assessed`` and ``competition`` nodes picked for the part ``key``."""
    return [
        n
        for n in graph["nodes"]
        if n["type"] in ITEMS
        and isinstance(n["settings"], dict)
        and n["settings"].get("part") == key
    ]


def carriers_of(graph, key, index=None) -> list[dict]:
    """The nodes that stand for the part ``key``: its ``assessed`` or ``competition`` nodes and the
    Score on its pages nodes reached downstream from its ``assessed`` nodes. ``index``: an
    ``Index`` of ``graph`` when the caller walks it for many parts."""
    items = item_nodes(graph, key)
    stack = [n["id"] for n in items if n["type"] == "assessed"]
    if not stack:
        return items
    index = index or Index(graph)
    seen, scores = set(stack), []
    while stack:
        for target, _port in index.out.get(stack.pop(), []):
            if target not in seen:
                seen.add(target)
                stack.append(target)
                if index.by_id.get(target, {}).get("type") == "part_score":
                    scores.append(index.by_id[target])
    return items + scores


def _roles(graph) -> set[str]:
    return {
        n["settings"]["part"]
        for n in graph["nodes"]
        if n["type"] in ITEMS
        and isinstance(n["settings"].get("part"), str)
        and (
            ROLE.match(n["settings"]["part"])
            or TEMPLATE_ROLE.match(n["settings"]["part"])
            or n["settings"]["part"] == GAMEPLAY_KEY
        )
    }


def _bindings(graph, parts, made) -> dict:
    """``{role: Part | None}``: a template role is the part of the one document or interview made
    from that template (``made``: ``templates.made_from``) when it counts, else ``None`` (the node
    stays, unlinked); a template named by two nodes is unlinked too. The n-th ``kind#n`` role is
    the league's n-th part of that kind that no template role took."""
    roles = _roles(graph)
    named = Counter(n["settings"].get("part") for n in graph["nodes"] if n["type"] in ITEMS)
    part_of = {(p.kind, p.item.pk): p for p in parts if p.judged}
    out = {}
    for role in roles:
        if match := TEMPLATE_ROLE.match(role):
            items = made.get((match[1], match[2]), [])
            one = len(items) == 1 and named[role] == 1
            out[role] = part_of.get((match[1], items[0].pk)) if one else None
    taken = {p.key for p in out.values() if p is not None}
    by_kind = {
        kind: [p for p in parts if p.kind == kind and p.key not in taken]
        for kind in (RUN, CHALLENGE, DOCUMENT, INTERVIEW)
    }
    gameplay = next((p for p in parts if p.kind == GAMEPLAY), None)
    for role in roles:
        if role in out:
            continue
        match = ROLE.match(role)
        if match:
            ofkind = by_kind[match[1]]
            number = int(match[2])
            out[role] = ofkind[number - 1] if number <= len(ofkind) else None
        else:
            out[role] = gameplay
    return out


def _prefix(graph, role) -> str:
    """The id prefix of a role's chain: its slug, or for a template role (the editor picks the
    template on a node of any id) the id of its ``assessed`` node without ``_item``."""
    if TEMPLATE_ROLE.match(role):
        return item_nodes(graph, role)[0]["id"].removesuffix("_item")
    return slug(role)


def _ids_of(graph, prefix) -> list[str]:
    return [
        n["id"] for n in graph["nodes"] if n["id"] == prefix or n["id"].startswith(prefix + "_")
    ]


def _rebind(graph, bindings) -> None:
    """Make the nodes of each bound role the nodes of its part (all at once, so roles may swap
    numbers): the ``part`` setting, the labels, the ids and the weights entries."""
    moves = {role: part for role, part in bindings.items() if part is not None and part.key != role}
    ids, entries = {}, {}
    for role, part in moves.items():
        old, new = _prefix(graph, role), slug(part.key)
        entries[old] = (new, part.label)
        role_label = next((n["label"] for n in item_nodes(graph, role)), "")
        for node in graph["nodes"]:
            carrier = node["type"] in ITEMS and node["settings"].get("part") == role
            owned = node["id"] == old or node["id"].startswith(old + "_")
            if owned:
                ids[node["id"]] = new + node["id"][len(old) :]
            if (carrier or owned) and role_label:
                node["label"] = node["label"].replace(role_label, part.label)
            if owned and TEMPLATE_ROLE.match(role) and PLACEHOLDER_IN.match(node["label"]):
                node["label"] = f"{part.label} in %"  # the chain's "Document 1 in %" placeholder
    for node in graph["nodes"]:
        for role, part in moves.items():
            if node["type"] in ITEMS and node["settings"].get("part") == role:
                node["settings"]["part"] = part.key
        if node["type"] == "weighted":
            for entry in weighted_entries(node):
                if entry["key"] in entries:
                    entry["key"], entry["label"] = entries[entry["key"]]
    for node in graph["nodes"]:
        node["id"] = ids.get(node["id"], node["id"])
    for link in graph["links"]:
        for end in (link["from"], link["to"]):
            end["node"] = ids.get(end["node"], end["node"])
            if end["port"].startswith("in.") and end["port"][3:] in entries:
                end["port"] = "in." + entries[end["port"][3:]][0]


def _cascade(graph, doomed: set[str]) -> set[str]:
    """``doomed`` and every node then left with fewer links on an input than the port needs."""
    doomed = set(doomed)
    while True:
        fed: dict = {}
        for link in graph["links"]:
            if link["from"]["node"] not in doomed and link["to"]["node"] not in doomed:
                key = (link["to"]["node"], link["to"]["port"])
                fed[key] = fed.get(key, 0) + 1
        more = {
            n["id"]
            for n in graph["nodes"]
            if n["id"] not in doomed
            and n["type"] != "result"
            and any(p.dir == "in" and p.min > fed.get((n["id"], p.id), 0) for p in ports_of(n))
        }
        if not more:
            return doomed
        doomed |= more


def _remove(graph, doomed: set[str]) -> None:
    """Delete ``doomed`` and the weights entries that only they fed."""
    lost = {
        (link["to"]["node"], link["to"]["port"])
        for link in graph["links"]
        if link["from"]["node"] in doomed and link["to"]["node"] not in doomed
    }
    graph["nodes"] = [n for n in graph["nodes"] if n["id"] not in doomed]
    graph["links"] = [
        link
        for link in graph["links"]
        if link["from"]["node"] not in doomed and link["to"]["node"] not in doomed
    ]
    still = {(link["to"]["node"], link["to"]["port"]) for link in graph["links"]}
    for node in graph["nodes"]:
        if node["type"] == "weighted":
            node["settings"]["entries"] = [
                e
                for e in weighted_entries(node)
                if (node["id"], f"in.{e['key']}") not in lost - still
            ]


def _next_row(graph) -> int:
    """The first free grid row under every node."""
    lowest = max((n.get("pos", {}).get("y", 40) for n in graph["nodes"]), default=-ROW)
    return int((lowest - 40) // ROW) + 1


def _free_prefix(graph, key) -> str:
    base, number = slug(key), 1
    prefix = base
    while _ids_of(graph, prefix):
        number += 1
        prefix = f"{base}_{number}"
    return prefix


def _targets(graph, node_id, port, type) -> list[str]:
    """The ids of the nodes of ``type`` that ``node_id.port`` feeds."""
    by_id = {n["id"]: n for n in graph["nodes"]}
    return [
        link["to"]["node"]
        for link in graph["links"]
        if link["from"] == {"node": node_id, "port": port}
        and by_id.get(link["to"]["node"], {}).get("type") == type
    ]


def _kind_mean(graph, kind) -> str | None:
    """The Mean that the normalized values of the graph's chains of ``kind`` (document, interview)
    feed, if there is one: a new chain of the kind joins it, so every counting document or
    interview counts in the average. Found from each chain's Score on its pages, through the
    Normalize it feeds."""
    for node in graph["nodes"]:
        if node["type"] == "assessed" and str(node["settings"].get("part")).startswith(f"{kind}:"):
            for score in carriers_of(graph, node["settings"]["part"]):
                if score["type"] != "part_score":
                    continue
                for norm in _targets(graph, score["id"], "score", "normalize"):
                    for mean in _targets(graph, norm, "normalized", "mean"):
                        return mean
    return None


def stage_carriers_of(graph, part, index=None) -> list[dict]:
    """``carriers_of`` the part, plus the "All run stages" nodes of the graph for a run stage (not
    for a Technical Challenge): they stand for every run stage of the league."""
    nodes = carriers_of(graph, part.key, index)
    if part.kind == RUN:
        nodes = [*nodes, *(n for n in graph["nodes"] if n["type"] == "allstages")]
    return nodes


def add_missing(graph, parts) -> None:
    """Add a chain (document, interview) or a node for each of ``parts`` the graph has no node for.
    A chain joins the Mean its kind already feeds; without one, and for a stage or the gameplay, the
    new nodes stay unwired (``part_problems`` flags them)."""
    for part in parts:
        if stage_carriers_of(graph, part):
            continue
        row = _next_row(graph)
        if part.judged:
            mean = _kind_mean(graph, part.kind)
            chain = bundled.chain_for(
                part, question_rows(part.item), prefix=_free_prefix(graph, part.key), x=0, y=row
            )
            bundled.add_chain(graph, chain)
            if mean:
                bundled.connect(graph, chain["out"], f"{mean}.terms")
        else:
            node = bundled.part_node(part, 0, row)
            node["id"] = _free_prefix(graph, part.key)
            graph["nodes"].append(node)


def merge_questions(graph, parts) -> None:
    """Bring each assessed node's ``questions`` in step with its rubric: a question the node lacks is added
    (its port unwired), the label and top of a known one are updated, and a question the rubric
    no longer has stays (its links stay valid)."""
    items = {p.key: p.item for p in parts if p.judged}
    for node in graph["nodes"]:
        item = items.get(node["settings"].get("part")) if node["type"] == "assessed" else None
        if item is None:
            continue
        rows = {row["key"]: row for row in question_rows(item)}
        kept = [
            {**q, **{k: rows[q["key"]][k] for k in ("label", "top")}} if q["key"] in rows else q
            for q in form_questions(node)
        ]
        known = {q["key"] for q in kept}
        node["settings"]["questions"] = kept + [r for k, r in rows.items() if k not in known]


def has_template_nodes(graph) -> bool:
    return any(TEMPLATE_ROLE.match(role) for role in _roles(graph))


def link_templates(definition, league, parts=None) -> dict:
    """``definition`` with each node that names a template (``document#<uid>``) bound to the
    league's document made from it, when there now is exactly one that counts. Nodes the league
    has no such document for stay as they are (``templates.template_problems`` says why). The
    league's graph goes through this whenever it is read, so a document made later is found
    without any step."""
    if not has_template_nodes(definition):
        return definition
    graph = copy.deepcopy(definition)
    parts = parts_of(league) if parts is None else parts
    bindings = {
        role: part
        for role, part in _bindings(graph, parts, made_from(league)).items()
        if part is not None and TEMPLATE_ROLE.match(role)
    }
    if not bindings:
        return definition
    _rebind(graph, bindings)
    merge_questions(graph, parts)
    return model.read(graph)


def adopt(definition, league, parts=None) -> dict:
    """A copy of the library graph ``definition`` for ``league``'s parts (``parts_of(league)``).
    A node that names a template stays when the league has no single counting document made from
    it: unlinked, it scores 0 (its inputs are empty) until a document is made or it is deleted."""
    graph = copy.deepcopy(definition)
    parts = parts_of(league) if parts is None else parts
    bindings = _bindings(graph, parts, made_from(league))
    doomed = set()
    for role, part in bindings.items():
        if part is None and not TEMPLATE_ROLE.match(role):
            doomed |= {n["id"] for n in carriers_of(graph, role)}
    _remove(graph, _cascade(graph, doomed))
    _rebind(graph, bindings)
    add_missing(graph, parts)
    merge_questions(graph, parts)
    return model.read(graph)
