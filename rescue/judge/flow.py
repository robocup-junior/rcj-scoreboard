"""What the judge pages write to a run, one step at a time (spec D13, D114, D115, D117): the draft,
Advance, the captain's signature taken back and Submit. Every function takes the run **already
locked** (``run_writes.lock_run_for_judging(..., submitted_locks=True)``), checks what only the
locked run can tell and raises :class:`JudgeError` with a plain sentence for a refusal."""

from __future__ import annotations

import copy
import time

from auditlog.context import disable_auditlog
from django.db import transaction
from django.utils import timezone

from core.people.seats import user_names
from inspection.rules import block_message
from rescue.inspection_gate import KIND
from rescue.judge import log as judge_log
from rescue.judge import points, signing
from rescue.judge.models import RunSignature
from rescue.judge.values import entered, fitting
from rescue.maps import model as map_model
from rescue.models import RescueRun
from rescue.rules.service import compute_from_inputs, rule_set_for, wanted_variant
from rescue.run_writes import generation, judge_locked, lock_run

#: What the browser's log never carries but a stored one may: the scorer's output and the
#: re-scores, and the server's own sections (``log.SERVER_SECTIONS``).
KEPT = ("breakdown", "earned", "rescored", *judge_log.SERVER_SECTIONS)
MOVED = (
    "Another tablet or tab has saved entries for this run. Reload to carry on from the saved copy."
)
#: What changes a score: a correction to any of these stops once the captain has signed.
SCORED_SECTIONS = ("inputs", "controls", "clock")
START_CHECKS = {"name": "team name", "team": "team photo", "robot": "robot photo"}
OPEN = (RescueRun.Status.PENDING, RescueRun.Status.RUNNING)
#: A finished run the committee may hand back to the judge (what Submit or an older judge page left).
REOPENABLE = (RescueRun.Status.SIGNED, RescueRun.Status.SCORED)


class JudgeError(Exception):
    """A refusal: ``code`` is what the page reads, ``message`` a plain sentence."""

    def __init__(self, code: str, message: str, status: int = 409):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def blank() -> dict:
    return {
        "v": judge_log.VERSION,
        "start": {},
        "clock": {},
        "inputs": {},
        "controls": {},
        "events": [],
    }


def current(run) -> dict:
    """The run's stored log as a v2 log (a copy): the stored one, or a blank one that keeps what a
    scored run's old-format log left of the scorer's output."""
    log = run.judge_log
    if judge_log.is_v2(log):
        return {**blank(), **copy.deepcopy(log)}
    kept = {key: log[key] for key in KEPT if isinstance(log, dict) and key in log}
    return {**blank(), **copy.deepcopy(kept)}


def last_seq(log: dict) -> int:
    """The highest event number of ``log`` (0 for none)."""
    numbers = [
        e["seq"]
        for e in log.get("events") or ()
        if isinstance(e, dict) and isinstance(e.get("seq"), int) and not isinstance(e["seq"], bool)
    ]
    return max(numbers, default=0)


def changes_scores(old: dict, new: dict) -> bool:
    return any(old.get(key) != new.get(key) for key in SCORED_SECTIONS)


def hand_scored(run, log: dict, flow_inputs) -> bool:
    """A Scored run the judge entered nothing for, neither stored nor in ``log`` (staff typed the
    score, or an older judge page left it): the stored result stands, on Review and on Submit."""
    stored = current(run)
    # Reopen makes a hand-scored run Running; it stands until the judge enters something.
    scored = run.status == RescueRun.Status.SCORED or (
        run.status == RescueRun.Status.RUNNING and stored.get("hand_scored")
    )
    return bool(scored) and not any(_has_entries(side, flow_inputs) for side in (stored, log))


def typed_score(run, flow_inputs) -> bool:
    """A finished run the judge never submitted nor entered anything for: its score was typed, so
    it is marked ``hand_scored`` when it goes back to Running."""
    log = current(run)
    return "submitted" not in log and not _has_entries(log, flow_inputs)


