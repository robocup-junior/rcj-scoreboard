"""Rescue run views: the run overview, run editing and the inspection confirm step."""

import copy

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.generic import TemplateView, View

from core.archive_views import TournamentLockedPostMixin
from core.mixins import CapabilityRequiredMixin, StageScopedMixin
from core.models import Field
from core.roles import Cap
from core.web.nav import safe_next_url
from inspection.gate_views import confirm_conditions_post
from inspection.rules import block_message
from rescue.forms import RescueRunForm
from rescue.inspection_gate import KIND
from rescue.models import RescueRound, RescueRun
from rescue.run_writes import lock_run, run_version
from rescue.views.guards import (
    _is_map_stage,
    _require_rescue_stage,
    _require_run_stage,
    _tournament_names,
)
from rescue.views.maps import PLAYED_RUN_STATUSES


class RescueRunOverviewView(CapabilityRequiredMixin, StageScopedMixin, TemplateView):
    """Filterable run browser, replacing the source CMS's single giant
    list+add-form page (migration plan Phase 3a-D2)."""

    required_caps = {"GET": Cap.SCHEDULE_VIEW, "POST": Cap.SCHEDULE_EDIT}

    template_name = "rescue/run_overview.html"
    paginate_by = 50

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        stage = _require_run_stage(_require_rescue_stage(self.stage))
        runs = RescueRun.objects.filter(stage=stage).select_related(
            "round", "team", "field", "map", "stage__league__tournament"
        )

        round_filter = self.request.GET.getlist("round")
        field_filter = self.request.GET.getlist("field")
        team_query = self.request.GET.get("team", "").strip()
        status_filter = self.request.GET.get("status", "").strip()

        if round_filter:
            runs = runs.filter(round__name__in=round_filter)
        if field_filter:
            runs = runs.filter(field__name__in=field_filter)
        if team_query:
            runs = runs.filter(team__name__icontains=team_query)
        if status_filter:
            runs = runs.filter(status=status_filter)

        paginator = Paginator(runs, self.paginate_by)
        page = paginator.get_page(self.request.GET.get("page"))
        blocks = KIND.blocks(page.object_list)
        from core.people import service as people

        seated = people.run_people(self.tournament, [run.pk for run in page.object_list])
        for run in page.object_list:
            clearance = blocks.get(run.pk, [None])[0]
            run.inspection_pill = (
                None if clearance is None else ("blocked" if clearance.blocked else "not inspected")
            )
            run.judges = ", ".join(
                person.name for role, person in seated.get(run.pk, []) if role == people.JUDGE
            )

        ctx.update(
            {
                "tournament": self.tournament,
                "league": stage.league,
                "stage": stage,
                "has_maps": _is_map_stage(stage),
                "page": page,
                "runs": page.object_list,
                "played_statuses": PLAYED_RUN_STATUSES,
                "status_choices": RescueRun.Status.choices,
                "round_names": _tournament_names(RescueRound, stage),
                "field_names": _tournament_names(Field, stage, group=Field.Group.RESCUE),
                "selected_rounds": round_filter,
                "selected_fields": field_filter,
                "team_query": team_query,
                "selected_status": status_filter,
            }
        )
        return ctx

    def post(self, request, *args, **kwargs):
        """Bulk-delete selected runs that have not been played. Played runs
        (``PLAYED_RUN_STATUSES``) carry a result, so they are skipped and
        counted in the message instead of being deleted."""
        stage = _require_run_stage(_require_rescue_stage(self.stage))
        ids = request.POST.getlist("run_id")
        with transaction.atomic():
            selected = RescueRun.objects.filter(stage=stage, pk__in=ids)
            selected_count = selected.count()
            _total, per_model = selected.exclude(status__in=PLAYED_RUN_STATUSES).delete()
        deleted = per_model.get(RescueRun._meta.label, 0)
        skipped = selected_count - deleted
        messages.success(request, f"Deleted {deleted} run(s).")
        if skipped:
            messages.warning(
                request,
                f"Skipped {skipped} played run(s) (running, scored or signed); "
                "played runs are not deleted.",
            )
        return redirect(
            "rescue:stage_runs", slug=self.tournament.slug, abbrev=stage.league.abbrev, pk=stage.pk
        )


_PLAY_FIELDS = ("status", "score", "time_seconds", "adjustment")

#: Statuses a blocked run may still take: not played (Pending, Ready) or Cancelled. A no-show
#: needs no inspection, and a cancelled run can be put back on the schedule.
_SCHEDULE_STATUSES = (*RescueRun.UNPLAYED_STATUSES, RescueRun.Status.CANCELLED)


def _lock_play_fields(form) -> None:
    """Disable the result fields while inspection blocks the run (a schedule-only edit stays
    possible) and narrow the status to the run's own or a ``_SCHEDULE_STATUSES`` one. A disabled
    field ignores what is posted and keeps the run's value, so a browser that omits the disabled
    controls still saves the rest."""
    for name in _PLAY_FIELDS[1:]:
        form.fields[name].disabled = True
    keep = (form.initial.get("status"), *_SCHEDULE_STATUSES)
    status = form.fields["status"]
    status.choices = [(value, label) for value, label in status.choices if value in keep]


