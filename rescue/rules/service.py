"""Scoring a Rescue run with its stage's rule set.

``ensure_stage_rules`` gives a run stage its tournament copy of the matching library rule set
and its own copies of the element library (called when the stage is made, never while scoring). ``score_run`` turns a judge payload into the
fields to store on the run; ``rescore`` does the same from the stored judge log.
"""

from __future__ import annotations

import logging

from core.rule_graph import model
from core.rule_graph.check import errors
from core.rule_graph.dryrun import CANNOT_SCORE, graph_problems
from core.rule_graph.evaluate import NodeError, evaluate
from core.rule_graph.model import content_hash
from core.rule_graph.nodes import RuleError
from rescue.constants import (
    RESCUE_APP_LABEL,
    RESCUE_STAGE_TYPE_LINE,
    RESCUE_STAGE_TYPE_MAZE,
    RESCUE_STAGE_TYPE_SIMULATION,
)
from rescue.judge import log as judge_log
from rescue.judge.values import build_values
from rescue.maps import model as map_model
from rescue.rules import library
from rescue.rules.adapters import simulation
from rescue.rules.adapters.binds import inputs_by_binds
from rescue.rules.layout import model as layout_model
from rescue.rules.models import RescueRuleSet, RescueStageRules

logger = logging.getLogger(__name__)

#: The stage types that score with a rule set.
RUN_STAGE_TYPES = (RESCUE_STAGE_TYPE_LINE, RESCUE_STAGE_TYPE_MAZE, RESCUE_STAGE_TYPE_SIMULATION)


class NoRuleSet(Exception):
    """The stage has no rule set (it was not provisioned)."""


class RulesCannotScore(NoRuleSet):
    """The stage's rules are readable, but a node cannot score this run; ``reason`` says why."""

    def __init__(self, stage, reason):
        super().__init__(f"{stage}: the rules cannot score this run ({reason}).")
        self.reason = str(reason)


_VERDICTS: dict[str, str | None] = {}


def unusable_reason(definition) -> str | None:
    """Why ``definition`` cannot score runs (its first check error or dry-run problem, as a
    sentence without the final full stop), or None when it can; notes never count. A rule set made
    with New has no links yet and scores every run 0, so nothing may link or score with it before
    the editor's own checks pass. Remembered by content hash: the dry run is bounded, not free."""
    digest = content_hash(definition)
    if digest not in _VERDICTS:
        if len(_VERDICTS) >= 64:
            _VERDICTS.clear()
        found = errors(graph_problems(definition))
        _VERDICTS[digest] = (
            found[0].message.removeprefix(CANNOT_SCORE).rstrip(".") if found else None
        )
    return _VERDICTS[digest]


def clock_node(graph: dict | None, linked: str | None = None) -> dict | None:
    """The Time input the judge's clock fills: the one the stage's judge screen links (``linked``,
    a node id), else the first one with a limit. None when the graph has no such node."""
    times = [n for n in (graph or {}).get("nodes") or () if n.get("type") == "time"]
    for node in times:
        if linked is not None and node.get("id") == linked:
            return node
    return next((n for n in times if limit_of(n)), None)


def limit_of(node: dict | None) -> int | None:
    limit = ((node or {}).get("settings") or {}).get("limit")
    return limit if isinstance(limit, int) and not isinstance(limit, bool) and limit > 0 else None


def clock_links(stage_ids) -> dict[int, str | None]:
    """``{stage id: node id its judge screen's clock is linked to}`` (None: not linked, or no screen
    yet). Reads the stored document without upgrading it: only a version 2 screen has a link."""
    from rescue.judge.models import RescueJudgeScreen

    found = dict.fromkeys(stage_ids)
    for stage_id, layout in RescueJudgeScreen.objects.filter(stage_id__in=found).values_list(
        "stage_id", "layout"
    ):
        link = ((layout or {}).get("clock") or {}).get("link") if isinstance(layout, dict) else None
        found[stage_id] = link.get("input") if isinstance(link, dict) else None
    return found


