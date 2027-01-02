"""Saving the judge screen designer's work (spec D107, D108, D111).

The stage's screen (blocks, groups, their arrangements, labels, links) is the stage's own. A Yes/No question that
fills nothing is a *control* with rules, and those are the rule set's, shared by every stage on it:
saving them writes ``RescueRuleSet.layout``, and what changes a score makes a new rule version
(:func:`rescue.rules.models.version_hash`) the host then re-scores on purpose. The browser is never
trusted: the posted screen goes through :func:`rescue.judge.screen.read` and
:func:`rescue.judge.screen.link`, the posted controls are cut down to what a browser may set and
checked like any other layout."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from django.db import IntegrityError, transaction
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from core.concurrency import Stale, check_token, check_tokens
from core.ids import parse_pk
from core.models import tournament_tz
from rescue.judge import designer_state, flow_rules, flow_share, flows, screen
from rescue.judge.models import RescueJudgeScreen, RescueJudgeScreenTemplate
from rescue.maps import model as map_model
from rescue.rules import library, rescore
from rescue.rules.layout import check as layout_check
from rescue.rules.layout import model as layout_model
from rescue.rules.layout import score_rules
from rescue.rules.layout.model import CHECKPOINT, FINISHED
from rescue.rules.models import RescueRuleSet, RescueStageRules, version_hash
from rescue.rules.service import clock_node, rule_set_for, wanted_variant

CONTROL_ID = re.compile(r"[A-Za-z0-9_.-]{1,60}")
MAX_CONTROLS = 60
NAME_MAX = RescueJudgeScreenTemplate._meta.get_field("name").max_length
_KEEP = object()  # a Save that names no template keeps the screen's
#: How many templates of its own a tournament may keep.
MAX_TOURNAMENT_TEMPLATES = 50


class Refused(Exception):
    """The save or preview is refused; ``message`` is the plain sentence the page shows."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message, self.status = message, status


def _per_of(layout: dict, targets: screen.Targets) -> dict[str, str]:
    """``{control id: "round" | "tile" | "run"}`` of the Yes/No blocks linked to a control: how often
    the group they sit in is drawn (:func:`rescue.judge.flows.per_of`)."""
    stretch = targets.per_stretch(layout["blocks"])
    return {
        b["link"]["control"]: flows.per_of(layout, b["id"], stretch)
        for b in layout["blocks"]
        if b["link"] and "control" in b["link"]
    }


def clean_controls(posted, targets: screen.Targets, layout: dict) -> dict:
    """The rule set's controls (the Yes/No questions) as the designer posted them, cut down to what a
    browser may set: a question's label. What the rules own (``fills``, an existing question's
    ``per``) is read from the stored ``targets``; a new question is asked per stretch, per
    tile or per run as the group its block sits in is drawn (``layout``'s). A question's
    rules are not posted: they live in the flows and are compiled into the rule set's score
    rules, so ``when`` is always empty. Raises :class:`Refused` for a malformed one or the removal
    of a control the rules need."""
    if not isinstance(posted, dict) or len(posted) > MAX_CONTROLS:
        raise Refused("The questions of this judge screen are malformed.")
    stored, nodes = targets.controls, targets.nodes
    per_of = _per_of(layout, targets)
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
            **(old or {"fills": None}),
            "label": label.strip(),
            "kind": "yesno",
            "per": old.get("per") if old else per_of.get(cid, "run"),
            "when": [],
        }
    for cid, old in stored.items():
        if cid not in out and (old.get("fills") or cid in (CHECKPOINT, FINISHED)):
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
    blocked: list[dict] = field(default_factory=list)  # Must fix: another stage cannot take it


