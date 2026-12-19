"""Saving the judge screen designer's work (spec D107, D108, D111).

The stage's screen (blocks, groups, their arrangements, labels, links) is the stage's own. A Yes/No question that
fills nothing is a *control* with rules, and those are the rule set's, shared by every stage on it:
saving them writes ``RescueRuleSet.layout``, and what changes a score makes a new rule version
(:func:`rescue.rules.models.version_hash`) the host then re-scores on purpose. The browser is never
trusted: the posted screen goes through :func:`rescue.judge.screen.read` and
:func:`rescue.judge.screen.link`, the posted controls are cut down to what a browser may set and
checked like any other layout."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from core.models import tournament_tz
from rescue.judge import designer_state, flows, screen
from rescue.judge.models import RescueJudgeScreen
from rescue.rules import rescore
from rescue.rules.layout import check as layout_check
from rescue.rules.layout import model as layout_model
from rescue.rules.layout import score_rules
from rescue.rules.models import RescueRuleSet, RescueStageRules, version_hash
from rescue.rules.service import NoRuleSet, clock_node, rule_set_for

CONTROL_ID = re.compile(r"[A-Za-z0-9_.-]{1,60}")
MAX_CONTROLS = 60
STALE = "Someone saved after you opened it. Reload."


class Refused(Exception):
    """The save or preview is refused; ``message`` is the plain sentence the page shows."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message, self.status = message, status


def _per_of(layout: dict) -> dict[str, str]:
    """``{control id: "round" | "tile" | "run"}`` of the Yes/No blocks linked to a control: how often
    the group they sit in is drawn, from the Run flow (:func:`rescue.judge.flows.per_of`)."""
    return {
        b["link"]["control"]: flows.per_of(layout, b["id"])
        for b in layout["blocks"]
        if b["link"] and "control" in b["link"]
    }


def clean_controls(posted, stored: dict, nodes: dict, layout: dict) -> dict:
    """The rule set's controls (the Yes/No questions) as the designer posted them, cut down to what a
    browser may set: a question's label. What the rules own (``fills``, ``closes_later``, an
    existing question's ``per``) is read from ``stored``; a new question is asked per stretch, per
    tile or per run as the group its block sits in is drawn (``layout``'s Run flow). A question's
    rules are not posted: they live in the flows and are compiled into the rule set's score
    rules, so ``when`` is always empty. Raises :class:`Refused` for a malformed one or the removal
    of a control the rules need."""
    if not isinstance(posted, dict) or len(posted) > MAX_CONTROLS:
        raise Refused("The questions of this judge screen are malformed.")
    per_of = _per_of(layout)
    out = {}
    for cid, raw in posted.items():
        if not isinstance(cid, str) or not CONTROL_ID.fullmatch(cid) or not isinstance(raw, dict):
            raise Refused("A question of this judge screen is malformed.")
        label = raw.get("label")
        if not isinstance(label, str) or not label.strip() or len(label) > screen.LABEL_MAX:
            raise Refused("Give every question a label.")
        old = stored.get(cid)
        out[cid] = {
            # a new question fills nothing; the rules own what an old one fills
            **(old or {"fills": None, "closes_later": False}),
            "label": label.strip(),
            "kind": "yesno",
            "per": old.get("per") if old else per_of.get(cid, "run"),
            "when": [],
        }
    for cid, old in stored.items():
        if cid not in out and (old.get("fills") or old.get("closes_later")):
            raise Refused(
                f"“{old.get('label', cid)}” is needed by the rules and cannot be removed."
            )
    for cid, control in out.items():
        for p in layout_check.must_fix(
            layout_check._check_controls({"controls": {cid: control}}, nodes)
        ):
            raise Refused(p.message)
    return out


@dataclass
class Draft:
    layout: dict  # a read screen
    controls: dict  # clean controls
    score_rules: list | None = None  # what the flows compile to; None: they do not (yet)


