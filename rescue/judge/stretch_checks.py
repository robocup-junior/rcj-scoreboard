"""Must fix: a stretch of a Line run whose tiles can never count, because the judge cannot say on
this screen that the robot reached its end (:func:`rescue.judge.values` counts a stretch ending in
a checkpoint only on *Checkpoint reached* Yes, the last one on the exit tick, or on *Reached the
end* on a map without an evacuation zone).

The flows are walked for every stretch of the stage's maps with three values: true, false, or None
where the run decides (an answer, the clock). A question counts as unanswerable only when that is
certain. Try it and the judge's page are not affected.
"""

from __future__ import annotations

from dataclasses import dataclass

from rescue.elements.schema import effect
from rescue.judge import bundle, flows, screen, tiles
from rescue.judge.flows import RUN
from rescue.judge.rows import line_stretches
from rescue.judge.values import exit_ticks
from rescue.maps import model as map_model
from rescue.rules.layout.model import CHECKPOINT, FINISHED

_CMP = {
    "<": lambda v, n: v < n,
    "≤": lambda v, n: v <= n,
    "=": lambda v, n: v == n,
    "≥": lambda v, n: v >= n,
    ">": lambda v, n: v > n,
}


@dataclass(frozen=True)
class Stretch:
    """What is known of one stretch before a run; None: it depends on the map or the run."""

    number: int | None = None
    last: bool = False
    zone: bool | None = None
    has_zone: bool | None = None
    victims: int | None = None
    map_name: str = ""


def _yn(value: bool | None) -> str | None:
    return None if value is None else "yes" if value else "no"


def _any(values) -> bool | None:
    values = list(values)
    return True if True in values else None if None in values else False


def _all(values) -> bool | None:
    values = list(values)
    if False in values or not values:
        return False
    return None if None in values else True


