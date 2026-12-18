"""The judge screen of a Rescue run stage (spec Round 12, D106 to D112): what the judge's Start,
Scoring and Review pages show, where, and what each element is linked to.

The format (``rcj-judge-screen``, version 1) holds the presentation only; what changes a score
(how an input is entered, a control's rules) stays on the rule set (D108)::

    {"format": "rcj-judge-screen", "version": 1,
     "pages": {"start" | "scoring" | "review": {"sections": [{"id", "name", "show"}]}},
     "chips": [{"id", "label", "link": {"element_type": id} | {"input": id} | None}],
     "elements": [{"id", "page", "section", "kind", "label", "enter", "link", ...}]}

* A **section** is a region of a page the organizer can put elements in; ``show`` is ``always`` or
  ``last_round`` (Line: only on the stretch after the last checkpoint, the evacuation zone, D19).
* A **chip** is one kind of tap on the Scoring page's map (what the map holds is fixed by the map and
  its element types): linked to an **element type** (the type names its input, D110) or, for what
  comes from the Line tile graphics (a gap, an intersection), to a map-entered **input**.
* An **element** is something the organizer adds: ``checkbox``, ``counter``, ``yesno`` or ``text``
  (D111), plus ``list`` (the victims in the order rescued). Its ``link`` is ``{"input", "field"?}``,
  ``{"control"}`` (a Yes/No that fills no input: it has rules on the rule set, D36) or ``None`` (*Not
  linked*: it shows to the judge and fills nothing). ``show_points`` asks a counter to say the points
  of the try (Lack of progress).

A template's links are empty; copied into a stage, :func:`link` links every element and chip whose
**id** names an input (``in_exit``; ``in_stretches.lop`` for a field), a control or an element
type of the stage, and leaves the rest *Not linked*. A stage keeps its screen when its rule set
changes: :func:`resolved` links it again against the rules in force.
"""

from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import dataclass, field

from django.db import IntegrityError, transaction

from core.rule_graph.catalogue import list_fields
from rescue.rules import library
from rescue.rules.layout.starter import INPUT_TYPES

FORMAT = "rcj-judge-screen"
VERSION = 1
PAGES = ("start", "scoring", "review")
KINDS = ("checkbox", "counter", "yesno", "text", "list")
#: The entry a judge uses, by kind (the first is the default).
ENTRIES = {
    "checkbox": ("checkbox",),
    "counter": ("stepper",),
    "yesno": ("buttons", "checkbox"),
    "text": ("text",),
    "list": ("list",),
}
SHOWS = ("always", "last_round")
LABEL_MAX = 200
#: How a rule input is entered that nobody taps: the clock, a derived count, the flow's own tick.
NOT_TAPPED = ("clock", "derived", "flow")
#: List sources whose rows are the stretches of a Line run (the judge's rounds).
ROUND_ROWS = ("stretches", "last_stretch")

#: What kind of link fits which element kind, by what the link points at.
FITS = {
    "checkbox": {"tick"},
    "counter": {"number"},
    "yesno": {"control", "tick"},
    "list": {"added"},
}


class ScreenFormatError(ValueError):
    """The stored judge screen is not one this code can read; the message is a plain sentence."""


def empty() -> dict:
    """A screen with the three pages and nothing on them."""
    return canonical({})


def is_screen(data) -> bool:
    return isinstance(data, dict) and data.get("format") == FORMAT


def canonical(layout: dict) -> dict:
    """A deep copy with every section present and every default filled; hashed with
    ``json.dumps(sort_keys=True)``."""
    out = copy.deepcopy(layout)
    out["format"], out["version"] = FORMAT, VERSION
    pages = out.get("pages") if isinstance(out.get("pages"), dict) else {}
    out["pages"] = {}
    for page in PAGES:
        sections = (pages.get(page) or {}).get("sections") or []
        out["pages"][page] = {
            "sections": [
                {"id": s["id"], "name": s.get("name", ""), "show": s.get("show", "always")}
                for s in sections
            ]
        }
    out["chips"] = [
        {"id": c["id"], "label": c.get("label", ""), "link": c.get("link")}
        for c in out.get("chips") or []
    ]
    out["elements"] = [_element(e) for e in out.get("elements") or []]
    return {k: out[k] for k in ("format", "version", "pages", "chips", "elements")}


def _element(e: dict) -> dict:
    out = {
        "id": e["id"],
        "page": e["page"],
        "section": e["section"],
        "kind": e["kind"],
        "label": e.get("label", ""),
        "enter": e.get("enter") or ENTRIES.get(e["kind"], ("",))[0],
        "link": e.get("link"),
    }
    if e.get("show_points"):
        out["show_points"] = True
    return out


def _check_sections(pages: dict) -> dict:
    sections = {}
    for page, body in pages.items():
        for s in (body or {}).get("sections", []):
            if not isinstance(s, dict) or not isinstance(s.get("id"), str) or not s["id"]:
                raise ScreenFormatError("A section of the judge screen has no id.")
            if s.get("show", "always") not in SHOWS:
                raise ScreenFormatError(
                    f"The section “{s['id']}” is shown at a time we do not know."
                )
            sections[(page, s["id"])] = s
    if len(sections) != sum(len((b or {}).get("sections", [])) for b in pages.values()):
        raise ScreenFormatError("Two sections of a page have the same id.")
    return sections