def read_draft(stage, payload: dict, *, compile_rules: bool = False) -> Draft:
    """The posted work as a :class:`Draft`, or :class:`Refused`. ``compile_rules`` (a Save) also turns
    the flows' score actions into the rule set's score rules and refuses what cannot be; a preview
    shows what it can."""
    targets = screen.targets_for(stage)
    posted = payload.get("layout")
    if isinstance(posted, dict) and posted.get("version") != screen.VERSION:
        raise Refused("The designer sends the current judge screen format; reload the page.")
    try:
        layout = screen.read(posted)
    except screen.ScreenFormatError as error:
        raise Refused(str(error)) from error
    stored = targets.controls
    controls = clean_controls(payload.get("controls"), stored, targets.nodes, layout)
    targets.controls = controls
    for b in layout["blocks"]:
        link = b["link"]
        if link and not screen.fits(b["kind"], link, targets):
            raise Refused(f"“{b['label']}” cannot be linked to that.")
        if link and "control" in link and b["enter"] != "buttons":
            raise Refused(
                f"“{b['label']}” asks a question with rules, so it needs Yes and No buttons."
            )
    for c in layout["chips"]:
        if c["link"] and not screen.fits(None, c["link"], targets):
            raise Refused(f"The map chip “{c['label']}” cannot show that.")
    rules = _compile(layout, targets, strict=compile_rules)
    if rules is not None:  # what the rule set will hold: the other stages' rules score this one too
        rules = union_rules(rule_set_for(stage), stage, rules, stored)
    return Draft(layout, controls, rules)


def _compile(layout: dict, targets: screen.Targets, *, strict: bool) -> list | None:
    """The score rules the flows of ``layout`` (read, linked here) compile to; None when they cannot
    and ``strict`` is off."""
    from rescue.judge import flow_rules

    linked = screen.link(layout, targets)
    try:
        return flow_rules.compile(linked, targets)
    except flow_rules.FlowError as error:
        if strict:
            raise Refused(str(error)) from error
        return None


def tokens(row: RescueJudgeScreen, rule_set: RescueRuleSet) -> dict:
    """What the page carries to tell a save over a newer one: when the screen and the rule set
    were last saved."""
    saved = row.updated_at  # None: an archived tournament's screen that was never stored
    return {
        "screen": saved.isoformat() if saved else "",
        "rules": rule_set.updated_at.isoformat(),
    }


def kept_controls(stage, rule_set) -> list[str]:
    """The controls the designer never removes: the rules' own, and the ones another stage's
    screen on this rule set shows (by link or by id, which is how a template links them)."""
    others = RescueJudgeScreen.objects.filter(
        stage__in=RescueStageRules.objects.filter(rule_set=rule_set)
        .exclude(stage=stage)
        .values("stage")
    )
    used = set()
    for other in others:
        try:
            blocks = screen.read(other.layout)["blocks"]
        except screen.ScreenFormatError:
            continue  # a screen this site cannot read shows nothing
        used.update(
            key for b in blocks for key in (b["id"], (b["link"] or {}).get("control")) if key
        )
    return sorted(used | set(designer_state.builtin_controls(rule_set.definition)))


def _unusable_removals(stage, rule_set, removed: list[str]) -> None:
    kept = kept_controls(stage, rule_set)
    for cid in removed:
        if cid in kept:
            raise Refused(
                f"The question “{cid}” is used by the rules or by another stage's judge screen, "
                "so it cannot be removed."
            )


@dataclass
class Saved:
    saved_at: str  # "14:32 CET"
    scores_changed: bool
    tokens: dict
    rules_changed: bool = False  # a rule version changed: every stage on the rule set is affected
    clock_changed: bool = False  # only this stage's runs change


@transaction.atomic
def save(stage, payload: dict) -> Saved:
    """Store the draft: the screen on the stage, changed controls on the rule set. Raises
    :class:`Refused` (a save over a newer one is 409)."""
    rule_set = RescueRuleSet.objects.select_for_update().get(pk=rule_set_for(stage).pk)
    row = RescueJudgeScreen.objects.select_for_update().get(pk=screen.for_stage(stage).pk)
    posted = payload.get("tokens") or {}
    if posted != tokens(row, rule_set):
        raise Refused(STALE, 409)
    draft = read_draft(stage, payload)
    targets = screen.targets_for(stage)
    stored = targets.controls
    _unusable_removals(stage, rule_set, [c for c in stored if c not in draft.controls])
    targets.controls = draft.controls
    layout = screen.link(draft.layout, targets)
    must = [
        c for c in designer_state.checks(layout, targets, stage.stage_type) if c["level"] == "must"
    ]
    if must:
        raise Refused(must[0]["text"] + " Fix it before saving.")
    rules = union_rules(rule_set, stage, _compile(layout, targets, strict=True), stored)
    if len(rules) > score_rules.MAX_RULES:
        raise Refused(
            f"With the other stages' score actions this rule set would have {len(rules)} score "
            f"rules; at most {score_rules.MAX_RULES}. Remove some score actions."
        )
    clock_changed = _clock_id(rule_set, row.layout) != _clock_id(rule_set, layout)
    rules_changed = False
    if _rules_only(draft.controls) != _rules_only(stored) or designer_state.bare_rules(
        rules
    ) != designer_state.bare_rules(rule_set.effective_layout().get("score_rules")):
        _upgrade_siblings(stage, rule_set, stored)
        before = version_hash(rule_set.definition, rule_set.layout)
        rule_set.layout = layout_model.canonical(
            {**rule_set.effective_layout(), "controls": draft.controls, "score_rules": rules}
        )
        rule_set.save(update_fields=["layout", "updated_at"])
        rules_changed = version_hash(rule_set.definition, rule_set.layout) != before
    row.layout = layout
    row.save(update_fields=["layout", "updated_at"])
    when = timezone.localtime(row.updated_at, tournament_tz(stage.league.tournament))
    return Saved(
        when.strftime("%H:%M %Z"),
        rules_changed or clock_changed,  # a changed clock link fills another Time input
        tokens(row, rule_set),
        rules_changed,
        clock_changed,
    )