def read_draft(stage, payload: dict, *, preview: bool = True) -> Draft:
    """The posted work as a :class:`Draft`, or :class:`Refused`. ``preview``: also work out the score
    rules the rule set would hold after the save (:func:`flow_share.plan`), as far as the flows
    compile; a Save does that itself."""
    targets = screen.targets_for(stage)
    posted = payload.get("layout")
    if isinstance(posted, dict) and posted.get("version") != screen.VERSION:
        raise Refused("The designer sends the current judge screen format; reload the page.")
    try:
        layout = screen.read(posted, league=stage.stage_type)
    except screen.ScreenFormatError as error:
        raise Refused(str(error)) from error
    stored = targets.controls
    controls = clean_controls(payload.get("controls"), targets, layout)
    targets.controls = controls
    for b in layout["blocks"]:
        link = b["link"]
        if link and not screen.fits(b["kind"], link, targets):
            raise Refused(f"“{b['label']}” cannot be linked to that.")
        if link and "control" in link and b["enter"] != "buttons":
            raise Refused(
                f"“{b['label']}” asks a question with rules, so it needs Yes and No buttons."
            )
    rules, blocked = None, []
    if preview and (mine := _compile(layout, targets, strict=False)) is not None:
        rule_set = rule_set_for(stage)
        old = screen.read(screen.for_stage(stage).layout, stored, stage.stage_type)
        linked = screen.link(layout, targets)
        try:
            result = flow_share.plan(
                stage, rule_set, old, linked, mine, stored, _old_rules(old, targets)
            )
        except flow_share.TooManyRules as error:
            raise Refused(_too_many(error.count)) from error
        except flow_share.SiblingCannot as error:
            sel = f"node:{error.key}:{error.node_id}"
            blocked = [{"level": "must", "text": error.message, "sel": sel}]
        else:
            rules = result.rules
    return Draft(layout, controls, rules, blocked)


def _too_many(count: int) -> str:
    return (
        f"With the other stages' score actions this rule set would have {count} score "
        f"rules; at most {score_rules.MAX_RULES}. Remove some score actions."
    )


def _old_rules(old: dict, targets: screen.Targets) -> list[dict] | None:
    """The rules the stored screen ``old`` compiles to; None when it does not (it is then no owner
    of any rule)."""
    try:
        return flow_rules.compile(screen.link(old, targets), targets)
    except flow_rules.FlowError:
        return None


def _compile(layout: dict, targets: screen.Targets, *, strict: bool) -> list | None:
    """The score rules the flows of ``layout`` (read, linked here) compile to; None when they cannot
    and ``strict`` is off."""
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


def _require_current(row: RescueJudgeScreen, rule_set: RescueRuleSet, posted: dict) -> None:
    """Refuse (409, saying who) a save over a newer one of the screen or the rule set."""
    try:
        check_tokens([(row, posted.get("screen")), (rule_set, posted.get("rules"))])
    except Stale as error:
        raise Refused(str(error), 409) from error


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
    flow_share.lock_screens(rule_set)  # then the stages' screens, by stage id
    row = RescueJudgeScreen.objects.select_for_update().get(pk=screen.for_stage(stage).pk)
    posted = payload.get("tokens")
    posted = posted if isinstance(posted, dict) else {}
    _require_current(row, rule_set, posted)
    draft = read_draft(stage, payload, preview=False)
    chosen = chosen_template(stage, payload["template"]) if "template" in payload else _KEEP
    targets = screen.targets_for(stage)
    stored = targets.controls
    _unusable_removals(stage, rule_set, [c for c in stored if c not in draft.controls])
    targets.controls = draft.controls
    layout = screen.link(draft.layout, targets)
    _refuse_must_fix(stage, layout, targets, "saving")
    try:
        result = flow_share.plan(
            stage,
            rule_set,
            screen.read(row.layout, stored, stage.stage_type),
            layout,
            _compile(layout, targets, strict=True),
            stored,
            _old_rules(screen.read(row.layout, stored, stage.stage_type), targets),
        )
    except flow_share.TooManyRules as error:
        raise Refused(_too_many(error.count)) from error
    except flow_share.SiblingCannot as error:
        raise Refused(error.message) from error
    rules = result.rules
    clock_changed = _clock_id(rule_set, row.layout) != _clock_id(rule_set, layout)
    controls = flow_rules.mirror_when(draft.controls, rules)
    rules_changed = False
    if _rules_only(controls) != _rules_only(stored) or _rules_moved(rule_set, rules):
        before = version_hash(rule_set.definition, rule_set.layout)
        rule_set.layout = layout_model.canonical(
            {**rule_set.effective_layout(), "controls": controls, "score_rules": rules}
        )
        rule_set.save(update_fields=["layout", "updated_at"])
        rules_changed = version_hash(rule_set.definition, rule_set.layout) != before
    flow_share.apply(result)
    row.layout = layout
    if chosen is not _KEEP:  # the organizer chose another template (or none) in the designer
        row.template, row.template_hash = chosen, chosen.source_hash if chosen else ""
    row.save(update_fields=["layout", "template", "template_hash", "updated_at"])
    when = timezone.localtime(row.updated_at, tournament_tz(stage.league.tournament))
    return Saved(
        when.strftime("%H:%M %Z"),
        rules_changed or clock_changed,  # a changed clock link fills another Time input
        tokens(row, rule_set),
        rules_changed,
        clock_changed,
    )