def clock_input_of(stage_id: int, graph: dict) -> str | None:
    """The id of the Time input the stage's judge seconds fill under ``graph`` (:func:`clock_node`);
    one query. Read it once and pass it on when scoring many runs of a stage."""
    return (clock_node(graph, clock_links([stage_id])[stage_id]) or {}).get("id")


def time_limits(stage_ids) -> dict[int, int | None]:
    """``{stage id: run time limit in seconds}`` of the stages' rule sets: the ``limit`` of the Time
    input the stage's judge screen links to its clock, else of the graph's first Time input with a
    limit (:func:`clock_node`); None when a stage has no rule set or that input sets none. Two
    queries for all the stages, so a loop over many runs reads each rule set once."""
    found = dict.fromkeys(stage_ids)
    links = clock_links(found)
    rows = RescueStageRules.objects.filter(stage_id__in=found).values_list(
        "stage_id", "rule_set__definition"
    )
    for stage_id, graph in rows:
        found[stage_id] = limit_of(clock_node(graph, links[stage_id]))
    return found


def time_limit(stage_id: int) -> int | None:
    """``time_limits`` of one stage."""
    return time_limits([stage_id])[stage_id]


def wanted_variant(stage) -> str:
    from rescue.models import RescueLeagueConfig

    config = RescueLeagueConfig.objects.filter(league=stage.league).first()
    return "entry" if config and config.subleague == RescueLeagueConfig.Subleague.LINE_ENTRY else ""


def ensure_stage_rules(stage) -> RescueStageRules | None:
    """Link a Rescue run stage to its tournament's copy of the default rule set (copying it from
    the library first if the tournament has none). Idempotent; None for other stage types."""
    if stage.stage_type not in RUN_STAGE_TYPES:
        return None
    link = RescueStageRules.objects.select_related("rule_set").filter(stage=stage).first()
    if link and link.rule_set.league_type == stage.stage_type:
        return link
    if link:  # the stage changed its type: the old league's rules no longer fit
        link.delete()
    variant = wanted_variant(stage)
    # A league keeps one rule set: a new stage takes the one its first stage scores with.
    sibling = (
        RescueStageRules.objects.select_related("rule_set")
        .filter(
            stage__league=stage.league,
            rule_set__league_type=stage.stage_type,
            rule_set__variant=variant,
            rule_set__archived=False,
        )
        .order_by("stage_id")
        .first()
    )
    if sibling:
        copy, label = sibling.rule_set, sibling.tile_label
    else:
        site = library.default_for(stage.stage_type, variant)
        if site is None:
            return None
        tournament = stage.league.tournament
        copy = RescueRuleSet.objects.filter(
            tournament=tournament, source=site, archived=False
        ).first() or library.copy_one(site, tournament)
        label = site.name if stage.stage_type == RESCUE_STAGE_TYPE_LINE else ""
    link, made = RescueStageRules.objects.get_or_create(
        stage=stage, defaults={"rule_set": copy, "tile_label": label}
    )
    if made:  # a new stage (or a new league type): it gets its own copies of the element library
        from rescue.elements import copies

        copies.provision(stage)
        if label:  # and a Line stage its own copies of the tiles labelled with its default's name
            from rescue.maps.tile_library import stage_tiles

            stage_tiles.load(stage, label)
    return link


def stage_saved(sender, instance, created, raw=False, **kwargs):
    """Every Rescue run stage gets its rules when it is made (a stage of another league: none)."""
    if not raw and instance.league_app == RESCUE_APP_LABEL:
        ensure_stage_rules(instance)


def rule_set_for(stage) -> RescueRuleSet:
    """The stage's rule set; :class:`NoRuleSet` when it has none or stores rules this site cannot
    read (an old-format row)."""
    link = RescueStageRules.objects.select_related("rule_set").filter(stage=stage).first()
    if link is None:
        raise NoRuleSet(f"{stage} has no rule set.")
    try:
        model.read(link.rule_set.definition)
    except model.GraphFormatError as error:
        raise NoRuleSet(f"{stage}: {error}") from error
    return link.rule_set