def _posts_play_change(form) -> bool:
    """Whether the validated ``form`` carries a changed status or result: a form opened before
    inspection blocked the run, or a hand-made request (a disabled field never reports a
    change). A move to a ``_SCHEDULE_STATUSES`` status is not playing."""
    return any(
        name in form.changed_data
        and not (name == "status" and form.data[name] in _SCHEDULE_STATUSES)
        for name in _PLAY_FIELDS
    )


def _run_as_posted(form, saved_status):
    """The run as the validated ``form`` would save it, for the gate: the posted team, so a team
    changed in the same POST as a score is gated too, at the run's
    ``saved_status``. A cancelled run the POST reopens is asked about as pending (cancelling
    skips the gate, playing again does not); a played run keeps its status, so correcting a
    result stays possible, and moving it to another team is not gated either."""
    run = copy.copy(form.instance)
    run.status = saved_status
    if saved_status == RescueRun.Status.CANCELLED and form.data.get("status", saved_status) != (
        saved_status
    ):
        run.status = RescueRun.Status.PENDING
    return run


class RescueRunEditView(CapabilityRequiredMixin, StageScopedMixin, View):
    """Edit one run's result, round and team from the run overview (its time, field, map and
    judge: the run page, ``rescue.run_page``).

    POST re-reads the run under a row lock and refuses a form opened before the
    run's last save (the hidden ``version``, see
    :func:`rescue.run_writes.run_version`), so a stale form never overwrites e.g. a
    score or a sign-off."""

    required_caps = Cap.RESULTS_ENTER

    template_name = "rescue/run_edit.html"

    def _get_run(self, stage):
        return get_object_or_404(RescueRun, pk=self.kwargs["run_pk"], stage=stage)

    def _runs_redirect(self, stage):
        return redirect(
            "rescue:stage_runs",
            slug=self.tournament.slug,
            abbrev=stage.league.abbrev,
            pk=stage.pk,
        )

    def get(self, request, *args, **kwargs):
        stage = _require_run_stage(_require_rescue_stage(self.stage))
        run = self._get_run(stage)
        form = RescueRunForm(instance=run, stage=stage)
        if any(b.blocked for b in KIND.block(run)):
            _lock_play_fields(form)
        return render(request, self.template_name, self._context(stage, run, form))

    def post(self, request, *args, **kwargs):
        stage = _require_run_stage(_require_rescue_stage(self.stage))
        with transaction.atomic():
            run = lock_run(stage, self.kwargs["run_pk"])
            if request.POST.get("version") != run_version(run):
                messages.error(
                    request,
                    f"This run was changed after you opened the form (now "
                    f"{run.get_status_display()}, score {run.score}). Your changes were not "
                    "saved; check the current values and save again.",
                )
                form = RescueRunForm(instance=run, stage=stage)
                return render(
                    request, self.template_name, self._context(stage, run, form), status=409
                )
            form = RescueRunForm(request.POST, instance=run, stage=stage)
            saved_status = run.status  # validating writes the posted status onto ``run``
            # A form rendered locked (the run's team was blocked) omits its disabled result
            # fields: an edit keeps the run's values for them.
            for name in _PLAY_FIELDS:
                if name not in request.POST:
                    form.fields[name].disabled = True
            form.is_valid()
            blocks = [b for b in KIND.block(_run_as_posted(form, saved_status)) if b.blocked]
            if blocks and _posts_play_change(form):
                messages.error(request, f"Inspection: {block_message(blocks)}")
                run.refresh_from_db()  # back to what validating overwrote
                locked = RescueRunForm(instance=run, stage=stage)
                _lock_play_fields(locked)
                return render(
                    request, self.template_name, self._context(stage, run, locked), status=400
                )
            if form.is_valid():
                form.save()
                messages.success(request, "Run updated.")
                return self._runs_redirect(stage)
        return render(request, self.template_name, self._context(stage, run, form), status=400)

    def _context(self, stage, run, form):
        return {
            "tournament": self.tournament,
            "league": stage.league,
            "stage": stage,
            "run": run,
            "form": form,
            "run_version": run_version(run),
            **KIND.panel(run, self.staff.caps(stage.league), next_url=self.request.path),
        }


class RescueRunInspectionConfirmView(
    TournamentLockedPostMixin, CapabilityRequiredMixin, StageScopedMixin, View
):
    """POST: tick off the open inspection conditions of a run's team at that run."""

    required_caps = Cap.RESULTS_ENTER

    def locked_post(self, request, *args, **kwargs):
        stage = _require_run_stage(_require_rescue_stage(self.stage))
        caps = self.staff.caps(stage.league)
        if Cap.INSPECTION_RECORD not in caps and Cap.INSPECTION_OVERRIDE not in caps:
            raise PermissionDenied
        run = get_object_or_404(RescueRun, pk=self.kwargs["run_pk"], stage=stage)
        confirm_conditions_post(request, KIND, run)
        return redirect(
            safe_next_url(request)
            or reverse(
                "rescue:stage_runs",
                kwargs={
                    "slug": self.tournament.slug,
                    "abbrev": stage.league.abbrev,
                    "pk": stage.pk,
                },
            )
        )