def _has_entries(side: dict, flow_inputs) -> bool:
    """Whether the judge entered anything in the log ``side``: what an Undo leaves (empty
    containers) is nothing; No is an answer."""
    return bool(
        any(entered(v) for k, v in side["inputs"].items() if k not in flow_inputs)
        or any(a is not None for rows in side["controls"].values() for a in rows.values())
        or side["clock"]
    )


def _captain_signed(run) -> bool:
    return RunSignature.objects.filter(run=run, role=RunSignature.Role.CAPTAIN).exists()


def _write(run, log: dict, *fields: str, quiet: bool = False) -> None:
    run.judge_log = log
    if quiet:  # a draft is one write per tap: the Activity page keeps the steps, not every tap
        with disable_auditlog():
            run.save_judge_draft()
    else:
        run.save(update_fields=["judge_log", *fields])


def _with_flow_inputs(run, old: dict, new: dict, flow_inputs) -> dict:
    """``new`` (a cleaned browser log) with ``start.advanced`` and what Advance counted (Showed up)
    as the server has them: a tablet that never saw Advance keeps them, and they are no change to
    the scores for the captain's signature."""
    # A run staff scored without Advance (a Scored run has no mark) counts as advanced.
    advanced = old["start"].get("advanced", run.status == RescueRun.Status.SCORED)
    start = {k: v for k, v in new["start"].items() if k != "advanced"}
    inputs = new["inputs"]
    if advanced:
        start["advanced"] = True
        inputs = {**inputs, **dict.fromkeys(flow_inputs, True)}
    return {**new, "start": start, "inputs": inputs}


def flow_log(run, raw, flow_inputs=()) -> dict:
    """The browser's log ``raw`` as the server would score it: cleaned, with what Advance counted."""
    return _with_flow_inputs(run, current(run), judge_log.clean(raw), flow_inputs)


def require_generation(run, sent: dict) -> None:
    """Refuse a page whose entries (``sent``) are from before the run was last wiped."""
    mine = sent.get("generation") if isinstance(sent, dict) else None
    current_one = generation(run.judge_log)
    if (mine if isinstance(mine, int) else 0) < current_one:
        raise JudgeError(
            "reset",
            "Staff reset this run or changed its team, so nothing from this page was saved. "
            "Reload to start from the run as it is now.",
        )


def require_latest(run, sent: dict) -> None:
    """Refuse a page that does not know the newest stored event (``sent["last"]``): another tablet
    or the server wrote since."""
    events = current(run)["events"]
    if events and events[-1] != sent.get("last"):
        raise JudgeError("moved", MOVED)


def seen_by_captain(run, body: dict, flow_inputs) -> dict:
    """The score and time to keep with the captain's signature, calculated now (under the caller's
    row lock) from the stored draft; refused unless they are what the captain's screen showed."""
    log = current(run)
    if hand_scored(run, log, flow_inputs):
        shown = stored = {"score": run.score, "time_seconds": run.time_seconds}
    else:
        fields = compute_from_inputs(run, log)
        shown = {"score": fields["score"], "time_seconds": fields.get("time_seconds")}
        # rules that give no time leave the run's
        stored = {**shown, "time_seconds": fields.get("time_seconds", run.time_seconds)}
    if any(name not in body or body[name] != value for name, value in shown.items()):
        raise JudgeError(
            "score_changed", "The score or time was changed. Check the new one, then sign."
        )
    return stored