def _rules_moved(rule_set, rules: list[dict]) -> bool:
    """Whether ``rules`` must be stored. In stored rules ids count: a rule names the action that owns
    it (one deleted and recreated has a new one). The starter's get theirs anew on each save."""
    held = rule_set.effective_layout().get("score_rules") or []
    if rule_set.layout:
        return rules != held
    return flow_share.bare_rules(rules) != flow_share.bare_rules(held)


def _refuse_must_fix(stage, layout: dict, targets: screen.Targets, doing: str) -> None:
    docs = [map_model.load(m) for m in stage.rescue_maps.order_by("pk")]
    entry = wanted_variant(stage) == "entry"
    checks = designer_state.checks(layout, targets, stage.stage_type, docs, entry=entry)
    must = [c for c in checks if c["level"] == "must"]
    if must:
        raise Refused(must[0]["text"] + f" Fix it before {doing}.")


def chosen_template(stage, value) -> RescueJudgeScreenTemplate | None:
    """The template the designer's Template pick list names: a row ``stage`` may start from (the
    site library's or its tournament's, for its league type), or None for ``"empty"``."""
    if value == "empty":
        return None
    template = screen.templates_for(stage).filter(pk=parse_pk(value)).first()
    if template is None:
        raise Refused("That template is not one this stage can use.", 404)
    return template


def template_draft(stage, payload: dict) -> dict:
    """The presentation ``stage``'s screen would have under the template the payload names, linked
    against the stage's rules (what Apply writes, :func:`apply_template`, drawn as a draft: nothing is
    stored, Undo takes it back, the Save does the score rules' write-through and refusals, D108)."""
    template = chosen_template(stage, payload.get("template"))
    try:
        current = screen.read(payload.get("layout"), league=stage.stage_type)
    except screen.ScreenFormatError as error:
        raise Refused(str(error)) from error
    return screen.layout_from(template, current, screen.targets_for(stage))


@transaction.atomic
def save_as_template(stage, payload: dict) -> RescueJudgeScreenTemplate:
    """Save the posted screen as a template of ``stage``'s tournament, for the stages of its league
    type: its links are cleared (a template links nothing). Raises :class:`Refused` for a name that is
    taken or a screen with a Must fix."""
    tournament = stage.league.tournament
    name = _free_name(tournament, payload.get("name"))
    if tournament.rescue_judge_screen_templates.count() >= MAX_TOURNAMENT_TEMPLATES:
        raise Refused(f"A tournament can keep {MAX_TOURNAMENT_TEMPLATES} templates of its own.")
    rule_set = rule_set_for(stage)
    draft = read_draft(stage, payload, preview=False)
    targets = screen.targets_for(stage)
    targets.controls = draft.controls
    _refuse_must_fix(stage, screen.link(draft.layout, targets), targets, "saving it as a template")
    layout, _ = screen.without_links(draft.layout)
    try:
        with transaction.atomic():  # a second save of the same name at the same moment loses here
            return RescueJudgeScreenTemplate.objects.create(
                tournament=tournament,
                name=name,
                league_type=stage.stage_type,
                year=rule_set.year,
                variant=rule_set.variant,
                layout=layout,
                source_hash=screen.layout_hash(layout),
            )
    except IntegrityError:
        raise Refused(f"There is already a template called {name}.") from None


def _free_name(tournament, posted, row=None) -> str:
    """``posted`` as the name of a template of ``tournament`` (``row``: the one being renamed), or
    :class:`Refused`."""
    name = " ".join(str(posted or "").split())
    if not name:
        raise Refused("Give the template a name.")
    if len(name) > NAME_MAX:
        raise Refused(f"Use at most {NAME_MAX} characters for the name.")
    taken = RescueJudgeScreenTemplate.objects.filter(
        Q(tournament__isnull=True) | Q(tournament=tournament), name__iexact=name
    ).exclude(pk=getattr(row, "pk", None))
    if taken.exists() or name.lower() in {n.lower() for n in library.bundled_template_names()}:
        raise Refused(f"There is already a template called {name}.")
    return name


