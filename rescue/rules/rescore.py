"""Scoring a stage's runs again with the stage's current rules.

Nothing re-scores by itself: editing or switching a rule set leaves stored scores alone. The
Rules card offers "Re-score with the current rules"; its confirm page lists old and new score per
run, and posting it applies them. A run that has no judge log (imported, or typed in by hand) or
is signed or no show, or whose score or time was corrected by hand after judging, is
listed and left as it is."""

from __future__ import annotations

from dataclasses import dataclass

from rescue.models import RescueRun
from rescue.rules.models import version_hash
from rescue.rules.service import (
    NoRuleSet,
    RulesCannotScore,
    compute,
    rule_set_for,
    stored_payload,
    unusable_reason,
)
from rescue.run_writes import LOCKED_JUDGE_RUN_STATUSES, InvalidJudgeLog


@dataclass
class Row:
    run: RescueRun
    new: dict | None  # the fields to store; None when the run cannot be re-scored
    why: str = ""  # why it cannot be

    @property
    def changed(self) -> bool:
        return self.new is not None and (
            self.new["score"] != self.run.score or self.new["raw_score"] != self.run.raw_score
        )


def _runs(stage):
    runs = RescueRun.objects.filter(stage=stage).select_related("team", "map", "rule_version")
    return runs.exclude(status__in=RescueRun.UNPLAYED_STATUSES).order_by("start_time", "id")


def stale_count(stage) -> int:
    """How many of the stage's runs re-scoring would change: scored with other rules than the
    current ones and free to re-score (not signed or no show, and not corrected by hand)."""
    return sum(1 for row in plan(stage) if row.new is not None and row.run.rule_version_id)


def older_counts(stage) -> int:
    """How many scored runs were scored with other rules than the current ones, whether or not
    re-scoring can change them (no scoring is done: versions are compared by hash)."""
    rule_set = rule_set_for(stage)
    current = version_hash(rule_set.definition, rule_set.layout)
    runs = _runs(stage).exclude(rule_version=None)
    return sum(1 for run in runs if run.rule_version.content_hash != current)


def _corrected_by_hand(run) -> bool:
    """Whether the run's score or time is not what the rules gave it when it was scored (the judge
    log keeps that as ``earned``): somebody set it in the run form afterwards."""
    earned = (run.judge_log or {}).get("earned")
    if not earned:
        return False
    return earned["score"] != run.score or (
        earned["time_seconds"] is not None and earned["time_seconds"] != run.time_seconds
    )


def plan(stage) -> list[Row]:
    """What re-scoring would do, per run that was scored with other rules or cannot be re-scored."""
    rule_set = rule_set_for(stage)
    current = version_hash(rule_set.definition, rule_set.layout)
    reason = unusable_reason(rule_set.definition)
    rows = []
    for run in _runs(stage):
        payload = stored_payload(run)
        if payload is None:
            if run.score or run.time_seconds:
                rows.append(Row(run, None, "No judge log: scored by hand or imported"))
            continue
        if run.rule_version_id and run.rule_version.content_hash == current:
            continue
        if run.status in LOCKED_JUDGE_RUN_STATUSES:
            rows.append(Row(run, None, "Locked: signed or no show"))
            continue
        if _corrected_by_hand(run):
            rows.append(Row(run, None, "Score corrected by hand: kept"))
            continue
        if reason:
            rows.append(Row(run, None, f"The rules cannot score this run: {reason}"))
            continue
        try:
            rows.append(Row(run, compute(run, payload, rule_set.definition)))
        except InvalidJudgeLog:
            rows.append(Row(run, None, "Its judge log no longer fits the map"))
        except RulesCannotScore as error:
            rows.append(Row(run, None, f"The rules cannot score this run: {error.reason}"))
        except NoRuleSet:
            rows.append(Row(run, None, "The rules cannot score this run"))
    return rows


def apply(stage) -> int:
    """Re-score the runs :func:`plan` lists as changeable, under the current version. Returns how
    many were written."""
    rows = [r for r in plan(stage) if r.new is not None]
    if not rows:
        return 0
    version = rule_set_for(stage).current_version()
    for row in rows:
        run = row.run
        for name, value in row.new.items():
            setattr(run, name, value)
        run.rule_version = version
        run.save(update_fields=[*row.new, "rule_version"])
    return len(rows)