def save_draft(run, raw, flow_inputs=()) -> int:
    """Store the browser's log (``raw``) as the run's draft and return the stored event number.

    Only the browser's sections are taken (``log.clean``); the server's stay as they were, and
    ``start.advanced`` is the server's too. Refused (``moved``) when the stored log holds events
    the sent one does not (another tablet or tab wrote), and (``not_started``) when entries arrive
    for a run that is Not started (staff reset it under an open page); once the captain has signed, a change to the
    entries, controls or clock is refused (``captain_signed``)."""
    new = judge_log.clean(raw)
    require_generation(run, raw)
    old = current(run)
    # The page only ever appends events, so the stored ones are the start of any newer log.
    if new["events"][: len(old["events"])] != old["events"]:
        raise JudgeError("moved", MOVED)
    if run.status == RescueRun.Status.PENDING and (
        new["inputs"] or new["controls"] or new["clock"].get("seconds") is not None
    ):
        raise JudgeError(
            "not_started",
            "This run is set to Not started, so these entries were not saved. Go to the Start page.",
        )
    new = _with_flow_inputs(run, old, new, flow_inputs)
    if changes_scores(old, new) and _captain_signed(run) and not hand_scored(run, new, flow_inputs):
        raise JudgeError(
            "captain_signed",
            "The captain has signed, so the scores cannot change. Remove the captain's signature first.",
        )
    merged = {**old, **new}
    if merged != run.judge_log:
        _write(run, merged, quiet=True)
    return last_seq(merged)


def require_map(run) -> None:
    if run.map_id is None:
        raise JudgeError("no_map", "This run has no map yet, so it cannot be scored.")


def require_started(run) -> None:
    if run.status not in (RescueRun.Status.RUNNING, RescueRun.Status.SCORED):
        raise JudgeError("not_started", "Start the run first: the team must be marked as here.")


def require_time(run, log: dict) -> None:
    """Refuse when the rules read the run time (a Time input the clock fills) and ``log``'s clock
    has no recorded end."""
    from rescue.judge import screen
    from rescue.rules.service import NoRuleSet

    try:
        targets = screen.targets_for(run.stage)
    except NoRuleSet:
        return
    reads_clock = any(
        node["type"] == "time" and targets.inputs.get(ident, {}).get("enter") == "clock"
        for ident, node in targets.nodes.items()
    )
    if reads_clock and (log.get("clock") or {}).get("seconds") is None:
        raise JudgeError("no_time", "Record the run time first: press End of run.")


def advance(run, flow_inputs: list[str], removed_checks: set[str] = frozenset()) -> None:
    """The team is here: the run is Running, counts as showed up (every ``flow_inputs`` is yes) and
    the start page is done. Refused while a start check is not correct or the inspection gate
    blocks (no override, for anyone)."""
    if run.status not in OPEN:
        raise JudgeError("locked", "This run is over and can no longer be started.")
    log = current(run)
    checks = log["start"].get("checks")
    wrong = [
        label
        for key, label in START_CHECKS.items()
        if key not in removed_checks and (checks or {}).get(key, "ok") != "ok"
    ]
    if wrong:
        raise JudgeError(
            "check",
            f"Not correct yet: {', '.join(wrong)}. Get it corrected, then check again.",
        )
    if blocks := [b for b in KIND.block(run) if b.blocked]:
        raise JudgeError("inspection", f"Inspection: {block_message(blocks)}")
    log["start"]["advanced"] = True
    log["inputs"] = {**log["inputs"], **dict.fromkeys(flow_inputs, True)}
    if log != run.judge_log or run.status != RescueRun.Status.RUNNING:
        run.status = RescueRun.Status.RUNNING
        _write(run, log, "status")


def unsign_captain(run, user) -> dict:
    """Take the captain's signature back so the judge can correct (logged as an event); returns the
    stored log, which the page adopts so its next draft keeps the event."""
    row = RunSignature.objects.filter(run=run, role=RunSignature.Role.CAPTAIN).first()
    if row is None:
        raise JudgeError("not_signed", "The captain has not signed this run.")
    RunSignature.withdraw(
        run,
        "The captain's signature was removed so the judge could correct",
        user,
        role=RunSignature.Role.CAPTAIN,
    )
    log = current(run)
    server_event(log, "Captain's signature removed")
    _write(run, log)
    return log


def server_event(log: dict, label: str) -> None:
    """A step the server took: a tablet's own copy, now behind, gives way to the stored log."""
    log["events"].append(
        {"seq": last_seq(log) + 1, "at": int(time.time() * 1000), "label": label, "server": True}
    )