def _stage_rules(stage, controls: dict) -> list[dict]:
    """The score rules the screen of ``stage`` compiles to: its stored one, or the library
    template it will get when it has never been opened (none when it cannot be read). A screen older than version 3 gets
    its flows from ``controls``, the rule set's before this save took their rules away."""
    from rescue.judge import flow_rules

    row = RescueJudgeScreen.objects.filter(stage=stage).first()
    try:
        if row is None:  # never opened: the screen it will get is the library template's
            row = screen.new_for(stage)
        targets = screen.targets_for(stage)
        targets.controls = controls
        return flow_rules.compile(screen.link(row.layout, targets), targets)
    except screen.ScreenFormatError, flow_rules.FlowError, NoRuleSet:
        return []


def union_rules(rule_set, stage, mine: list[dict] | None, controls: dict) -> list[dict]:
    """The rule set's ``score_rules``: the rules of every stage that scores with it, so one stage
    saving never takes another's away. ``mine``: what the draft of ``stage`` compiles to (None: its
    stored screen). Stages in the order of their ids, each stage's rules in the order its flows
    give them; a rule two stages share (same op, input, field, amount, scope and condition) is one;
    ids ``<flow key>.<node id>`` get a number added when two stages use the same one."""
    out, seen, ids = [], set(), set()
    links = RescueStageRules.objects.filter(rule_set=rule_set).select_related("stage")
    for link in sorted(links, key=lambda link: link.stage_id):
        if link.stage_id == stage.pk and mine is not None:
            rules = mine
        else:
            rules = _stage_rules(link.stage, controls)
        for rule in rules:
            content = json.dumps({k: v for k, v in rule.items() if k != "id"}, sort_keys=True)
            if content in seen:
                continue
            seen.add(content)
            ident, number = rule["id"], 1
            while ident in ids:
                number += 1
                ident = f"{rule['id']}.{number}"
            ids.add(ident)
            out.append({**rule, "id": ident})
    return out


def rule_problem(rule_set, rules: list[dict]) -> str:
    """Why the rule set would refuse the score ``rules`` (a plain sentence naming the rule), or ""."""
    layout = rule_set.effective_layout()
    found = layout_check.must_fix(
        layout_check._check_score_rules({**layout, "score_rules": rules}, _nodes(rule_set))
    )
    return found[0].message if found else ""


def _nodes(rule_set) -> dict:
    return screen.Targets.of(rule_set.definition, rule_set.effective_layout()).nodes


@transaction.atomic
def sync_score_rules(stage) -> tuple[bool, str]:
    """Bring the rule set's score rules in line with the stored screens of all its stages (after a
    screen is replaced by a template): ``(a new rule version was made, why the rules were not
    changed)``. The rules go through the same checks as a Save; when the screen's flows cannot be
    turned into rules, or the rule set would refuse the result, the old rules stay."""
    from rescue.judge import flow_rules

    rule_set = RescueRuleSet.objects.select_for_update().get(pk=rule_set_for(stage).pk)
    layout = rule_set.effective_layout()
    try:
        targets = screen.targets_for(stage)
        mine = flow_rules.compile(screen.link(screen.for_stage(stage).layout, targets), targets)
    except (screen.ScreenFormatError, flow_rules.FlowError) as error:
        return False, str(error)
    rules = union_rules(rule_set, stage, mine, layout.get("controls") or {})
    if designer_state.bare_rules(rules) == designer_state.bare_rules(layout.get("score_rules")):
        return False, ""
    if problem := rule_problem(rule_set, rules):
        return False, problem
    before = version_hash(rule_set.definition, rule_set.layout)
    rule_set.layout = layout_model.canonical({**layout, "score_rules": rules})
    rule_set.save(update_fields=["layout", "updated_at"])
    return version_hash(rule_set.definition, rule_set.layout) != before, ""


