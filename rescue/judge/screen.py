"""The judge screen of a Rescue run stage (spec Round 12, D106 to D112; version 4: blocks, groups, free
pixel arrangements and flows): what the judge's Start, Scoring and Review pages show, where, when, and what each block is
linked to.

The format (``rcj-judge-screen``, version 4) holds the presentation and what the screen does; what
changes a score (how an input is entered, the score rules) stays on the rule set (D108)::

    {"format": "rcj-judge-screen", "version": 4,
     "blocks": [{"id", "kind", "label", "enter", "link", "show_points"?, "start_hidden"?, "origin"?}],
     "groups": [{"id", "label", "members": [block id], "origin"?}],
     "clock": {"link": {"input": <Time input id>} | None},      # optional: absent is not linked
     "flows": {"run": FLOW, "<group id>": FLOW},                 # :mod:`rescue.judge.flows`
     "layouts": {"start" | "scoring" | "review": {"land" | "port" | "phone": [tile]}}}

* A **block** is something the organizer adds: ``checkbox``, ``counter``, ``yesno`` or ``text``
  (D111), ``list`` (the victims in the order rescued) or ``button`` (scores nothing: its tap is an
  event the flows react to). Its ``link`` is ``{"input", "field"?}``, ``{"control"}`` (a Yes/No
  that fills no input, D36), ``{"element_type"}`` (it fills the input that type names, D110) or
  ``None`` (*Not linked*: it shows to the judge and fills nothing). ``show_points`` asks a counter to
  say the points of the try (Lack of progress). ``start_hidden``: hidden until a flow shows it. A
  block is from the template unless it has ``"origin": "stage"``.
* A **group** is a block made of blocks; a block is in at most one group and a grouped block is drawn
  only through its group's tile. When and how often a group is drawn (once per stretch, once per tile,
  once; only on the stretch with the evacuation zone) is the **Run flow**'s to say
  (:func:`repeat_of`); what its blocks do is the group's own **flow**.
* The **map** is not configured here: a placed element is tapped through the rule input its element
  type links to, and a Line tile graphic (a gap, an intersection) through the input its design
  links to (:mod:`rescue.judge.bundle`). A ``chips`` list in a stored screen or template (the
  format before this) is ignored on read and left out when the screen is written.
* The **clock** (optional) names the rule set's Time input the run clock fills; not linked (or
  absent), it is the graph's first Time input with a limit (:func:`rescue.rules.service.clock_node`).
* A **tile** is ``{"ref", "x", "y", "w", "h"}`` in pixels of the device's reference screen
  (:mod:`rescue.judge.tiles`); each page has an arrangement per device, ``land`` required.

Versions 1 and 2 are read as version 3 (:mod:`rescue.judge.upgrade`; the rules of the rule set's
controls become group flows when :func:`read` is given them), and version 3, whose tiles lie on a grid of 12
columns and 56 px rows, as version 4 (:func:`rescue.judge.layouts.cells_to_px`: the same visual places). A template's links are empty; copied
into a stage, :func:`link` links every block whose **id** names an input (``in_exit``;
``in_stretches.lop`` for a field), a control or an element type of the stage, and leaves the rest
*Not linked*. A stage keeps its screen when its rule set changes: :func:`resolved` links it again
against the rules in force.
"""

from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass, field

from django.db import IntegrityError, models, transaction

from core.rule_graph.catalogue import list_fields
from rescue.judge import flows, layouts, tiles
from rescue.maps import model as map_model
from rescue.maps.taps import read_on_map
from rescue.rules import library
from rescue.rules.layout.starter import INPUT_TYPES

FORMAT = "rcj-judge-screen"
VERSION = 4
PAGES = tiles.PAGES
KINDS = ("checkbox", "counter", "yesno", "text", "list", "button")
#: The entry a judge uses, by kind (the first is the default).
ENTRIES = {
    "checkbox": ("checkbox",),
    "counter": ("stepper",),
    "yesno": ("buttons", "checkbox"),
    "text": ("text",),
    "list": ("list",),
    "button": ("button",),
}
LABEL_MAX = 200
MAX_ITEMS = 300  # blocks, groups (and a version 1 screen's elements) a screen may hold
#: How a rule input is entered that nobody taps: the clock, a derived count, the flow's own tick.
NOT_TAPPED = ("clock", "derived", "flow")
#: List sources whose rows are the stretches of a Line run (the judge's rounds).
ROUND_ROWS = ("stretches", "last_stretch")
#: Kinds that never link to anything: instruction text, and a button (an event, no input).
NO_LINK = ("text", "button")