def _check_elements(elements: list, sections: dict) -> None:
    seen = set()
    for e in elements:
        if not isinstance(e, dict) or not isinstance(e.get("id"), str) or not e["id"]:
            raise ScreenFormatError("An element of the judge screen has no id.")
        if e["id"] in seen:
            raise ScreenFormatError(f"Two elements of the judge screen are called “{e['id']}”.")
        seen.add(e["id"])
        if e.get("kind") not in KINDS:
            raise ScreenFormatError(f"The element “{e['id']}” is of a kind we do not know.")
        if (e.get("page"), e.get("section")) not in sections:
            raise ScreenFormatError(f"The element “{e['id']}” is in a section that does not exist.")
        if e.get("enter") and e["enter"] not in ENTRIES[e["kind"]]:
            raise ScreenFormatError(f"The element “{e['id']}” is entered in a way it cannot be.")
        if not isinstance(e.get("label", ""), str) or len(e.get("label", "")) > LABEL_MAX:
            raise ScreenFormatError(f"The label of “{e['id']}” is too long.")
        _check_link(e.get("link"), f"The link of “{e['id']}”")


def _check_chips(chips_data: list) -> None:
    chips = set()
    for c in chips_data:
        if not isinstance(c, dict) or not isinstance(c.get("id"), str) or c["id"] in chips:
            raise ScreenFormatError("A map chip of the judge screen has no id of its own.")
        chips.add(c["id"])
        _check_link(c.get("link"), f"The link of the chip “{c['id']}”")


def read(data) -> dict:
    """``data`` as a judge screen, or :class:`ScreenFormatError` (a higher version is refused, like
    the graph's and the layout's)."""
    if not is_screen(data):
        raise ScreenFormatError("The judge screen is not in the judge screen format.")
    version = data.get("version")
    if not isinstance(version, int) or isinstance(version, bool) or version != VERSION:
        raise ScreenFormatError(
            f"The judge screen is version {version}; this site reads version {VERSION}."
        )
    pages = data.get("pages", {})
    if not isinstance(pages, dict) or not pages.keys() <= set(PAGES):
        raise ScreenFormatError("The judge screen's pages are malformed.")
    if not all(body is None or isinstance(body, dict) for body in pages.values()):
        raise ScreenFormatError("The judge screen's pages are malformed.")
    _check_elements(data.get("elements", []), _check_sections(pages))
    _check_chips(data.get("chips", []))
    return canonical(data)


def _check_link(link, what: str) -> None:
    if link is None:
        return
    keys = {"input", "field", "control", "element_type"}
    if not isinstance(link, dict) or not link.keys() <= keys or not link:
        raise ScreenFormatError(f"{what} is malformed.")
    if not all(isinstance(v, str) and v for v in link.values()):
        raise ScreenFormatError(f"{what} is malformed.")