class _Screen:
    """The flows and arrangements of a linked screen, read at one :class:`Stretch`."""

    def __init__(self, layout: dict):
        self.layout = layout
        self.flows = layout["flows"]
        self.ins = {key: flows.in_index(flow) for key, flow in self.flows.items()}
        self.blocks = {b["id"]: b for b in layout["blocks"]}
        self.group_of = {m: g["id"] for g in layout["groups"] for m in g["members"]}
        self.placed = flows.placed_groups(layout)
        self.run_host = flows.run_host(layout, self.placed)

    def value(self, key: str, node: dict, at: Stretch, depth: int = 0):
        if depth > 12:  # a circle: its own Must fix
            return None
        kind = node["type"]
        if kind == "loop":
            return True
        if kind == "src":
            return {
                "r_last": _yn(at.last),
                "r_round": at.number,
                "m_zone": _yn(at.zone),
                "m_has_zone": _yn(at.has_zone),
                "m_victims": at.victims,
            }.get(node["key"])
        inputs = [
            self.value(key, n, at, depth + 1)
            for n in flows.ins(self.flows[key], node["id"], self.ins[key])
        ]
        if kind == "and":
            return _all(inputs)
        if kind == "or":
            return _any(inputs)
        if not inputs:
            return False
        first = inputs[0]
        if first is None:
            return None
        if kind == "cond":
            return str(first) == str(node["val"])
        if kind == "cmp":
            return (
                isinstance(first, int)
                and node["n"] is not None
                and _CMP[node["op"]](first, node["n"])
            )
        return not first  # "not"

    def active(self, key: str, act: dict, at: Stretch):
        return _any(
            self.value(key, n, at) for n in flows.ins(self.flows[key], act["id"], self.ins[key])
        )

    def switches(self, key: str, at: Stretch, *, state_only: bool = False):
        """``(target group, active, act id)`` of the flow's switches; ``state_only``: the ones that
        read no answer, which are state and not a tap's effect."""
        flow = self.flows.get(key) or flows.empty_flow()
        for act in flows.acts(flow, "switch"):
            target = (act["tgt"] or "")[2:]
            if (act["tgt"] or "")[:2] != "g:":
                continue
            if state_only and flows.upstream_answers(flow, act["id"], self.ins[key]):
                continue
            yield target, self.active(key, act, at), act["id"]

    def drawn(self, slot: str, at: Stretch) -> tuple[set[str], tuple[str, str] | None]:
        """The groups the judge can get to see in ``slot``'s tile at ``at``, and the switch
        ``(flow, node)`` that certainly draws another group there (None: none does)."""
        shows = [self.active(RUN, a, at) for a in flows.run_shows(self.layout, slot, self.ins[RUN])]
        from_run = list(self.switches(RUN, at, state_only=True)) if slot == self.run_host else []
        hidden = any(
            act["do"] == "hide" and act["tgt"] == f"g:{slot}" and self.active(key, act, at) is True
            for key, flow in self.flows.items()
            for act in flows.acts(flow)
        )
        if hidden or _any(shows + [on for _, on, _ in from_run]) is False:
            return set(), None
        queue, replaced = [slot], None
        if sure := next(((to, node) for to, on, node in from_run if on is True), None):
            queue, replaced = [sure[0]], (RUN, sure[1])
        else:
            queue += [to for to, on, _ in from_run if on is None]
        found, seen = set(), set()
        while queue:
            group = queue.pop()
            if group in seen:
                continue
            seen.add(group)
            state = self.switches(group, at, state_only=True)
            if sure := next(((to, node) for to, on, node in state if on is True), None):
                queue.append(sure[0])
                replaced = replaced or (group, sure[1])
                continue
            found.add(group)
            queue += [to for to, on, _ in self.switches(group, at) if on is not False]
        return found, replaced

    def usable(self, block_id: str, at: Stretch) -> bool:
        """Not certainly hidden or disabled at ``at``."""
        hidden, off = bool(self.blocks[block_id].get("start_hidden")), False
        shown = False
        for key, flow in self.flows.items():
            for act in flows.acts(flow):
                if act["tgt"] != f"b:{block_id}":
                    continue
                on = self.active(key, act, at)
                if act["do"] == "show" and on is not False:
                    shown = True
                elif act["do"] in ("hide", "disable") and on is True:
                    off = True
        return not off and (shown or not hidden)

    def missing(self, blocks: list[str], at: Stretch) -> tuple[str, str | None] | None:
        """None when one of ``blocks`` can be tapped at ``at`` on every device, else ``(why,
        where)``: the reason and the designer region that shows it."""
        if not blocks:
            return "no block on the screen asks it", _add_here(self.layout)
        pages = self.layout["layouts"]
        on_page = screen.placed_blocks(self.layout)
        block_id = blocks[0]
        group = self.group_of.get(block_id)
        ref = f"g:{flows.root_slot(self.layout, group, self.placed)}" if group else f"b:{block_id}"
        if not on_page & set(blocks):
            return "it is on no page", f"pal:{ref}"
        usable = [b for b in blocks if self.usable(b, at)]
        if not usable:
            return "it is hidden there and nothing shows it", f"blk:{block_id}#hidden"
        for device in tiles.DEVICES:
            refs = {t["ref"] for page in pages.values() for t in page.get(device, page["land"])}
            groups, switched = set(), None
            for slot in [r[2:] for r in sorted(refs) if r.startswith("g:")]:
                found, replaced = self.drawn(slot, at)
                groups |= found
                switched = switched or replaced
            if any(
                self.group_of[b] in groups if b in self.group_of else f"b:{b}" in refs
                for b in usable
            ):
                continue
            if ref not in refs:
                name = tiles.DEVICE_NAMES[device]
                return f"it is not on the {name} arrangement", f"pal:{ref}@{device}/scoring"
            if switched:
                return "a switch draws another group there", f"node:{switched[0]}:{switched[1]}"
            return "the Run flow does not show its group there", "flow:run"
        return None


def _map_stretches(doc: dict, entry: bool) -> list[tuple[Stretch, int]]:
    """``(stretch, tiles)`` of every stretch of a Line map, in route order."""
    zone = bundle.zone_round(doc, bundle.round_tiles(doc, entry))
    rows = line_stretches(doc, entry=entry)
    return [
        (
            Stretch(
                number=i + 1,
                last=row["id"] == "last",
                zone=row["id"] == zone,
                has_zone=map_model.has_zone(doc),
                victims=sum(map_model.victim_counts(doc).values()),
                map_name=doc.get("name") or "",
            ),
            row["tiles"],
        )
        for i, row in enumerate(rows)
    ]