def _upgrade_siblings(stage, rule_set, controls: dict) -> None:
    """Store the screens of the other stages on ``rule_set`` that are older than version 3 as
    version 3, with the flows their questions' rules make (``controls``: the questions as they are
    before this save empties those rules): a screen is read fresh every time, so it would lose them."""
    rows = (
        RescueJudgeScreen.objects.select_for_update()
        .select_related("stage")
        .filter(
            stage__in=RescueStageRules.objects.filter(rule_set=rule_set)
            .exclude(stage=stage)
            .values("stage")
        )
    )
    for row in rows:
        if isinstance(row.layout, dict) and row.layout.get("version") == screen.VERSION:
            continue
        try:
            targets = screen.targets_for(row.stage)
            targets.controls = controls
            row.layout = screen.link(row.layout, targets)
        except screen.ScreenFormatError, NoRuleSet:
            continue  # a screen this site cannot read stays as it is
        row.save(update_fields=["layout", "updated_at"])


def _clock_id(rule_set, layout: dict) -> str | None:
    """The Time input the judge's seconds fill under ``layout``'s clock link."""
    link = (layout.get("clock") or {}).get("link") or {}
    return (clock_node(rule_set.definition, link.get("input")) or {}).get("id")


def _rules_only(controls: dict) -> dict:
    """``controls`` without answers that do nothing: a No with no action is the same rule as none."""
    return {
        ident: {**c, "when": [g for g in c.get("when", []) if g.get("do")]}
        for ident, c in controls.items()
    }


def rescore_steps(rule_set: RescueRuleSet, *, clock_stage=None, rules_changed=True) -> list[dict]:
    """Every stage on ``rule_set`` with the runs its re-score page would change: a rule change is
    never re-scored silently, the host opens each page and confirms. A changed clock link of
    ``clock_stage`` changes no rule version, so no run is out of date: its step lists the judged
    runs whose score really changes (the page's ``?judged=1``); when only the clock changed, it is
    the only step."""
    links = rule_set.stage_links.select_related("stage__league__tournament")
    steps = []
    for link in links:
        stage = link.stage
        clock = clock_stage is not None and stage.pk == clock_stage.pk
        if not (rules_changed or clock):
            continue
        url = reverse(
            "rescue:stage_rescore",
            kwargs={
                "slug": stage.league.tournament.slug,
                "abbrev": stage.league.abbrev,
                "pk": stage.pk,
            },
        )
        stale = rescore.stale_count(stage)
        if clock:
            stale = sum(
                1 for row in rescore.plan(stage, judged=True) if row.writable and row.changed
            )
            url += "?judged=1"
        steps.append({"name": f"{stage.league.abbrev} · {stage.name}", "stale": stale, "url": url})
    return steps


def template_changes(row: RescueJudgeScreen, targets: screen.Targets, limit: int = 12) -> list[str]:
    """What the library template this screen came from has that this screen does not (what
    "Update" would bring), in a few plain lines."""
    if row.template is None:
        return []
    theirs = screen.link(row.template.layout, targets)
    mine = screen.resolved(row, targets)
    have = {b["id"]: b for b in mine["blocks"]}
    lines = []
    for b in theirs["blocks"]:
        if b["id"] not in have:
            lines.append(f"New: {b['label'] or b['id']}")
        elif have[b["id"]]["label"] != b["label"]:
            lines.append(f"Renamed: {have[b['id']]['label']} → {b['label']}")
    ours = {b["id"] for b in theirs["blocks"]}
    lines += [f"Removed: {b['label'] or b['id']}" for b in mine["blocks"] if b["id"] not in ours]
    chips = {c["id"] for c in mine["chips"]}
    lines += [f"New map chip: {c['label']}" for c in theirs["chips"] if c["id"] not in chips]
    return lines[:limit] + (["and more"] if len(lines) > limit else [])