def _scored(run, graph: dict, values: dict, log: dict) -> dict:
    """The fields ``values`` earn ``run`` under ``graph`` (``log``: the judge log to store, with the
    breakdown and what was earned added). A node that cannot score is :class:`RulesCannotScore`."""
    try:
        result = evaluate(graph, values)
    except NodeError as error:
        # Judging must never 500 on a saved rule set: a node that cannot score this run is
        # reported like a stage without usable rules.
        if not isinstance(error.__cause__, (RuleError, type(None))):
            # An engine fault, not a rule the judge or editor can fix: the judge sees the same
            # sentence, the log keeps the traceback.
            logger.exception("Scoring run %s of stage %s failed in a node", run.pk, run.stage.pk)
        raise RulesCannotScore(run.stage, error) from error
    fields = {
        "score": result.score,
        "raw_score": result.raw_score,
        # "earned" is what the rules gave; a later difference with the run's score is a correction
        # made by hand (re-score keeps those).
        "judge_log": {
            **log,
            "breakdown": result.breakdown,
            "earned": {"score": result.score, "time_seconds": result.time_seconds},
        },
    }
    if result.time_seconds is not None:
        fields["time_seconds"] = result.time_seconds
    return fields


def compute(run, payload: dict, graph: dict) -> dict:
    """The fields (score, raw_score, judge_log and, when the rules give one, time) the typed
    ``payload`` of a Simulation run (``score``, ``minutes``, ``seconds``) earns ``run`` under the rule
    ``graph``, which the caller has found usable (:func:`unusable_reason`: checked once, not per
    run). Writes nothing. Line and Maze runs are scored from a judge log
    (:func:`compute_from_inputs`)."""
    values, log = simulation.observe(run.map, payload)
    return _scored(run, graph, inputs_by_binds(graph, values), log)


def compute_v2(
    run, log: dict, graph: dict, layout_raw, *, entry: bool, clock_input: str | None
) -> dict:
    """:func:`score_log` under an already loaded ``graph`` and its stored layout (a layout this site
    cannot read is :class:`RulesCannotScore`)."""
    try:
        layout = layout_model.effective(graph, layout_raw)
    except layout_model.LayoutFormatError as error:
        raise RulesCannotScore(run.stage, error) from error
    return score_log(run, log, graph, layout, entry=entry, clock_input=clock_input)


def score_log(
    run, log: dict, graph: dict, layout: dict, *, entry: bool, clock_input: str | None
) -> dict:
    """The fields a judge log v2 (what the judge entered: :mod:`rescue.judge.log`) earns ``run``
    under ``graph`` and its ``layout`` (what the stage's rule set holds, or rules not saved yet: the
    editor's "Try it"). ``InvalidJudgeLog`` for a log that does not fit the layout or the map.
    Writes nothing. What it needs of the stage is passed in, so a loop over many runs reads it once:
    ``entry`` (:func:`wanted_variant`) and ``clock_input``, the Time input the judge's seconds fill
    (:func:`clock_input_of`)."""
    cleaned = judge_log.clean(log)
    # A question that fills nothing and has no rule beyond *advance* is not in the version's layout
    # (it scores nothing): its answers are kept in the log and left out of the score.
    scoring_controls = {k: v for k, v in cleaned["controls"].items() if k in layout["controls"]}
    values = build_values(
        layout,
        graph,
        _normalized_map(run),
        cleaned["inputs"],
        clock=cleaned["clock"].get("seconds"),
        clock_input=clock_input,
        controls=scoring_controls,
        clock_running=bool(cleaned["clock"].get("started_ms"))
        and cleaned["clock"].get("seconds") is None,
        round_name=run.round.name if run.round_id else "",
        entry=entry,
    )
    return _scored(run, graph, values, {**cleaned, **judge_log.server_part(run.judge_log)})