def own_templates(stage):
    """The tournament's own templates that ``stage``'s screen can start from."""
    return screen.templates_for(stage).filter(tournament=stage.league.tournament)


def _current_template(stage, pk, token) -> RescueJudgeScreenTemplate:
    """The posted own template, locked; 409 when it is gone or was changed since the page."""
    row = own_templates(stage).select_for_update().filter(pk=parse_pk(pk)).first()
    if row is None:
        raise Refused("That template was deleted already.", 409)
    try:
        check_token(row, token)
    except Stale as error:
        raise Refused(str(error), 409) from error
    return row


@transaction.atomic
def rename_template(stage, pk, token, posted_name) -> str:
    row = _current_template(stage, pk, token)
    row.name = _free_name(stage.league.tournament, posted_name, row)
    try:
        with transaction.atomic():  # two renames to one name: the second loses
            row.save(update_fields=["name", "updated_at"])
    except IntegrityError:
        raise Refused(f"There is already a template called {row.name}.") from None
    return row.name


@transaction.atomic
def delete_template(stage, pk, token) -> str:
    row = _current_template(stage, pk, token)
    name = row.name
    delete_row(row)
    return name


@transaction.atomic
def delete_row(row: RescueJudgeScreenTemplate) -> int:
    """Delete a template. The stages that copied it keep their screens and lose only the link (no
    more "Update available"), saved one by one so the change is logged. Returns how many stages were
    unlinked."""
    screens = list(row.screens.all())
    for stage_screen in screens:
        stage_screen.template = None
        stage_screen.save(update_fields=["template", "updated_at"])
    row.delete()
    return len(screens)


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
def apply_template(stage, template, posted: dict) -> bool:
    """Replace ``stage``'s judge screen with ``template``'s and bring the rule set's score rules and
    the other stages' screens in line, as a Save of the new screen would; True when that made a new
    rule version. The locks are a Save's (the rule set, then the stages' screens by stage id).
    ``posted``: the :func:`tokens` of the page that asked (a newer save is a 409).
    Nothing changes, and :class:`Refused` says why, when that, the flows cannot be turned into rules, the
    rule set would refuse the result, or another stage cannot take it."""
    rule_set = RescueRuleSet.objects.select_for_update().get(pk=rule_set_for(stage).pk)
    flow_share.lock_screens(rule_set)
    row = RescueJudgeScreen.objects.select_for_update().get(pk=screen.for_stage(stage).pk)
    _require_current(row, rule_set, posted)
    old = row.layout
    screen.apply_template(row, template)
    layout = rule_set.effective_layout()
    controls = layout.get("controls") or {}
    try:
        targets = screen.targets_for(stage)
        new = screen.link(row.layout, targets)
        before = screen.read(old, controls, stage.stage_type)
        result = flow_share.plan(
            stage,
            rule_set,
            before,
            new,
            flow_rules.compile(new, targets),
            controls,
            _old_rules(before, targets),
            can_remove=False,  # a template's actions are not the person's to remove
        )
    except (screen.ScreenFormatError, flow_rules.FlowError) as error:
        raise Refused(str(error)) from error
    except flow_share.TooManyRules as error:
        raise Refused(_too_many(error.count)) from error
    except flow_share.SiblingCannot as error:
        raise Refused(error.message) from error
    rules = result.rules
    if problem := rule_problem(rule_set, rules):
        raise Refused(problem)
    row.save()
    flow_share.apply(result)
    if not _rules_moved(rule_set, rules):
        return False
    version = version_hash(rule_set.definition, rule_set.layout)
    rule_set.layout = layout_model.canonical(
        {**layout, "controls": flow_rules.mirror_when(controls, rules), "score_rules": rules}
    )
    rule_set.save(update_fields=["layout", "updated_at"])
    return version_hash(rule_set.definition, rule_set.layout) != version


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
    return lines[:limit] + (["and more"] if len(lines) > limit else [])