#: What kind of link fits which block kind, by what the link points at. A ``type`` (an element type)
#: fits a checkbox or counter only when the input the type names fits it too (:func:`fits`).
FITS = {
    "checkbox": {"tick", "type"},
    "counter": {"number", "type"},
    "yesno": {"control", "tick"},
    "list": {"added"},
}


class ScreenFormatError(ValueError):
    """The stored judge screen is not one this code can read; the message is a plain sentence."""


def empty() -> dict:
    """A screen with the three pages (their fixed tiles) and nothing else on them."""
    return canonical({"layouts": layouts.default_layouts({})})


def is_screen(data) -> bool:
    return isinstance(data, dict) and data.get("format") == FORMAT


def canonical(layout: dict) -> dict:
    """A deep copy with every default filled and the tiles in a fixed order; hashed with
    ``json.dumps(sort_keys=True)``. Meant for a document :func:`read` accepts."""
    layout = copy.deepcopy(layout)
    arranged = layout.get("layouts") or {}
    clock = ((layout.get("clock") or {}).get("link")) or None
    return {
        "format": FORMAT,
        "version": VERSION,
        "blocks": [_block(b) for b in layout.get("blocks") or []],
        "groups": [_group(g) for g in layout.get("groups") or []],
        **({"clock": {"link": clock}} if clock else {}),
        "flows": flows.canonical(
            layout.get("flows"), [g["id"] for g in layout.get("groups") or []]
        ),
        "layouts": {
            page: {
                device: sorted(
                    (
                        {k: t[k] for k in ("ref", "x", "y", "w", "h")}
                        for t in arranged[page][device]
                    ),
                    key=lambda t: (t["y"], t["x"], t["ref"]),
                )
                for device in tiles.DEVICES
                if device in arranged[page]
            }
            for page in PAGES
            if page in arranged
        },
    }


def _block(b: dict) -> dict:
    out = {
        "id": b["id"],
        "kind": b["kind"],
        "label": b.get("label", ""),
        "enter": b.get("enter") or ENTRIES[b["kind"]][0],
        "link": b.get("link"),
    }
    if b.get("show_points"):
        out["show_points"] = True
    if b.get("start_hidden"):
        out["start_hidden"] = True
    if b.get("origin"):
        out["origin"] = b["origin"]
    return out


def _group(g: dict) -> dict:
    out = {
        "id": g["id"],
        "label": g.get("label", ""),
        "members": list(g.get("members") or []),
    }
    if g.get("origin"):
        out["origin"] = g["origin"]
    return out


def _check_blocks(blocks) -> set[str]:
    if not isinstance(blocks, list):
        raise ScreenFormatError("The blocks of the judge screen are malformed.")
    seen = set()
    for b in blocks:
        if not isinstance(b, dict) or not isinstance(b.get("id"), str) or not b["id"]:
            raise ScreenFormatError("A block of the judge screen has no id.")
        if b["id"] in seen:
            raise ScreenFormatError(f"Two blocks of the judge screen are called “{b['id']}”.")
        seen.add(b["id"])
        if b.get("kind") not in KINDS:
            raise ScreenFormatError(f"The block “{b['id']}” is of a kind we do not know.")
        if b.get("enter") and b["enter"] not in ENTRIES[b["kind"]]:
            raise ScreenFormatError(f"The block “{b['id']}” is entered in a way it cannot be.")
        if not isinstance(b.get("label", ""), str) or len(b.get("label", "")) > LABEL_MAX:
            raise ScreenFormatError(f"The label of “{b['id']}” is too long.")
        if b.get("origin") not in (None, "stage"):
            raise ScreenFormatError(f"The block “{b['id']}” comes from somewhere we do not know.")
        if not isinstance(b.get("start_hidden", False), bool):
            raise ScreenFormatError(
                f"The block “{b['id']}” is hidden at the start in a way we do not know."
            )
        _check_link(b.get("link"), f"The link of “{b['id']}”")
    return seen


