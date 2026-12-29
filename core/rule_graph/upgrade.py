"""Stored graphs from before a node changed: the typed-in score once had an input ("when none typed").

``typed_in_links`` turns each link into that input into an If node that takes the typed-in score when
there is one and the wired number otherwise, which is what the old input did. It is applied when a
stored scoring graph is read (never to a graph the editor posts: a link into the typed-in score is
refused on Save, ``check`` code ``typed-in-input``).
"""

import copy

from django.utils.translation import gettext as _

from core.rule_graph import model

COLUMN = 230


def _into_old_input(link, hand_ids) -> bool:
    to = link.get("to") if isinstance(link.get("to"), dict) else {}
    return to.get("node") in hand_ids and to.get("port") == "else"


def _hands(graph) -> dict:
    return {n["id"]: n for n in graph["nodes"] if n.get("type") == "hand" and "id" in n}


def typed_in_links(graph: dict) -> tuple[dict, list[str]]:
    """``(graph, sentences)``: ``graph`` itself when it has no link into a typed-in score, else an
    upgraded copy; one sentence per typed-in score that was changed."""
    hands = _hands(graph)
    old = [link for link in graph["links"] if _into_old_input(link, hands)]
    if not old:
        return graph, []
    graph = copy.deepcopy(graph)
    hands = _hands(graph)
    taken = {n.get("id") for n in graph["nodes"]}
    links = graph["links"]
    link_ids = {link.get("id") for link in links}
    notes = []

    def free(prefix, used):
        n, candidate = 1, prefix
        while candidate in used:
            n += 1
            candidate = f"{prefix}_{n}"
        used.add(candidate)
        return candidate

    for hand_id, hand in hands.items():
        feeding = [link for link in links if _into_old_input(link, {hand_id})]
        if not feeding:
            continue
        pick_id = free(f"{hand_id}_pick", taken)
        pos = hand.get("pos") if isinstance(hand.get("pos"), dict) else {}
        pick = {
            "id": pick_id,
            "type": "if",
            "label": "Typed-in score, else computed",  # not translated: stored
            "settings": {},
            "pos": {"x": pos.get("x", 40) + COLUMN, "y": pos.get("y", 40)},
        }
        for link in links:
            frm = link.get("from") if isinstance(link.get("from"), dict) else {}
            if frm.get("node") == hand_id and frm.get("port") == "value":
                link["from"] = {"node": pick_id, "port": "out"}
        feeding[0]["to"] = {"node": pick_id, "port": "else"}
        for extra in feeding[1:]:  # an If takes one number: the first wire stays, the rest go
            links.remove(extra)
        for src, dst, kind in (
            ({"node": hand_id, "port": "typed"}, "condition", "yesno"),
            ({"node": hand_id, "port": "value"}, "then", "number"),
        ):
            links.append(
                {
                    "id": free(f"{pick_id}_{dst}", link_ids),
                    "type": kind,
                    "from": src,
                    "to": {"node": pick_id, "port": dst},
                }
            )
        graph["nodes"].append(pick)
        notes.append(
            _(
                "“%(name)s” no longer takes a link: an If node now picks its typed-in score when one "
                "was typed, else the number that was wired in."
            )
            % {"name": hand.get("label") or hand_id}
        )
    return model.read(graph), notes
