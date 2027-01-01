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

_STATES = ("show", "hide", "enable", "disable")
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

    def __init__(self, layout: dict, per_stretch: set = frozenset()):
        self.layout, self.per_stretch = layout, per_stretch
        self.values: dict[tuple[str, str, Stretch], object] = {}
        self.flows = layout["flows"]
        self.ins = {key: flows.in_index(flow) for key, flow in self.flows.items()}
        self.blocks = {b["id"]: b for b in layout["blocks"]}
        self.group_of = {m: g["id"] for g in layout["groups"] for m in g["members"]}
        self.placed = flows.placed_groups(layout)
        self.run_host = flows.run_host(layout, self.placed)

    def value(self, key: str, node: dict, at: Stretch):
        """What the node says at ``at`` (None: the run decides), worked out once; a node that is
        still being worked out (a circle: its own Must fix) reads as None."""
        memo = (key, node["id"], at)
        if memo not in self.values:
            self.values[memo] = None
            self.values[memo] = self._value(key, node, at)
        return self.values[memo]

    def _value(self, key: str, node: dict, at: Stretch):
        kind = node["type"]
        if kind == "loop":
            return True
        if kind == "src":
            return {
                "r_last": _yn(at.last),
                "m_zone": _yn(at.zone),
                "m_has_zone": _yn(at.has_zone),
                "m_victims": at.victims,
            }.get(node["key"])
        inputs = [
            self.value(key, n, at) for n in flows.ins(self.flows[key], node["id"], self.ins[key])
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

    def state(self, key: str, at: Stretch) -> tuple[list[str], tuple[str, str] | None]:
        """What the state switches of ``key`` may draw: the targets of those the run decides, up
        to the first certain one ``(target, act id)`` (the judge's page takes the first that
        holds; None: none certainly does)."""
        maybe = []
        for to, on, node in self.switches(key, at, state_only=True):
            if on is True:
                return maybe, (to, node)
            if on is None:
                maybe.append(to)
        return maybe, None

    def drawn(self, slot: str, at: Stretch) -> tuple[set[str], tuple[str, str] | None]:
        """The groups the judge can get to see in ``slot``'s tile at ``at``, and the switch
        ``(flow, node)`` that certainly draws another group there (None: none does)."""
        shows = [self.active(RUN, a, at) for a in flows.run_shows(self.layout, slot, self.ins[RUN])]
        run_maybe, run_sure = self.state(RUN, at) if slot == self.run_host else ([], None)
        hidden = any(
            act["do"] == "hide" and act["tgt"] == f"g:{slot}" and self.active(key, act, at) is True
            for key, flow in self.flows.items()
            for act in flows.acts(flow)
        )
        switched_in = True if run_sure else None if run_maybe else False
        if hidden or _any([*shows, switched_in]) is False:
            return set(), None
        queue, replaced = [run_sure[0] if run_sure else slot, *run_maybe], None
        if run_sure:
            replaced = (RUN, run_sure[1])
        found, seen = set(), set()
        while queue:
            group = queue.pop()
            if group in seen:
                continue
            seen.add(group)
            maybe, sure = self.state(group, at)
            queue += maybe
            if sure:
                queue.append(sure[0])
                replaced = replaced or (group, sure[1])
                continue
            found.add(group)
            # a certain Run-flow switch takes the tile back from whatever a tap put there
            if not run_sure:
                queue += [to for to, on, _ in self.switches(group, at) if on is not False]
        return found, replaced

    def blocked(self, block_id: str, at: Stretch) -> tuple[str, str] | None:
        """``(why, where)`` when the block is certainly hidden or disabled at ``at``: the actions
        apply in flow order, a later one that holds wins, one the run decides leaves it unknown."""
        hidden, off = bool(self.blocks[block_id].get("start_hidden")), False
        off_by = None
        for key, flow in self.flows.items():
            for act in flows.acts(flow):
                do = act["do"]
                if act["tgt"] != f"b:{block_id}" or do not in _STATES:
                    continue
                on = self.active(key, act, at)
                if on is False:
                    continue
                new = do in ("hide", "disable")
                if do in ("show", "hide"):
                    hidden = new if on or hidden is new else None
                else:
                    off = new if on or off is new else None
                    off_by = f"node:{key}:{act['id']}" if off else off_by
        if hidden:
            return "it is hidden there and nothing shows it", f"blk:{block_id}#hidden"
        if off:
            return "it is disabled there and nothing enables it", off_by
        return None

    def missing(
        self, blocks: list[str], at: Stretch, *, stretch_question: bool = True
    ) -> tuple[str, str | None] | None:
        """None when one of ``blocks`` can be tapped at ``at`` on every device, else ``(why,
        where)``: the reason and the designer region that shows it. A ``stretch_question`` is
        answered on the Scoring page, outside the groups that repeat per tile (not the run's exit
        tick: any page, a tile's pop-up too)."""
        if not blocks:
            return "no block on the screen asks it", _add_here(self.layout, self.per_stretch)
        pages = self.layout["layouts"]
        on_page = screen.placed_blocks(self.layout)
        block_id = blocks[0]
        group = self.group_of.get(block_id)
        ref = f"g:{flows.root_slot(self.layout, group, self.placed)}" if group else f"b:{block_id}"
        if not on_page & set(blocks):
            return "it is on no page", f"pal:{ref}"
        if stretch_question:
            pages = {"scoring": pages["scoring"]}
            blocks = [
                b
                for b in blocks
                if b not in self.group_of
                or flows.repeat_of(self.layout, self.group_of[b]) != "tile"
            ]
            if not blocks:
                return "its group repeats for each tile, not for each stretch", f"flow:{RUN}"
        usable = [b for b in blocks if not self.blocked(b, at)]
        if not usable:
            return self.blocked(blocks[0], at)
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
                where = "the Scoring page of " if stretch_question else ""
                return f"it is not on {where}the {name} arrangement", f"pal:{ref}@{device}/scoring"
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
                last=row["id"] == "last",
                zone=row["id"] == zone,
                has_zone=map_model.has_zone(doc),
                victims=sum(map_model.victim_counts(doc).values()),
                map_name=doc.get("name") or "",
            ),
            row["tiles"],
        )
        for row in rows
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
    view = _Screen(layout, targets.per_stretch(layout["blocks"]))
    stage_exits = exit_ticks(targets.nodes, targets.types)
    linked = [(b["id"], b["link"]) for b in layout["blocks"] if b["link"]]
    asks = [
        i
        for i, link in linked
        if link.get("control") == CHECKPOINT
        or (link.get("field") == "reached" and link.get("input") in targets.rounds())
    ]
    ends = [i for i, link in linked if link.get("control") == FINISHED]
    label = {b["id"]: b["label"] for b in layout["blocks"]}

    def question(blocks: list[str], control: str, default: str) -> str:
        if blocks and label[blocks[0]]:
            return label[blocks[0]]
        return (targets.controls.get(control) or {}).get("label") or default

    # scoring reads the types each map embeds, which may be older than the stage's
    maps = [
        (_map_stretches(doc, entry), exit_ticks(targets.nodes, map_model.types(doc)))
        for doc in docs
    ] or [([(Stretch(), 1), (Stretch(last=True), 1)], stage_exits)]
    found: dict[str, dict] = {}

    def must(kind: str, asked: str, why: str, sel: str | None, at: Stretch, **more):
        on = f" (map “{at.map_name}”)" if at.map_name else ""
        text = f"{kind} never counts{on}: the judge cannot answer “{asked}” there, because {why}."
        found.setdefault(kind, {"level": "must", "text": text, "sel": sel, **more})

    for stretches, exits in maps:
        exit_blocks = [i for i, link in linked if targets.fed(link) in exits]
        tapped_on_map = any(targets.inputs.get(i, {}).get("enter") == "map" for i in exits)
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
                view.missing(exit_blocks, other, stretch_question=False) is None
                for other, _ in stretches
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
            elif not exits and stage_exits:
                must(
                    "The last stretch",
                    exit_asked,
                    "the map's element types do not link the exit tick yet: update the map's "
                    "element types to the stage's",
                    None,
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
                lack = view.missing(exit_blocks, at, stretch_question=False)
                must("The last stretch", asked, *lack, at)
    return list(found.values())


def _add_here(layout: dict, per_stretch: set) -> str:
    """Where a missing question gets added: the members of the first group the Run flow shows for
    each stretch, else the Run flow."""
    group = next(
        (
            g
            for g in layout["groups"]
            if flows.repeat_of(layout, g["id"], per_stretch=per_stretch) == "stretch"
        ),
        None,
    )
    return f"grp:{group['id']}#members" if group else f"flow:{RUN}"
