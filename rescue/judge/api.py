"""What the judge pages save and ask for, as JSON (spec D117): the draft (PUT, idempotent by event
number), the server's score (preview), Advance, No show, the signatures and Submit.

Every answer is ``{"ok": true, …}`` or ``{"error": code, "message": plain sentence}`` with a 4xx
status. Writes run under the run's row lock (and the tournament's, which refuses an archived one)."""

from __future__ import annotations

import json

from django.http import JsonResponse
from django.utils import timezone
from django.views.generic import View

from core.archive import locks_tournament
from rescue.judge import bundle, flow, layouts, points, screen, signing
from rescue.judge.access import JudgeRunAccess
from rescue.judge.run_part import route, schedule_url
from rescue.models import RescueRun
from rescue.rules.service import NoRuleSet, RulesCannotScore, compute_from_inputs
from rescue.run_writes import (
    InvalidJudgeLog,
    JudgeRunLocked,
    lock_run_for_judging,
    set_no_show,
)

BODY_MAX = 600_000


def _no_constant(name):
    raise ValueError(name)


class JudgeJsonView(JudgeRunAccess, View):
    """Parses a strict JSON body, locks the run and turns refusals into JSON errors."""

    def dispatch(self, request, *args, **kwargs):
        try:
            return super().dispatch(request, *args, **kwargs)
        except flow.JudgeError as error:
            return self.fail(error.code, error.message, error.status)
        except JudgeRunLocked:
            return self.fail("locked", "This run is locked and can no longer be changed.", 409)
        except InvalidJudgeLog:
            message = "The entries do not fit this run and its rules. Reload the page."
            return self.fail("invalid_log", message, 400)
        except signing.InvalidSignature as error:
            return self.fail(error.code, error.message, 400)
        except RulesCannotScore as error:
            return self.fail(
                "cannot_score", f"The rules cannot score this run: {error.reason}.", 409
            )
        except NoRuleSet:
            return self.fail(
                "no_rules",
                "This stage has no scoring rules yet. Choose them on the stage page.",
                409,
            )

    @staticmethod
    def fail(code: str, message: str, status: int):
        return JsonResponse({"error": code, "message": message}, status=status)

    def body(self) -> dict:
        """The request's JSON object; anything else (not JSON, NaN, not an object, too big) is a 400."""
        raw = self.request.body
        if len(raw) > BODY_MAX:
            raise flow.JudgeError("too_big", "That is too much data to save.", 413)
        try:
            data = json.loads(raw or b"{}", parse_constant=_no_constant)
        except ValueError, RecursionError:
            data = None
        if not isinstance(data, dict):
            raise flow.JudgeError("invalid", "The request was not a JSON object.", 400)
        return data

    def locked_run(self, *, submitted_locks=True):
        """The run, row-locked and fresh, refused when it is locked."""
        return lock_run_for_judging(
            self.judge_stage, self.kwargs["run_pk"], submitted_locks=submitted_locks
        )

    def ok(self, **extra):
        return JsonResponse({"ok": True, **extra})

    def url(self, run, name: str) -> str:
        return route(self.judge_stage, run, name)


class JudgeDraftView(JudgeJsonView):
    """``PUT`` the whole log v2: ``{"ok": true, "saved_at": iso, "seq": n}``."""

    @locks_tournament
    def put(self, request, *args, **kwargs):
        run = self.locked_run()
        seq = flow.save_draft(run, self.body(), bundle.flow_inputs(self.judge_stage))
        return self.ok(saved_at=timezone.now().isoformat(), seq=seq)


