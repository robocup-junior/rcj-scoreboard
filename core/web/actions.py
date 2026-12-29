"""Bases for stage actions (``schedule.edit``): a precondition-checklist confirm page, then a POST."""

from dataclasses import asdict, dataclass, field, fields
from typing import NamedTuple

from django.contrib import messages
from django.urls import reverse
from django.utils.html import format_html
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, ngettext
from django.views.generic import TemplateView

from core.mixins import CapabilityRequiredMixin, SoccerStageMixin, StageScopedMixin
from core.roles import Cap
from core.web.nav import append_next, safe_next_url

OK = "ok"
WARN = "warn"
FAIL = "fail"


class Precondition(NamedTuple):
    label: str
    status: str
    detail: str = ""
    fix_url: str | None = None
    fix_label: str | None = None
    fix_cap: Cap | None = None  # capability the fix page needs; others get a hint, not a link


class Checklist(list):
    """Ordered ``Precondition`` rows with ``ok`` / ``warn`` / ``fail`` helpers."""

    def ok(self, label, detail=""):
        self.append(Precondition(label, OK, detail))

    def warn(self, label, detail=""):
        self.append(Precondition(label, WARN, detail))

    def fail(
        self,
        label,
        detail="",
        *,
        fix_url=None,
        fix_label=None,
        fix_cap=None,
    ):
        self.append(Precondition(label, FAIL, detail, fix_url, fix_label, fix_cap))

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


@dataclass(kw_only=True)
class ActionPlan:
    """What ``stage/action_confirm.html`` renders: summary rows plus the checklist."""

    preconditions: Checklist = field(default_factory=Checklist)

    @property
    def can_run(self) -> bool:
        return self.preconditions.passes

    @property
    def blocked_reason(self) -> str:
        """Why the submit button is disabled; only read while ``can_run`` is false."""
        return _("Resolve the failing preconditions above to enable this action.")

    @property
    def summary(self) -> list[tuple[str, object]]:
        return []


def stage_url(stage, name: str) -> str:
    """``reverse(name)`` for a stage-scoped route, from a bare ``stage`` (no view needed)."""
    league = stage.league
    return reverse(
        name, kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev, "pk": stage.pk}
    )


def fix_link(stage, name: str, label: str, *, back_to: str | None = None) -> dict:
    """``Checklist.fail()`` kwargs linking to a stage route.

    Pass ``back_to`` only when the destination honours ``next`` (core.web.nav), so the
    link never promises a round-trip it can't keep.
    """
    return {"fix_url": append_next(stage_url(stage, name), back_to), "fix_label": label}


def edit_stage_fix(stage, back_to_name: str) -> dict:
    """Fix link to the stage form; it honours ``next``, so saving returns to ``back_to_name``."""
    return fix_link(
        stage,
        "tournament:stage_edit",
        _("Edit stage settings"),
        back_to=stage_url(stage, back_to_name),
    )


def manage_teams_fix(stage) -> dict:
    """Fix link to the stage's Fixtures page (no round-trip: it has its own actions)."""
    return fix_link(stage, "tournament:entry_list", _("Open fixtures"))


_STAGE_TYPES = {
    "round_robin": gettext_lazy("Round Robin"),
    "swiss": gettext_lazy("Swiss"),
    "single_elim": gettext_lazy("Single Elim"),
}


def stage_type_label(stage) -> str:
    label = _STAGE_TYPES.get(stage.stage_type)
    return str(label) if label else stage.stage_type.replace("_", " ").title()


def match_count(n: int) -> str:
    return ngettext("%(count)s match", "%(count)s matches", n) % {"count": n}


class StageActionView(CapabilityRequiredMixin, SoccerStageMixin, StageScopedMixin, TemplateView):
    """GET renders the confirm page for ``build_plan()``; subclasses implement POST."""

    required_caps = Cap.SCHEDULE_EDIT

    http_method_names = ["get", "post", "head", "options"]
    template_name = "stage/action_confirm.html"
    title = ""
    error_title = ""
    submit_label = ""
    cancel_url_name = "tournament:entry_list"
    post_url_name = ""
    # The confirm page's own (GET) URL, for forms that re-render it with new parameters.
    page_url_name = ""

    def build_plan(self):
        raise NotImplementedError

    def get_submit_label(self, plan) -> str:
        return self.submit_label

    def get_context_data(self, plan=None, **kwargs):
        ctx = super().get_context_data(**kwargs)
        plan = plan if plan is not None else self.build_plan()
        # ``next``: the page that sent the host here (the stage fixtures page), where "Back" goes
        # and where the action returns.
        next_url = safe_next_url(self.request)
        ctx.update(
            plan=plan,
            title=self.title,
            error_title=self.error_title,
            submit_label=self.get_submit_label(plan),
            post_url=self.url(self.post_url_name),
            page_url=self.url(self.page_url_name or self.post_url_name),
            cancel_url=next_url or self.url(self.cancel_url_name),
            next_url=next_url,
        )
        return ctx

    def render_error(self, message: str, *, plan=None, **extra):
        return self.render_to_response(
            self.get_context_data(plan=plan, error_message=message, **extra)
        )

    def flash_autoplace_link(self, text: str, link_text: str, *, fixtures_url: str = "") -> None:
        """Success flash ending in a "Schedule these matches" link, optionally after a "View fixtures" one."""
        view = (
            format_html('<a href="{}">{}</a> · ', fixtures_url, _("View fixtures"))
            if fixtures_url
            else ""
        )
        messages.success(
            self.request,
            format_html(
                '{} {}<a href="{}">{}</a>',
                text,
                view,
                self.url("tournament:stage_autoplace_confirm"),
                link_text,
            ),
        )


def pop_session_report(session, key: str, report_cls):
    """Pop a stashed dataclass report from ``session`` under ``key``, ignoring unknown fields."""
    payload = session.pop(key, None)
    if not payload:
        return None
    known = {f.name for f in fields(report_cls)}
    return report_cls(**{k: v for k, v in payload.items() if k in known})


class SessionReportMixin:
    """Stash a dataclass report on the session under a per-stage key; pop it on the report page."""

    session_key_prefix: str

    def session_key(self) -> str:
        return f"{self.session_key_prefix}{self.stage.pk}"

    def stash_report(self, report) -> None:
        self.request.session[self.session_key()] = asdict(report)

    def pop_report(self, report_cls):
        return pop_session_report(self.request.session, self.session_key(), report_cls)


class StageReportView(
    CapabilityRequiredMixin, SoccerStageMixin, StageScopedMixin, SessionReportMixin, TemplateView
):
    """Renders (and consumes) the report a ``SessionReportMixin`` POST stashed."""

    required_caps = Cap.SCHEDULE_EDIT

    report_class: type

    def get_context_data(self, **kwargs):
        return super().get_context_data(report=self.pop_report(self.report_class), **kwargs)