def checks(
    layout: dict,
    targets: screen.Targets,
    docs=(),
    *,
    entry: bool = False,
    type_urls: dict[str, str] | None = None,
) -> list[dict]:
    """``{level: "must", text, sel}`` for each kind of stretch of ``docs`` (the stage's map
    documents; none: any map) that can never count on the linked screen ``layout``."""
    counted = {
        targets.inputs[i]["rows"]
        for i in targets.rounds()
        if "tiles" in (targets.inputs[i].get("fields") or {})
    }
    if not counted:
        return []
    view = _Screen(layout)
    exits = exit_ticks(targets.nodes, targets.types)
    linked = [(b["id"], b["link"]) for b in layout["blocks"] if b["link"]]
    asks = [
        i
        for i, link in linked
        if link.get("control") == CHECKPOINT
        or (link.get("field") == "reached" and link.get("input") in targets.rounds())
    ]
    ends = [i for i, link in linked if link.get("control") == FINISHED]
    exit_blocks = [i for i, link in linked if targets.fed(link) in exits]
    tapped_on_map = any(targets.inputs.get(i, {}).get("enter") == "map" for i in exits)
    label = {b["id"]: b["label"] for b in layout["blocks"]}

    def question(blocks: list[str], control: str, default: str) -> str:
        if blocks and label[blocks[0]]:
            return label[blocks[0]]
        return (targets.controls.get(control) or {}).get("label") or default

    maps = [_map_stretches(doc, entry) for doc in docs] or [
        [(Stretch(), 1), (Stretch(last=True), 1)]
    ]
    found: dict[str, dict] = {}

    def must(kind: str, asked: str, why: str, sel: str | None, at: Stretch, **more):
        on = f" (map “{at.map_name}”)" if at.map_name else ""
        text = f"{kind} never counts{on}: the judge cannot answer “{asked}” there, because {why}."
        found.setdefault(kind, {"level": "must", "text": text, "sel": sel, **more})

    for stretches in maps:
        for at, length in stretches:
            if not length:
                continue
            if not at.last:
                if "stretches" in counted and (lack := view.missing(asks, at)):
                    kind = (
                        "The evacuation zone stretch, ending in a checkpoint,"
                        if at.zone
                        else "A stretch ending in a checkpoint"
                    )
                    must(kind, question(asks, CHECKPOINT, "Checkpoint reached"), *lack, at)
                continue
            if "last_stretch" not in counted:
                continue
            # the exit tick is the run's: shown on any stretch of the map, it counts the last one
            if tapped_on_map or any(
                view.missing(exit_blocks, other) is None for other, _ in stretches
            ):
                continue
            # only a map without an evacuation zone asks Reached the end
            no_end = view.missing(ends, at) if at.has_zone is not True else None
            if at.has_zone is not True and no_end is None:
                continue
            exit_asked = question(exit_blocks, "", "Exit bonus reached")
            if at.has_zone is False:
                must(
                    "The last stretch of a map without an evacuation zone",
                    question(ends, FINISHED, "Reached the end"),
                    *no_end,
                    at,
                )
            elif not exits:
                exit_type = next(
                    (t for t, d in targets.types.items() if effect(d, "zone_exit")), None
                )
                must(
                    "The last stretch",
                    exit_asked,
                    "no rule input is the exit tick: bind one as the exit, or link the "
                    "evacuation zone exit element type to it",
                    None,
                    at,
                    href=(type_urls or {}).get(exit_type),
                )
            else:
                asked = exit_asked
                if at.has_zone is None:
                    asked += f"” or “{question(ends, FINISHED, 'Reached the end')}"
                must("The last stretch", asked, *view.missing(exit_blocks, at), at)
    return list(found.values())


def _add_here(layout: dict) -> str:
    """Where a missing question gets added: the members of the first group the Run flow shows for
    each stretch, else the Run flow."""
    group = next(
        (g for g in layout["groups"] if flows.repeat_of(layout, g["id"]) == "stretch"), None
    )
    return f"grp:{group['id']}#members" if group else f"flow:{RUN}"
