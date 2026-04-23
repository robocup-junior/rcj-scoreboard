"""Host-facing fixture generation UI (#53).

One view, GET + POST on the same URL. GET renders a confirm page
with a per-stage-type precondition plan; POST dispatches through
``soccer.fixtures.generate_fixtures`` and either redirects to the
entries page or re-renders the confirm page with an inline error.

Precondition logic for each stage type lives in `_build_plan`; the
view is deliberately thin so the precondition rules are unit-testable
without a full HTTP round-trip.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import NamedTuple

from django.contrib import messages
from django.shortcuts import redirect, render
from django.template.defaultfilters import pluralize
from django.views import View

from core.mixins import HostRequiredMixin, _StageScopedMixin
from core.models import StageEntry, StageRound
from soccer.fixtures import FixtureGenerationError, generate_fixtures

_FAIL = "fail"
_WARN = "warn"
_OK = "ok"


class _Precondition(NamedTuple):
    label: str
    status: str  # _OK | _WARN | _FAIL
    detail: str


@dataclass
class _FixtureGenPlan:
    stage_type_display: str
    generator_name: str
    active_entry_count: int
    predicted_match_count: int
    predicted_round_count: int | None
    preconditions: list[_Precondition] = field(default_factory=list)

    @property
    def can_generate(self) -> bool:
        if self.active_entry_count == 0:
            return False
        return all(p.status != _FAIL for p in self.preconditions)


def _build_plan(stage) -> _FixtureGenPlan:
    """Compute the view-model. Pure read; no DB writes.

    Fleshed out per-stage-type in Tasks 3-5; this scaffold returns a
    minimal plan so the GET page renders for the scaffolding tests.
    """
    active = stage.entries.filter(status=StageEntry.Status.ACTIVE).count()
    return _FixtureGenPlan(
        stage_type_display=stage.stage_type.replace("_", " ").title(),
        generator_name="",
        active_entry_count=active,
        predicted_match_count=0,
        predicted_round_count=None,
        preconditions=[],
    )


def _summarise(result) -> int:
    """Return the match count produced by a generator result.

    ``list[Match]`` → ``len(result)``. ``StageRound`` →
    ``result.matches.count()`` (includes the bye row if any).
    """
    if isinstance(result, StageRound):
        return result.matches.count()
    return len(result)


def _first_message(exc: FixtureGenerationError) -> str:
    msgs = getattr(exc, "messages", None)
    if msgs:
        return msgs[0]
    return str(exc)


class StageGenerateFixturesView(HostRequiredMixin, _StageScopedMixin, View):
    """GET renders the confirm plan; POST runs the generator.

    Host-only (``HostRequiredMixin``). Editors 403, viewers/anon 404
    via visibility-first mixin. PUT/PATCH/DELETE/TRACE are stripped
    so a CSRF'd PUT can't bypass later precondition checks — mirrors
    the shape of other mutating stage views.
    """

    template_name = "stage/generate_fixtures_confirm.html"
    http_method_names = ["get", "post", "head", "options"]

    def _context(self):
        stage = self.get_stage()
        return {
            "tournament": self.tournament,
            "league": self.get_league(),
            "stage": stage,
            "plan": _build_plan(stage),
        }

    def get(self, request, *args, **kwargs):
        return render(request, self.template_name, self._context())

    def post(self, request, *args, **kwargs):
        stage = self.get_stage()
        try:
            result = generate_fixtures(stage, actor=request.user)
        except FixtureGenerationError as exc:
            ctx = self._context()
            ctx["error_message"] = _first_message(exc)
            return render(request, self.template_name, ctx)
        match_count = _summarise(result)
        messages.success(
            request,
            f"Generated {match_count} match{pluralize(match_count, 'es')}. "
            f"Next: auto-place the schedule (coming soon).",
        )
        return redirect(
            "tournament:entry_list",
            slug=self.tournament.slug,
            abbrev=self.get_league().abbrev,
            pk=stage.pk,
        )
