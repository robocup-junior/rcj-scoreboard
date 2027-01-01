"""Reopening a submitted run (D115): the Rescue committee or an organizer hands it back to the judge.

The reason is required and goes to the run's Activity; both signatures are withdrawn (kept, with who and why), the run is
Running again and the server's ``submitted`` mark is replaced by a ``reopened`` entry (the log keeps
the entries, so the judge corrects from where it was)."""

from __future__ import annotations

from django.contrib import messages
from django.shortcuts import redirect
from django.utils import timezone
from django.views.generic import View

from core.activity.audit import audit_context
from core.archive import locks_tournament
from core.mixins import CapabilityRequiredMixin, StageScopedMixin
from core.people.seats import user_names
from core.roles import Cap
from rescue.judge import bundle, flow
from rescue.judge.models import RunSignature
from rescue.models import RescueRun
from rescue.rules.rescore import REASON_MAX
from rescue.rules.service import NoRuleSet
from rescue.run_page import run_url
from rescue.run_writes import lock_run
from rescue.views.guards import _require_map_stage, _require_rescue_stage


def reopen(run, user, reason: str, flow_inputs=()) -> None:
    """Hand ``run`` (locked by the caller) back to the judge. Raises :class:`flow.JudgeError` for a
    run that is not finished or a missing reason."""
    reason = " ".join(reason.split())
    if run.status not in flow.REOPENABLE:
        raise flow.JudgeError("not_finished", "Only a finished run can be reopened.")
    if not reason:
        raise flow.JudgeError("reason_missing", "Write why the run is reopened.", 400)
    if len(reason) > REASON_MAX:
        raise flow.JudgeError("reason_long", f"The reason is too long (at most {REASON_MAX}).", 400)
    log = flow.current(run)
    if flow.typed_score(run, flow_inputs):  # before the flow inputs are added below
        log["hand_scored"] = True
    log.pop("submitted", None)
    # A finished run counts as advanced, also one an older page or staff scored without Advance:
    # without the mark and what Advance counts (Showed up) the correction would lose those points.
    log["start"] = {**log["start"], "advanced": True}
    log["inputs"] = {**log["inputs"], **dict.fromkeys(flow_inputs, True)}
    log["reopened"] = [
        *log.get("reopened", []),
        {
            "by": {
                "id": user.pk,
                "name": user_names(run.stage.league.tournament, [user.pk])[user.pk],
            },
            "at": timezone.now().isoformat(),
            "reason": reason,
        },
    ]
    # A tablet that still holds unsent entries from before is refused and drops them.
    flow.server_event(log, "Run reopened")
    with audit_context(actor=user, additional_data={"reason": reason}):
        RunSignature.withdraw(run, f"Reopened: {reason}", user)
        run.status = RescueRun.Status.RUNNING
        run.judge_log = log
        run.save(update_fields=["status", "judge_log"])


class RescueRunReopenView(CapabilityRequiredMixin, StageScopedMixin, View):
    """``POST reason``: reopen a finished run. The Rescue committee and hosts only (the cap that
    sets up the league), never the seated judge."""

    required_caps = Cap.LEAGUE_CONFIGURE
    http_method_names = ["post"]

    @locks_tournament
    def post(self, request, *args, **kwargs):
        stage = _require_map_stage(_require_rescue_stage(self.stage))
        run = lock_run(stage, kwargs["run_pk"])
        try:
            reopen(run, request.user, request.POST.get("reason", ""), bundle.flow_inputs(stage))
        except flow.JudgeError as error:
            messages.error(request, error.message)
        except NoRuleSet:
            messages.error(
                request, "This stage has no scoring rules yet. Choose them on the stage page."
            )
        else:
            messages.success(request, "Run reopened. The judge can correct it and submit again.")
        return redirect(run_url(run))