def layout_hash(layout: dict) -> str:
    text = json.dumps(canonical(layout), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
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

    @classmethod
    def of(cls, graph: dict, rule_layout: dict, types: dict | None = None) -> Targets:
        nodes = {n["id"]: n for n in graph["nodes"] if n.get("type") in INPUT_TYPES}
        inputs = {i: e for i, e in (rule_layout.get("inputs") or {}).items() if i in nodes and e}
        return cls(nodes, inputs, dict(rule_layout.get("controls") or {}), dict(types or {}))

    def rounds(self) -> list[str]:
        """The list inputs whose rows are the stretches of a Line run, in graph order."""
        return [i for i in self.nodes if self.inputs.get(i, {}).get("rows") in ROUND_ROWS]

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


def link_by_id(ident: str, kind: str | None, targets: Targets) -> dict | None:
    """The link an element or chip called ``ident`` gets when copied into a stage: an input (or an
    ``input.field``), a control or an element type of that name that fits ``kind`` (a chip: None)."""
    candidates = []
    base, _, key = ident.partition(".")
    if key:
        candidates.append({"input": base, "field": key})
    candidates += [{"input": ident}, {"control": ident}, {"element_type": ident}]
    for link in candidates:
        what = targets.what(link)
        if what is None:
            continue
        if kind is None:  # a chip
            if what in ("type", "ticks"):
                return link
        elif what in FITS.get(kind, ()):
            return link
    return None


def link(layout: dict, targets: Targets) -> dict:
    """``layout`` with every link checked against ``targets``: one that points at nothing the stage
    has (or at the wrong kind of thing) is dropped, and an element or chip with no link takes the
    one its id names. The rest stays *Not linked*."""
    out = canonical(layout)
    for e in out["elements"]:
        if e["kind"] == "text":
            e["link"] = None
            continue
        if e["link"] and targets.what(e["link"]) not in FITS[e["kind"]]:
            e["link"] = None
        if e["link"] is None:
            e["link"] = link_by_id(e["id"], e["kind"], targets)
    for c in out["chips"]:
        if c["link"] and targets.what(c["link"]) not in ("type", "ticks"):
            c["link"] = None
        if c["link"] is None:
            c["link"] = link_by_id(c["id"], None, targets)
    return out


# --- the stage's screen -------------------------------------------------------------------------


def targets_for(stage) -> Targets:
    """:class:`Targets` of ``stage``: its rule set's inputs and controls and the stage's element
    types. Raises :class:`rescue.rules.service.NoRuleSet` for a stage without usable rules."""
    from rescue.elements import copies
    from rescue.rules.service import rule_set_for

    rule_set = rule_set_for(stage)
    types = {row.document["id"]: row.document for row in copies.rows(stage)}
    return Targets.of(rule_set.definition, rule_set.effective_layout(), types)


@transaction.atomic
def for_stage(stage):
    """The stage's :class:`~rescue.judge.models.RescueJudgeScreen`, made from the library template
    that matches its rule set (league type, year, variant) on first use, or empty when none does.
    Raises ``NoRuleSet`` for a stage without rules."""
    from rescue.judge.models import RescueJudgeScreen
    from rescue.rules.service import rule_set_for

    existing = RescueJudgeScreen.objects.filter(stage=stage).select_related("template").first()
    if existing is not None:
        return existing
    rule_set = rule_set_for(stage)
    template = library.template_for(rule_set)
    row = RescueJudgeScreen(stage=stage)
    _apply(row, template, targets_for(stage))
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
    return RescueJudgeScreen.objects.update_or_create(
        stage=stage,
        defaults={
            "layout": link(source.layout, targets_for(stage)),
            "template": source.template,
            "template_hash": source.template_hash,
        },
    )[0]


def _apply(row, template, targets: Targets) -> None:
    row.template = template
    row.template_hash = template.source_hash if template else ""
    row.layout = link(template.layout if template else empty(), targets)


def apply_template(row, template) -> None:
    """Replace ``row``'s presentation with ``template``'s (linked against the stage's rules); the
    caller saves. "Start again from a library template" and "Update available" both end here."""
    _apply(row, template, targets_for(row.stage))


def update_available(row) -> bool:
    """Whether the library template this screen came from has changed since."""
    return row.template is not None and row.template.source_hash != row.template_hash


def resolved(row, targets: Targets) -> dict:
    """The row's layout linked against the rules in force now (nothing is written)."""
    return link(read(row.layout), targets)


# --- To dos (D112) ------------------------------------------------------------------------------


@dataclass
class Todos:
    """What a judge screen still needs: rule inputs on no page and not tapped on the map, and
    elements or map chips that are *Not linked*. One list for the designer's Checks, the tile's
    count and the Rules page's strip."""

    inputs: list[dict] = field(default_factory=list)
    elements: list[dict] = field(default_factory=list)
    chips: list[dict] = field(default_factory=list)

    @property
    def count(self) -> int:
        return len(self.inputs) + len(self.elements) + len(self.chips)

    def sentence(self) -> str:
        """``2 inputs not used, 1 element not linked``; empty when there is nothing to do."""
        parts = []
        for items, noun, what in (
            (self.inputs, "input", "not used"),
            (self.elements, "element", "not linked"),
            (self.chips, "map chip", "not linked"),
        ):
            if items:
                parts.append(f"{len(items)} {noun}{'s' if len(items) != 1 else ''} {what}")
        return ", ".join(parts)


def used_inputs(layout: dict, targets: Targets) -> set[str]:
    """The rule inputs some element or chip of the (linked) ``layout`` reaches. A round field
    (Line's Lack of progress) is every round list's: the judge sees it on every stretch."""
    used: set[str] = set()
    rounds = targets.rounds()
    for e in layout["elements"]:
        if (link_ := e["link"]) and "input" in link_:
            used.add(link_["input"])
            if link_["input"] in rounds:
                used.update(rounds)
    for c in layout["chips"]:
        if not (link_ := c["link"]):
            continue
        if "input" in link_:
            used.add(link_["input"])
        else:
            fed = (targets.types[link_["element_type"]].get("link") or {}).get("input")
            if fed:
                used.add(fed)
    return used


def todos(layout: dict, targets: Targets) -> Todos:
    """The To dos of an already linked ``layout`` (:func:`link`) under ``targets``."""
    out = Todos()
    used = used_inputs(layout, targets)
    for ident, node in targets.nodes.items():
        if targets.inputs.get(ident, {}).get("enter") in NOT_TAPPED or ident not in targets.inputs:
            continue
        if ident not in used:
            label = node.get("label") or ident
            out.inputs.append({"id": ident, "label": label, "text": f"{label} is on no page."})
    for e in layout["elements"]:
        if e["kind"] != "text" and not e["link"]:
            label = e["label"] or "An element"
            out.elements.append(
                {
                    "id": e["id"],
                    "label": label,
                    "text": f"{label} is not linked, so it fills nothing.",
                }
            )
    for c in layout["chips"]:
        if not c["link"]:
            label = c["label"] or c["id"]
            out.chips.append(
                {"id": c["id"], "label": label, "text": f"The map chip {label} is not linked."}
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
    return todos(resolved(row, targets), targets)