def _check_groups(groups, block_ids: set[str]) -> None:
    if not isinstance(groups, list):
        raise ScreenFormatError("The groups of the judge screen are malformed.")
    seen, grouped = set(), set()
    for g in groups:
        if not isinstance(g, dict) or not isinstance(g.get("id"), str) or not g["id"]:
            raise ScreenFormatError("A group of the judge screen has no id.")
        if g["id"] in seen:
            raise ScreenFormatError(f"Two groups of the judge screen are called “{g['id']}”.")
        seen.add(g["id"])
        if not isinstance(g.get("label", ""), str) or len(g.get("label", "")) > LABEL_MAX:
            raise ScreenFormatError(f"The label of the group “{g['id']}” is too long.")
        if g.get("origin") not in (None, "stage"):
            raise ScreenFormatError(f"The group “{g['id']}” comes from somewhere we do not know.")
        members = g.get("members", [])
        if not isinstance(members, list):
            raise ScreenFormatError(f"The members of the group “{g['id']}” are malformed.")
        for m in members:
            if not isinstance(m, str) or m not in block_ids:
                raise ScreenFormatError(f"The group “{g['id']}” has a member that is not a block.")
            if m in grouped:
                raise ScreenFormatError(f"The block “{m}” is in two groups.")
            grouped.add(m)


def read(data, controls: dict | None = None, league: str | None = None) -> dict:
    """``data`` as a judge screen of the current version (an older one is upgraded; ``controls``, the
    rule set's, give a version 2 screen the flows its controls' rules become), or
    :class:`ScreenFormatError` (a higher version is refused, like the graph's and the layout's)."""
    if not is_screen(data):
        raise ScreenFormatError("The judge screen is not in the judge screen format.")
    version = data.get("version")
    if not isinstance(version, int) or isinstance(version, bool) or not 1 <= version <= VERSION:
        raise ScreenFormatError(
            f"The judge screen is version {version}; this site reads version {VERSION} and older."
        )
    for key in ("blocks", "groups", "elements"):
        if isinstance(data.get(key), list) and len(data[key]) > MAX_ITEMS:
            raise ScreenFormatError(f"The judge screen has too many {key} (at most {MAX_ITEMS}).")
    _check_arrangement_lengths(data.get("layouts"))  # before the repairs, which are not linear
    if version < 3:
        from rescue.judge import upgrade

        data = upgrade.v1_to_v2(data) if version == 1 else data
        data = upgrade.v2_to_v3(data, controls)
    _check_groups(data.get("groups", []), _check_blocks(data.get("blocks", [])))
    _check_clock(data.get("clock"))
    group_ids = [g["id"] for g in data.get("groups", [])]
    if found := flows.problem(data.get("flows"), group_ids):
        raise ScreenFormatError(found)
    blocks, groups = data.get("blocks", []), data.get("groups", [])
    if version < 4 and isinstance(
        data.get("layouts"), dict
    ):  # tiles on the old grid: cells become px
        data = {**data, "layouts": layouts.cells_to_px(data["layouts"], blocks, groups)}
    line = (
        None if league is None else league == "line"
    )  # None: the league is not known here, the tile stays as it is
    if isinstance(data.get("layouts"), dict):
        review = layouts.repair_review(layouts.split_checks(data["layouts"]))
        data = {
            **data,
            "layouts": review if line is None else layouts.repair_stretches(review, line),
        }
    if found := tiles.problem(data.get("layouts", {}), blocks, groups, sizes=False, stretches=line):
        raise ScreenFormatError(found)
    doc = canonical(data)
    if found := tiles.problem(
        doc["layouts"],
        doc["blocks"],
        doc["groups"],
        flows.repeats(doc),
        stretches=line,
    ):
        raise ScreenFormatError(found)
    return doc


