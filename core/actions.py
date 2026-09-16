"""Bases for host actions that show a precondition checklist, then run on POST.

Fixture generation, the Swiss next round, auto-place and advance all follow
the same shape: GET renders a confirm page built from a pure-read *plan*,
POST re-checks and performs the action. Some stash a per-stage report on the
session and redirect to a report page.
"""

from dataclasses import asdict
from typing import NamedTuple

from django.views.generic import TemplateView

from core.mixins import HostRequiredMixin, StageScopedMixin

OK = "ok"
WARN = "warn"
FAIL = "fail"


class Precondition(NamedTuple):
    label: str
    status: str
    detail: str = ""
    fix_url: str | None = None
    fix_label: str | None = None


class Checklist(list):
    """Ordered ``Precondition`` rows with ``ok`` / ``warn`` / ``fail`` helpers."""

    def ok(self, label, detail=""):
        self.append(Precondition(label, OK, detail))

    def warn(self, label, detail=""):
        self.append(Precondition(label, WARN, detail))

    def fail(self, label, detail="", *, fix_url=None, fix_label=None):
        self.append(Precondition(label, FAIL, detail, fix_url, fix_label))

    def check(self, condition, label, ok_detail="", fail_detail="", **fail_kwargs):
        """Append an OK row when ``condition`` holds, otherwise a FAIL row."""
        if condition:
            self.ok(label, ok_detail)
        else:
            self.fail(label, fail_detail, **fail_kwargs)
        return bool(condition)

    @property
    def passes(self) -> bool:
        return all(p.status != FAIL for p in self)


class StageActionView(HostRequiredMixin, StageScopedMixin, TemplateView):
    """GET renders ``template_name`` with ``plan = self.build_plan()``; subclasses implement POST."""

    http_method_names = ["get", "post", "head", "options"]

    def build_plan(self):
        raise NotImplementedError

    def get_context_data(self, plan=None, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["plan"] = plan if plan is not None else self.build_plan()
        return ctx

    def render_error(self, message: str, *, plan=None):
        ctx = self.get_context_data(plan=plan)
        ctx["error_message"] = message
        return self.render_to_response(ctx)


class SessionReportMixin:
    """Stash a dataclass report on the session under a per-stage key and pop it on the report page."""

    session_key_prefix: str

    def session_key(self) -> str:
        return f"{self.session_key_prefix}{self.stage.pk}"

    def stash_report(self, report) -> None:
        self.request.session[self.session_key()] = asdict(report)

    def pop_report(self, report_cls):
        payload = self.request.session.pop(self.session_key(), None)
        return report_cls(**payload) if payload else None