class JudgePreviewView(JudgeJsonView):
    """``POST {log}``: the server's score of that log, 0 while the run is not started; nothing is
    stored. ``stored`` (a Scored run whose stored score differs): what Submit would replace."""

    def post(self, request, *args, **kwargs):
        run = self.run
        flow.require_map(run)
        raw = self.body().get("log")
        flow_inputs = bundle.flow_inputs(self.judge_stage)
        log = flow.flow_log(run, raw, flow_inputs)
        if flow.hand_scored(run, log, flow_inputs):
            return self.ok(**flow.result_of(run, flow.current(run)))
        fields = compute_from_inputs(run, log)
        if run.status == RescueRun.Status.PENDING:  # nothing scores before the judge's Advance
            return self.ok(score=0, raw_score=0, time_seconds=None, breakdown=[])
        kept = run.status == RescueRun.Status.SCORED or flow.current(run).get("hand_scored")
        replaced = kept and fields["score"] != run.score
        return self.ok(
            **({"stored": run.score} if replaced else {}),
            score=fields["score"],
            raw_score=fields["raw_score"],
            time_seconds=fields.get("time_seconds"),
            breakdown=points.rows(
                fields["rule_version"].rule_set.definition, fields["judge_log"]["breakdown"]
            ),
        )


class JudgeAdvanceView(JudgeJsonView):
    """``POST``: the team is here; Running, counted as showed up; ``next`` is the Scoring page."""

    @locks_tournament
    def post(self, request, *args, **kwargs):
        run = self.locked_run()
        flow.require_generation(run, self.body())  # an old page's start checks were another team's
        flow.require_map(run)
        stage = self.judge_stage
        drawn = screen.resolved(
            screen.for_stage(stage), screen.targets_for(stage)
        )  # as the page is
        flow.advance(run, bundle.flow_inputs(stage), layouts.removed_checks(drawn["layouts"]))
        return self.ok(next=self.url(run, "scoring"))


class JudgeNoShowView(JudgeJsonView):
    """``POST``: the team did not come (the judge confirmed): the run takes the whole run time, scores
    0 and is locked. Any time before the run is submitted."""

    @locks_tournament
    def post(self, request, *args, **kwargs):
        run = self.locked_run()
        if run.status not in flow.OPEN:
            raise flow.JudgeError("locked", "This run has been scored, so it is not a no show.")
        body = self.body()
        flow.require_generation(run, body)
        flow.require_latest(run, body)  # a No show wipes the log
        set_no_show(run)
        return self.ok(next=schedule_url(self.tournament))


class JudgeSignView(JudgeJsonView):
    """``POST {role, name, image, agrees, comment, cannot_sign_reason}``: sign as the judge or the
    captain. The answer holds both signatures."""

    @locks_tournament
    def post(self, request, *args, **kwargs):
        run = self.locked_run()  # the URL's ids are refused before the body is read
        body = self.body()
        flow.require_generation(run, body)
        flow.require_latest(run, body)  # another tablet's entries are not on the screen signed
        flow.require_started(run)
        flow_inputs = bundle.flow_inputs(self.judge_stage)
        # a hand-typed score has its time on the run, not in the log
        if not flow.hand_scored(run, log := flow.current(run), flow_inputs):
            flow.require_time(run, log)
        signing.sign(run, body, lambda: flow.seen_by_captain(run, body, flow_inputs))
        return self.ok(signatures=signing.dump_all(run))


class JudgeUnsignCaptainView(JudgeJsonView):
    """``POST``: remove the captain's signature (the judge confirmed) so the scores can be corrected."""

    @locks_tournament
    def post(self, request, *args, **kwargs):
        run = self.locked_run()
        draft = flow.unsign_captain(run, request.user)
        return self.ok(signatures=signing.dump_all(run), draft=draft)


class JudgeSubmitView(JudgeJsonView):
    """``POST {log}``: score, store and lock the run (both signatures needed)."""

    @locks_tournament
    def post(self, request, *args, **kwargs):
        run = self.locked_run()
        result = flow.submit(
            run, self.body().get("log"), request.user, bundle.flow_inputs(self.judge_stage)
        )
        return self.ok(status=run.status, result=result, next=schedule_url(self.tournament))