def _check_arrangement_lengths(layouts) -> None:
    most = 2 * MAX_ITEMS  # every block and group once, and the fixed tiles
    for devices in layouts.values() if isinstance(layouts, dict) else ():
        for tiles_ in devices.values() if isinstance(devices, dict) else ():
            if isinstance(tiles_, list) and len(tiles_) > most:
                raise ScreenFormatError(
                    f"An arrangement of the judge screen has too many tiles (at most {most})."
                )


def _check_clock(clock) -> None:
    if clock is None:
        return
    if not isinstance(clock, dict) or not clock.keys() <= {"link"}:
        raise ScreenFormatError("The clock of the judge screen is malformed.")
    link = clock.get("link")
    if link is not None and not (
        isinstance(link, dict)
        and link.keys() == {"input"}
        and isinstance(link["input"], str)
        and link["input"]
    ):
        raise ScreenFormatError("The link of the clock is malformed.")


def _check_link(link, what: str) -> None:
    if link is None:
        return
    keys = {"input", "field", "control", "element_type"}
    if not isinstance(link, dict) or not link.keys() <= keys or not link:
        raise ScreenFormatError(f"{what} is malformed.")
    if not all(isinstance(v, str) and v for v in link.values()):
        raise ScreenFormatError(f"{what} is malformed.")