def _unfit(run) -> tuple[dict, list] | None:
    """:func:`rescue.judge.values.fitting` for ``run``'s draft; None when all of it still fits."""
    log = run.judge_log
    if judge_locked(run) or not judge_log.is_v2(log) or not log.get("inputs"):
        return None
    rule_set = rule_set_for(run.stage)
    kept, gone = fitting(
        rule_set.effective_layout(),
        rule_set.definition,
        map_model.load(run.map),
        log["inputs"],
        entry=wanted_variant(run.stage) == "entry",
    )
    return None if kept == log["inputs"] else (kept, gone)


def drop_unfit(stage, run) -> tuple[RescueRun, list]:
    """Before a judge page is drawn: drop the draft's entries that the run's map or rules no longer
    have (every score of such a draft would be refused), with the captain's signature, which was
    for them. Returns the run as it now is and the names of what was dropped."""
    if stage.league.tournament.is_archived or _unfit(run) is None:
        return run, []
    with transaction.atomic():
        run = lock_run(stage, run.pk)
        if (found := _unfit(run)) is None:
            return run, []
        kept, gone = found
        log = current(run)
        log["inputs"] = kept
        server_event(log, f"Entries dropped after a map or rules change: {', '.join(gone)}")
        RunSignature.withdraw(
            run,
            "Entries were dropped after a map or rules change",
            role=RunSignature.Role.CAPTAIN,
        )
        _write(run, log)
    return run, gone


def result_of(run, log: dict) -> dict:
    return {
        "score": run.score,
        "raw_score": run.raw_score,
        "time_seconds": run.time_seconds,
        # ticked in the rule set as it is now, not in the version the run was scored with
        "breakdown": points.rows(run.rule_version.rule_set.definition, log.get("breakdown", []))
        if run.rule_version_id
        else [],
    }


def submit(run, raw, user, flow_inputs=()) -> dict:
    """Score ``raw`` (the browser's final log) with the stage's rules, store the result with the
    server's ``submitted`` mark and lock the run: Signed when the captain signed (agreeing or
    not: a disagreement is *Disputed*), Scored when the captain could not. Returns the result."""
    require_map(run)
    require_started(run)
    signed = signing.rows(run)
    if signed[RunSignature.Role.JUDGE] is None:
        raise JudgeError("signatures_missing", "The judge has not signed yet.")
    captain = signed[RunSignature.Role.CAPTAIN]
    if captain is None:
        raise JudgeError("signatures_missing", "The captain has not answered or signed yet.")
    old = current(run)
    cleaned = _with_flow_inputs(run, old, judge_log.clean(raw), flow_inputs)
    require_generation(run, raw)
    fields = {}
    if hand_scored(run, cleaned, flow_inputs):  # score, time and rules version stay as they are
        log = {**old, **cleaned, "hand_scored": True}
    else:
        require_time(run, cleaned)
        if changes_scores(old, cleaned):
            raise JudgeError(
                "captain_signed",
                "The scores changed after the captain signed. Remove the captain's signature, "
                "correct, and ask the captain to sign again.",
            )
        fields = compute_from_inputs(run, cleaned)
        log = fields.pop("judge_log")
        log.pop("hand_scored", None)
        if "rescored" in old:
            log["rescored"] = old["rescored"]
    log["submitted"] = {
        "by": {"id": user.pk, "name": user_names(run.stage.league.tournament, [user.pk])[user.pk]},
        "at": timezone.now().isoformat(),
    }
    for name, value in fields.items():
        setattr(run, name, value)
    result = (fields.get("score", run.score), fields.get("time_seconds", run.time_seconds))
    if (captain.score, captain.time_seconds) != result:
        raise JudgeError(
            "score_changed",
            "The captain signed another score or time (the rules changed since). Remove the "
            "captain's signature and ask the captain to sign again.",
        )
    run.status = RescueRun.Status.SCORED if captain.cannot_sign_reason else RescueRun.Status.SIGNED
    run.judge_log = log
    run.save(update_fields=[*fields, "status", "judge_log"])
    return result_of(run, log)
