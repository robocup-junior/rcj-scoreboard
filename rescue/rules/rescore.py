"""Scoring a stage's runs again.

Nothing re-scores by itself: editing or switching a rule set leaves stored scores alone. The
Rules card offers two ways in, both ending on the same confirm page and the same :func:`apply`:

- "Re-score with the current rules": the runs scored with other rules than the current ones. A
  run with no judge log (imported, or typed in by hand), a signed or no show run, and a run
  whose score or time was corrected by hand after judging are listed and left as they are.
- "Re-score judged runs" (on purpose, to correct a rules mistake): every judged run of the stage,
  or the runs ticked on the Runs page, whatever rule version they were scored with. The host may
  include signed runs and runs corrected by hand. A no show run and a run with no judge log are
  still listed and left as they are.

Applying needs a reason. Each re-scored run gets an audit entry (the reason travels as the
entry's ``reason`` marker, the old and new score are the entry's changes) and an entry in its
judge log's ``rescored`` list; a signed run keeps its signatures and shows "Re-scored after
signing"."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from django.db import transaction
from django.db.models import F
from django.utils import timezone

from core.activity.audit import audit_context
from core.people.seats import user_names
from rescue.judge import log as judge_log
from rescue.models import RescueRun
from rescue.rules.models import RescueStageRules, version_hash
from rescue.rules.service import (
    NoRuleSet,
    RulesCannotScore,
    compute,
    compute_v2,
    rule_set_for,
    stored_payload,
    unusable_reason,
    wanted_variant,
)
from rescue.run_writes import InvalidJudgeLog

#: The longest reason a host may give for re-scoring.
REASON_MAX = 500


@dataclass
class Row:
    run: RescueRun
    new: dict | None  # the fields to store; None when the run cannot be re-scored
    why: str = ""  # why it cannot be
    stale: bool = False  # scored with other rules than the current ones

    @property
    def changed(self) -> bool:
        return self.new is not None and (
            self.new["score"] != self.run.score
            or self.new["raw_score"] != self.run.raw_score
            or self.new.get("time_seconds", self.run.time_seconds) != self.run.time_seconds
        )

    @property
    def writable(self) -> bool:
        """Whether applying writes this run: it can be re-scored and its result or the rules it
        was scored with change (a run on the current rules that scores the same is left alone)."""
        return self.new is not None and (self.stale or self.changed)


def _runs(stage):
    runs = RescueRun.objects.filter(stage=stage).select_related(
        "team", "map", "rule_version", "stage__league"
    )
    return runs.exclude(status__in=RescueRun.UNPLAYED_STATUSES).order_by("start_time", "id")


def stale_count(stage) -> int:
    """How many of the stage's runs "Re-score with the current rules" would change: scored with
    other rules than the current ones and free to re-score (not signed or no show, and not
    corrected by hand)."""
    return sum(1 for row in plan(stage) if row.new is not None and row.run.rule_version_id)


def older_counts(stage) -> int:
    """How many scored runs were scored with other rules than the current ones, whether or not
    re-scoring can change them (no scoring is done: versions are compared by hash)."""
    rule_set = rule_set_for(stage)
    current = version_hash(rule_set.definition, rule_set.layout)
    runs = _runs(stage).exclude(rule_version=None)
    return sum(1 for run in runs if run.rule_version.content_hash != current)


@dataclass(frozen=True)
class OldRules:
    """The runs of a stage that were scored with other rules than the current ones."""

    current: str  # the content hash of the current rules
    count: int


def old_rules(stage_ids) -> dict[int, OldRules]:
    """``{stage id: OldRules}`` of the stages with a run that "Re-score with the current rules"
    would score again. For the to-do list: two queries and no scoring, as versions are compared by
    hash. So it counts a run whose judge log no longer fits its map, which :func:`plan` lists as
    kept."""
    scored = defaultdict(list)
    for run in (
        RescueRun.objects.filter(stage_id__in=stage_ids, rule_version__isnull=False)
        .filter(status__in=(RescueRun.Status.RUNNING, RescueRun.Status.SCORED))
        .annotate(used=F("rule_version__content_hash"), earned=F("judge_log__earned"))
        .only("stage_id", "score", "time_seconds")
    ):
        if not _corrected(run, run.earned):
            scored[run.stage_id].append(run.used)
    found = {}
    links = RescueStageRules.objects.filter(stage_id__in=scored).select_related("rule_set")
    for link in links:
        rules = link.rule_set
        current = version_hash(rules.definition, rules.layout)
        count = sum(used != current for used in scored[link.stage_id])
        if count and not unusable_reason(rules.definition):
            found[link.stage_id] = OldRules(current, count)
    return found


def _corrected_by_hand(run) -> bool:
    """Whether the run's score or time is not what the rules gave it when it was scored (the judge
    log keeps that as ``earned``): somebody set it in the run form afterwards."""
    return _corrected(run, (run.judge_log or {}).get("earned"))


def _corrected(run, earned) -> bool:
    if not earned:
        return False
    return earned["score"] != run.score or (
        earned["time_seconds"] is not None and earned["time_seconds"] != run.time_seconds
    )


def plan(stage, *, run_ids=None, judged=False, include_signed=False, maps=None) -> list[Row]:
    """What re-scoring would do, per run that is listed.

    Default: the runs scored with other rules than the current ones, plus those that cannot be
    re-scored. ``judged`` (re-score on purpose) or ``run_ids`` (only those runs of the stage; the
    ones ticked on the Runs page) list every judged run whatever rules it was scored with.
    ``include_signed`` also re-scores signed runs and runs corrected by hand (the new score
    replaces the corrected one); no show runs and runs with no judge log are never re-scored.

    ``maps`` is the seam for the map's types: ``{map id: the map to score that map's runs
    against}``, default the map as stored (``run.map``). The "Update this map's types too" step of
    a locked map passes the map with its types brought up to date here, and again to
    :func:`apply`; nothing else needs to change."""
    on_purpose = judged or run_ids is not None
    rule_set = rule_set_for(stage)
    current = version_hash(rule_set.definition, rule_set.layout)
    unusable = unusable_reason(rule_set.definition)
    is_entry = wanted_variant(stage) == "entry"
    runs = _runs(stage)
    if run_ids is not None:
        runs = runs.filter(pk__in=run_ids)
    rows = []
    for run in runs:
        if run.status == RescueRun.Status.NO_SHOW:
            if on_purpose:
                rows.append(Row(run, None, "No show: kept"))
            continue
        log = run.judge_log or {}
        v2 = judge_log.is_v2(log)
        payload = log if v2 else stored_payload(run)
        if payload is None:
            if run.score or run.time_seconds:
                rows.append(Row(run, None, "No judge log: scored by hand or imported"))
            continue
        stale = not (run.rule_version_id and run.rule_version.content_hash == current)
        if not stale and not on_purpose:
            continue
        if run.status == RescueRun.Status.SIGNED and not include_signed:
            rows.append(Row(run, None, "Signed: kept unless signed runs are included"))
            continue
        if not include_signed and _corrected_by_hand(run):
            rows.append(Row(run, None, "Score corrected by hand: kept"))
            continue
        if unusable:
            rows.append(Row(run, None, f"The rules cannot score this run: {unusable}"))
            continue
        if maps and run.map_id in maps:
            run.map = maps[run.map_id]
        try:
            new = (
                compute_v2(run, log, rule_set.definition, rule_set.layout, entry=is_entry)
                if v2
                else compute(run, payload, rule_set.definition, stored=True)
            )
        except InvalidJudgeLog:
            rows.append(Row(run, None, "Its judge log no longer fits the map"))
        except RulesCannotScore as error:
            rows.append(Row(run, None, f"The rules cannot score this run: {error.reason}"))
        except NoRuleSet:
            rows.append(Row(run, None, "The rules cannot score this run"))
        else:
            new.pop("rule_version", None)  # :func:`apply` stores the current version
            rows.append(Row(run, new, stale=stale))
    return rows


def _result(run) -> dict:
    return {
        "score": run.score,
        "raw_score": run.raw_score,
        "time_seconds": run.time_seconds,
    }


def apply(stage, *, user, reason, **options) -> int:
    """Re-score the runs :func:`plan` (called with ``options``) lists as writable, under the
    current rule version. Each gets an audit entry written by the save (``user`` is the actor,
    ``reason`` the entry's marker, the old and new score its changes) and a ``rescored`` entry
    in its judge log: who, when, why, old and new result, the rule version number and whether the
    run was signed. Returns how many were written."""
    with transaction.atomic():
        rows = [r for r in plan(stage, **options) if r.writable]
        if not rows:
            return 0
        version = rule_set_for(stage).current_version()
        by = {"id": user.pk, "name": user_names(stage.league.tournament, [user.pk])[user.pk]}
        at = timezone.now().isoformat()
        with audit_context(actor=user, additional_data={"reason": reason}):
            for row in rows:
                run = row.run
                entry = {
                    "at": at,
                    "by": by,
                    "reason": reason,
                    "old": _result(run),
                    "rule_version": version.number,
                    "after_signing": run.status == RescueRun.Status.SIGNED,
                }
                before = (run.judge_log or {}).get("rescored", [])
                for name, value in row.new.items():
                    setattr(run, name, value)
                run.rule_version = version
                run.judge_log["rescored"] = [*before, {**entry, "new": _result(run)}]
                run.save(update_fields=[*row.new, "rule_version"])
    return len(rows)


def after_signing(run) -> dict | None:
    """The last "re-scored after signing" entry of a signed run's judge log (None: not re-scored
    since it was signed)."""
    if run.status != RescueRun.Status.SIGNED:
        return None
    entries = (run.judge_log or {}).get("rescored", [])
    return next((e for e in reversed(entries) if e.get("after_signing")), None)