def compute_from_inputs(run, log: dict) -> dict:
    """:func:`compute_v2` under the stage's current rule version and its frozen layout, which is
    returned as ``rule_version`` next to the fields. Raises :class:`NoRuleSet` /
    :class:`RulesCannotScore` like :func:`score_run`, and ``InvalidJudgeLog`` for a log that does
    not fit the layout or the map."""
    rule_set = rule_set_for(run.stage)
    if reason := unusable_reason(rule_set.definition):
        raise RulesCannotScore(run.stage, reason)
    version = rule_set.current_version()
    fields = compute_v2(
        run,
        log,
        version.definition,
        version.layout,
        entry=wanted_variant(run.stage) == "entry",
        clock_input=clock_input_of(run.stage.pk, version.definition),
    )
    return {**fields, "rule_version": version}


def _normalized_map(run) -> dict | None:
    if run.stage.stage_type in (RESCUE_STAGE_TYPE_LINE, RESCUE_STAGE_TYPE_MAZE):
        return map_model.load(run.map)
    return None


def score_run(run, payload: dict) -> dict:
    """The fields to store for ``run`` under its stage's rule set, plus the ``rule_version``: a judge
    log v2 is scored from its entries (:func:`compute_from_inputs`), a Simulation run's typed score
    by :func:`compute`. Raises :class:`NoRuleSet` for a stage without rules; writes nothing but the
    rule version."""
    if judge_log.is_v2(payload):
        return compute_from_inputs(run, payload)
    rule_set = rule_set_for(run.stage)
    if reason := unusable_reason(rule_set.definition):  # before a version is written for it
        raise RulesCannotScore(run.stage, reason)
    version = rule_set.current_version()
    return {**compute(run, payload, version.definition), "rule_version": version}


def stored_payload(run) -> dict | None:
    """The payload to score ``run`` again: its judge log v2, a Simulation run's typed score; None
    when it was not scored from a judge log (typed by hand, imported, or judged on a retired page)."""
    log = run.judge_log or {}
    if judge_log.is_v2(log):
        return log
    if log.get("manual_entry"):
        return {k: log[k] for k in ("score", "minutes", "seconds")}
    return None


def copy_rescue_stage_rules(pairs) -> None:
    """Give each stage of every ``target`` league of ``pairs`` (``(source league, target league)``)
    a copy of its same-named twin's rule set in the source league (edits included, ``source`` still
    the library row), in place of the default the new stage was just given. A rule set several
    stages share (even across leagues: Maze and Maze Entry) is copied once per target tournament."""
    twins = []
    for source_league, target_league in pairs:
        links = RescueStageRules.objects.filter(stage__league=source_league).select_related(
            "rule_set", "stage"
        )
        for link in links:
            twin = target_league.stages.filter(name=link.stage.name).first()
            if twin is not None:
                twins.append((link, twin, target_league.tournament))
    # First drop every default the new stages were given, so no copy meets a name still taken.
    for _link, twin, _tournament in twins:
        default = RescueStageRules.objects.filter(stage=twin).select_related("rule_set").first()
        if default is not None:
            default.delete()
            if not default.rule_set.stage_links.exists():
                default.rule_set.delete()
    copies: dict[tuple[int, int], RescueRuleSet] = {}
    for link, twin, tournament in twins:
        source = link.rule_set
        key = (source.pk, tournament.pk)
        if key not in copies:
            copy = library.copy_one(source, tournament, link=False)
            copy.source = source.source
            copy.save(update_fields=["source"])
            copies[key] = copy
        RescueStageRules.objects.create(
            stage=twin, rule_set=copies[key], tile_label=link.tile_label
        )
        if (
            twin.stage_type == RESCUE_STAGE_TYPE_LINE
        ):  # the stage's tiles come along, edits included
            from rescue.maps.tile_library import stage_tiles

            stage_tiles.copy_stage(link.stage, twin)
        if twin.stage_type != RESCUE_STAGE_TYPE_SIMULATION:  # and its judge screen
            from rescue.judge import screen

            screen.copy_stage(link.stage, twin)