def layout_hash(layout: dict) -> str:
    text = json.dumps(read(layout), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()


# --- what a link can point at -------------------------------------------------------------------


@dataclass
class Targets:
    """What the stage's rules and map types offer a link: ``nodes`` (graph input nodes by id),
    ``inputs`` (the rule set layout's entry per input), ``controls`` (its controls) and ``types``
    (the stage's element types by id, as a map embeds them)."""

    nodes: dict = field(default_factory=dict)
    inputs: dict = field(default_factory=dict)
    controls: dict = field(default_factory=dict)
    types: dict = field(default_factory=dict)
    #: The league type (``line`` or ``maze``) of the stage or template: what a screen's tiles depend on.
    league: str | None = None

    @classmethod
    def of(
        cls, graph: dict, rule_layout: dict, types: dict | None = None, league: str | None = None
    ) -> Targets:
        nodes = {n["id"]: n for n in graph["nodes"] if n.get("type") in INPUT_TYPES}
        inputs = {i: e for i, e in (rule_layout.get("inputs") or {}).items() if i in nodes and e}
        return cls(
            nodes, inputs, dict(rule_layout.get("controls") or {}), dict(types or {}), league
        )

    def rounds(self) -> list[str]:
        """The list inputs whose rows are the stretches of a Line run, in graph order."""
        return [i for i in self.nodes if self.inputs.get(i, {}).get("rows") in ROUND_ROWS]

    def per_stretch(self, blocks: list[dict]) -> set[str]:
        """The ids of the (linked) blocks that keep an entry per stretch: they make their group
        follow the stretch on show (:func:`flows.repeat_of`; the page's ``Model.perRound``)."""
        rounds = set(self.rounds())
        out = set()
        for b in blocks:
            link = b["link"] or {}
            control = self.controls.get(link.get("control")) or {}
            if ("field" in link and link.get("input") in rounds) or control.get("per") == "round":
                out.add(b["id"])
        return out

    def on_map(self, ident: str) -> bool:
        """Whether the judge enters input ``ident`` by tapping the map (what the placed elements and
        tile graphics of a map feed it)."""
        node, entry = self.nodes.get(ident), self.inputs.get(ident)
        return bool(entry) and node["type"] in ("ticks", "list") and read_on_map(entry, node)

    def fed(self, link: dict) -> str | None:
        """The rule input a block's link fills: its own, or the one its element type names."""
        if "element_type" in link:
            return ((self.types.get(link["element_type"]) or {}).get("link") or {}).get("input")
        return link.get("input")

    def what(self, link) -> str | None:
        """What ``link`` points at: ``tick``, ``number``, ``added`` (a list the judge adds to),
        ``control``, ``ticks`` (a map-entered input), ``type`` (an element type) or None when it
        points at nothing this stage has."""
        if not link:
            return None
        if "element_type" in link:
            return "type" if link["element_type"] in self.types else None
        if "control" in link:
            return "control" if link["control"] in self.controls else None
        node = self.nodes.get(link.get("input"))
        entry = self.inputs.get(link.get("input"))
        if node is None or entry is None or entry.get("enter") in NOT_TAPPED:
            return None
        kind = node["type"]
        if (field_key := link.get("field")) is not None:
            if kind != "list":
                return None
            fields = {f["key"]: f for f in list_fields(node)}
            if field_key not in fields or (entry.get("fields") or {}).get(field_key) in (
                "map",
                "map-computed",
            ):
                return None
            return "tick" if fields[field_key]["kind"] == "tick" else "number"
        if kind == "tick":
            return "ticks" if entry.get("enter") == "map" else "tick"
        if kind == "ticks":
            return "ticks"
        if kind in ("count", "capped"):
            return "number"
        return "added" if entry.get("rows") == "added" else None


def fits(kind: str, link: dict, targets: Targets) -> bool:
    """Whether ``link`` suits a block of ``kind``. An element type suits a checkbox
    or counter only when the input it names does."""
    what = targets.what(link)
    if what == "type":
        return (
            "type" in FITS.get(kind, ())
            and targets.what({"input": targets.fed(link)}) in FITS[kind]
        )
    return what in FITS.get(kind, ())


def link_by_id(ident: str, kind: str, targets: Targets) -> dict | None:
    """The link a block called ``ident`` gets when copied into a stage: an input (or an
    ``input.field``), a control or an element type of that name that fits ``kind``."""
    candidates = []
    base, _, key = ident.partition(".")
    if key:
        candidates.append({"input": base, "field": key})
        if base == "list1":  # Line 2026 rules made before 2026-12-09 call that list in_last
            candidates.append({"input": "in_last", "field": key})
    candidates += [{"input": ident}, {"control": ident}, {"element_type": ident}]
    return next((c for c in candidates if fits(kind, c, targets)), None)


def link(layout: dict, targets: Targets) -> dict:
    """``layout`` (read first) with every link checked against ``targets``: one that points at
    nothing the stage has (or at the wrong kind of thing) is dropped, and a block with no
    link takes the one its id names. The rest stays *Not linked*. A link to an element type is
    stored as that type alone; :func:`with_inputs` adds the input it fills for the judge."""
    out = read(layout, targets.controls, targets.league)
    for b in out["blocks"]:
        if b["kind"] in NO_LINK:
            b["link"] = None
            continue
        if b["link"] and "element_type" in b["link"]:
            b["link"] = {"element_type": b["link"]["element_type"]}
        if b["link"] and not fits(b["kind"], b["link"], targets):
            b["link"] = None
        if b["link"] is None:
            b["link"] = link_by_id(b["id"], b["kind"], targets)
    if (clock := out.get("clock")) and targets.nodes.get(clock["link"]["input"], {}).get(
        "type"
    ) != "time":
        del out["clock"]  # it points at nothing that is a Time input here
    return out


def with_inputs(layout: dict, targets: Targets) -> dict:
    """A linked ``layout`` as the judge's page reads it: a block linked to an element type also
    names the input that type fills (``{"element_type", "input"}``), so the page needs no types."""
    out = {**layout, "blocks": []}
    for b in layout["blocks"]:
        if b["link"] and "element_type" in b["link"] and (fed := targets.fed(b["link"])):
            b = {**b, "link": {**b["link"], "input": fed}}
        out["blocks"].append(b)
    return out


# --- the stage's screen -------------------------------------------------------------------------


def targets_for(stage) -> Targets:
    """:class:`Targets` of ``stage``: its rule set's inputs and controls and the stage's element
    types. Raises :class:`rescue.rules.service.NoRuleSet` for a stage without usable rules."""
    from rescue.elements import copies
    from rescue.rules.service import rule_set_for

    rule_set = rule_set_for(stage)
    types = {row.document["id"]: row.document for row in copies.rows(stage)}
    return Targets.of(rule_set.definition, rule_set.effective_layout(), types, stage.stage_type)


def new_for(stage):
    """The screen ``stage`` gets on first use, not stored: its library template, linked against its
    rules (or an empty one when none fits). Raises ``NoRuleSet`` for a stage without rules."""
    from rescue.judge.models import RescueJudgeScreen
    from rescue.rules.service import rule_set_for

    # An archived tournament is read-only, even to a GET: it loads no bundled template either.
    template = library.template_for(
        rule_set_for(stage), load=not stage.league.tournament.is_archived
    )
    row = RescueJudgeScreen(stage=stage)
    targets = targets_for(stage)
    _apply(row, template, targets)
    from rescue.judge import flow_share

    flow_share.adopt_shared(
        stage, row, targets
    )  # the score actions the stages that share its rules agreed on
    return row


@transaction.atomic
def for_stage(stage):
    """The stage's :class:`~rescue.judge.models.RescueJudgeScreen`, made from the library template
    that matches its rule set (league type, year, variant) on first use, or empty when none does.
    Raises ``NoRuleSet`` for a stage without rules."""
    from rescue.judge.models import RescueJudgeScreen

    existing = RescueJudgeScreen.objects.filter(stage=stage).select_related("template").first()
    if existing is not None:
        return existing
    row = new_for(stage)
    if (
        not stage.league.tournament.is_archived
    ):  # an archived tournament is read-only, even to a GET
        try:
            with transaction.atomic():
                row.save()
        except IntegrityError:  # another judge opened the stage's first screen at the same moment
            return RescueJudgeScreen.objects.select_related("template").get(stage=stage)
    return row


def copy_stage(source_stage, stage):
    """Give ``stage`` (the twin of ``source_stage`` in a copied tournament) a copy of the source's
    screen, edits included, linked by id against the twin's own rules and element types. Nothing
    when the source never opened its screen; the twin then starts from the library as any stage."""
    from rescue.judge.models import RescueJudgeScreen

    source = RescueJudgeScreen.objects.filter(stage=source_stage).first()
    if source is None:
        return None
    template = source.template
    if (
        template is not None and template.tournament_id
    ):  # the twin's own copy of a tournament's template
        template = stage.league.tournament.rescue_judge_screen_templates.filter(
            name=template.name
        ).first()
    return RescueJudgeScreen.objects.update_or_create(
        stage=stage,
        defaults={
            "layout": link(source.layout, targets_for(stage)),
            "template": template,
            "template_hash": source.template_hash if template else "",
        },
    )[0]


def copy_tournament_templates(source, target) -> None:
    """Give ``target`` (a copy of the tournament ``source``) a copy of each of the templates
    ``source`` saved: same names, league types and layouts. :func:`copy_stage` then points a copied
    stage's screen at the copy."""
    from rescue.judge.models import RescueJudgeScreenTemplate

    for row in source.rescue_judge_screen_templates.all():
        RescueJudgeScreenTemplate.objects.get_or_create(
            tournament=target,
            name=row.name,
            defaults={
                "league_type": row.league_type,
                "year": row.year,
                "variant": row.variant,
                "notes": row.notes,
                "layout": row.layout,
                "source_hash": row.source_hash,
            },
        )


def without_links(layout: dict) -> tuple[dict, int]:
    """``layout`` with every block's link emptied (a template links nothing: a stage
    makes the links when it copies the template) and nothing marked as added in a stage, and how
    many links were there (the clock's included)."""
    out = {
        **layout,
        "blocks": [dict(b) for b in layout["blocks"]],
        "groups": [dict(g) for g in layout["groups"]],
    }
    cleared = 0
    for item in out["blocks"]:
        cleared += item["link"] is not None
        item["link"] = None
    for item in (*out["blocks"], *out["groups"]):
        item.pop("origin", None)
    if out.get("clock"):
        cleared += 1
        del out["clock"]
    return out, cleared


def templates_for(stage):
    """The templates ``stage``'s screen can start from: the site library's and its tournament's own,
    for the stage's league type."""
    from rescue.judge.models import RescueJudgeScreenTemplate

    return RescueJudgeScreenTemplate.objects.filter(
        models.Q(tournament__isnull=True) | models.Q(tournament=stage.league.tournament),
        league_type=stage.stage_type,
    ).order_by("tournament_id", "-year", "name")


def layout_from(template, current: dict | None, targets: Targets) -> dict:
    """``template``'s presentation (the empty screen when None) linked against ``targets``, as a
    stage's screen holds it; ``current`` is the screen it replaces (it keeps its clock link)."""
    layout = link(template.layout if template else empty(), targets)
    # a template links no clock, so the stage keeps its own while it still names a Time input
    kept = ((current or {}).get("clock") or {}) if isinstance(current, dict) else {}
    if (kept.get("link") or {}).get("input") in targets.nodes and (
        targets.nodes[kept["link"]["input"]]["type"] == "time"
    ):
        layout["clock"] = {"link": {"input": kept["link"]["input"]}}
    for item in (
        *layout["blocks"],
        *layout["groups"],
    ):  # what the template has is from the template
        item.pop("origin", None)
    return layout


def _apply(row, template, targets: Targets) -> None:
    row.template = template
    row.template_hash = template.source_hash if template else ""
    row.layout = layout_from(template, row.layout, targets)


def apply_template(row, template) -> None:
    """Replace ``row``'s presentation with ``template``'s (linked against the stage's rules); the
    caller saves. "Start again from a library template" and "Update available" both end here."""
    _apply(row, template, targets_for(row.stage))


def update_available(row) -> bool:
    """Whether the library template this screen came from has changed since."""
    return row.template is not None and row.template.source_hash != row.template_hash


def resolved(row, targets: Targets) -> dict:
    """The row's layout linked against the rules in force now, as the judge's page reads it
    (:func:`with_inputs`); nothing is written."""
    return with_inputs(link(row.layout, targets), targets)


# --- To dos (D112) ------------------------------------------------------------------------------


@dataclass
class Todos:
    """What a judge screen still needs: rule inputs on no page and not tapped on the map, blocks
    that are *Not linked* and element types placed on a map that feed no rule input. One list for
    the designer's Checks, the tile's count and the warning on the stage's rule graph."""

    inputs: list[dict] = field(default_factory=list)
    blocks: list[dict] = field(default_factory=list)
    types: list[dict] = field(default_factory=list)

    @property
    def count(self) -> int:
        return len(self.inputs) + len(self.blocks) + len(self.types)

    def sentence(self) -> str:
        """``2 inputs not used, 1 block not linked``; empty when there is nothing to do."""
        parts = []
        for items, noun, what in (
            (self.inputs, "input", "not used"),
            (self.blocks, "block", "not linked"),
            (self.types, "element type", "feeds no input"),
        ):
            if items:
                parts.append(f"{len(items)} {noun}{'s' if len(items) != 1 else ''} {what}")
        return ", ".join(parts)


def placed_refs(layout: dict) -> set[str]:
    """Every tile ref on some page and device of ``layout``."""
    return {
        t["ref"] for devices in layout["layouts"].values() for ts in devices.values() for t in ts
    }


def placed_blocks(layout: dict) -> set[str]:
    """The ids of the blocks the judge can see somewhere: in a tile of their own, in a placed group, or in
    a group a switch draws in a placed group's tile."""
    refs, placed = placed_refs(layout), flows.placed_groups(layout)
    shown = {r[2:] for r in refs if r.startswith("b:")}
    for g in layout["groups"]:
        if f"g:{flows.root_slot(layout, g['id'], placed)}" in refs:
            shown.update(g["members"])
    return shown


def partly_placed(layout: dict) -> list[dict]:
    """The blocks outside a group and the groups that sit on a page for some devices and not for all
    three: ``{"kind": "blk" | "grp", "id", "label", "page", "missing": [device names], "devices":
    [device keys]}``. A device with no arrangement of its own shows the landscape one."""
    grouped = {m for g in layout["groups"] for m in g["members"]}
    items = {f"b:{b['id']}": ("blk", b) for b in layout["blocks"] if b["id"] not in grouped}
    items |= {f"g:{g['id']}": ("grp", g) for g in layout["groups"]}
    out = []
    for page in PAGES:
        devices = layout["layouts"][page]
        on = {d: {t["ref"] for t in devices.get(d, devices["land"])} for d in tiles.DEVICES}
        for ref, (kind, item) in items.items():
            missing = [d for d in tiles.DEVICES if ref not in on[d]]
            if missing and len(missing) < len(tiles.DEVICES):
                out.append(
                    {
                        "kind": kind,
                        "id": item["id"],
                        "label": item["label"],
                        "page": page,
                        "missing": [tiles.DEVICE_NAMES[d] for d in missing],
                        "devices": missing,
                    }
                )
    return out


def used_inputs(layout: dict, targets: Targets) -> set[str]:
    """The rule inputs some placed block of the (linked) ``layout`` reaches, and the ones the judge
    taps on the map. A round field (Line's Lack of progress) is every round list's: the judge sees
    it on every stretch."""
    used: set[str] = set()
    rounds = targets.rounds()
    shown = placed_blocks(layout)
    for b in layout["blocks"]:
        if b["id"] in shown and b["link"] and (fed := targets.fed(b["link"])):
            used.add(fed)
            if fed in rounds:
                used.update(rounds)
    used.update(i for i in targets.inputs if targets.on_map(i))
    return used


def unlinked_types(docs: list[dict]) -> list[dict]:
    """The element types some map of ``docs`` (map documents) has placed that do nothing for the
    rules: no ``link``, no role, no effect and not built in. ``{"id", "name", "maps": [map names]}``
    in the order the types are first met."""
    found: dict[str, dict] = {}
    for doc in docs:
        placed = {e["type"] for e in doc["elements"]}
        for tid, t in map_model.types(doc).items():
            if tid in placed and not (
                t["link"] or t["role"] or t["source"] == "builtin" or any(t["effects"].values())
            ):
                found.setdefault(tid, {"id": tid, "name": t["name"] or tid, "maps": []})[
                    "maps"
                ].append(doc.get("name") or "")
    return list(found.values())


def todos(layout: dict, targets: Targets, docs: Sequence[dict] = ()) -> Todos:
    """The To dos of an already linked ``layout`` (:func:`link`) under ``targets``; ``docs``: the
    documents of the stage's maps (the element types placed on them)."""
    out = Todos()
    used = used_inputs(layout, targets)
    for ident, node in targets.nodes.items():
        if targets.inputs.get(ident, {}).get("enter") in NOT_TAPPED or ident not in targets.inputs:
            continue
        if ident not in used:
            label = node.get("label") or ident
            # a block that reaches the input but sits on no page: the organizer places it, not adds another
            held = next(
                (b for b in layout["blocks"] if b["link"] and targets.fed(b["link"]) == ident), None
            )
            if held:
                text = (
                    f"{label} ({ident}) is linked to “{held['label'] or held['id']}”, "
                    "which is on no page → place it on the Screen tab."
                )
            else:
                text = f"{label} ({ident}) is not on the judge screen → add a block linked to it."
            out.inputs.append(
                {
                    "id": ident,
                    "label": label,
                    "text": text,
                    **({"block": held["id"]} if held else {}),
                }
            )
    for b in layout["blocks"]:
        if b["kind"] not in NO_LINK and not b["link"]:
            label = b["label"] or "A block"
            out.blocks.append(
                {
                    "id": b["id"],
                    "label": label,
                    "text": f"{label} is not linked, so it fills nothing.",
                }
            )
    for t in unlinked_types(docs):
        where = "this map" if len(docs) == 1 else ", ".join(f"“{m}”" for m in t["maps"] if m)
        out.types.append(
            {**t, "text": f"Element type {t['name']} on {where or 'a map'} feeds no rule input."}
        )
    return out


def todos_for(stage) -> Todos | None:
    """The To dos of the stage's judge screen; None when the stage has no usable rules."""
    from rescue.rules.service import NoRuleSet

    try:
        row = for_stage(stage)
        targets = targets_for(stage)
    except NoRuleSet:
        return None
    docs = [map_model.load(m) for m in stage.rescue_maps.order_by("pk")]
    return todos(resolved(row, targets), targets, docs)
