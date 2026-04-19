"""HTML class-based views for StageEntry CRUD (issue #14).

Mutating views use ``HostRequiredMixin``; read views use
``PublicOrMemberMixin``. Every view composes ``_StageScopedMixin`` so
URL tampering (entry pk under the wrong stage, stage pk under the
wrong league) 404s instead of silently editing the wrong row.

The "Populate from source stage standings" button is deliberately NOT
shipped here — that belongs to #25 (which needs fixture generation
from #20-#23). See ``docs/superpowers/specs/
2026-04-19-stageentry-management-design.md`` §1 + §12 for the handoff.

Match-conversion on withdraw (§5.1 forfeit/cancel policy) is similarly
deferred to #16 once ``Match`` exists. Withdraw here is a pure status
flip; already-played matches keep their results because there are no
matches.
"""

from django.contrib import messages
from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views import View
from django.views.generic import ListView
from django.views.generic.edit import CreateView, DeleteView, UpdateView

from core.forms import StageEntryForm
from core.mixins import HostRequiredMixin, PublicOrMemberMixin, _StageScopedMixin
from core.models import Stage, StageEntry
from core.scopes import can_edit_tournament
from core.tournament_views import _nav_items


def _list_redirect(view):
    """Shared success/reject redirect back to the entries list."""
    return redirect(
        "tournament:entry_list",
        slug=view.tournament.slug,
        abbrev=view.get_league().abbrev,
        pk=view.get_stage().pk,
    )


def _stage_has_frozen_entries(stage) -> bool:
    """Single source of truth for the freeze gate.

    Returns True iff any ``StageEntry`` row for this stage has a
    non-null ``frozen_at``. Called by every mutating view before
    accepting a POST; see ``_FreezeGateMixin``.
    """
    return stage.entries.filter(frozen_at__isnull=False).exists()


class _FreezeGateMixin:
    """Block GET/POST on mutating views once any entry in the stage is frozen.

    Composed AFTER ``HostRequiredMixin`` + ``_StageScopedMixin`` so the
    role and visibility checks run first — leaking "stage is frozen"
    to anonymous callers would be an information-disclosure channel
    that the parent-spec §4 visibility model closes elsewhere.

    The check lives in ``get`` / ``post`` (not ``dispatch``) so
    HEAD/OPTIONS continue to 200 for monitoring and CORS preflight.

    Hard-delete, create, and edit are blocked; Withdraw/Activate and
    Unfreeze are deliberately NOT composed with this mixin — those are
    the designed escape hatches and must work post-freeze.
    """

    def _check_freeze(self):
        if _stage_has_frozen_entries(self.get_stage()):
            messages.error(
                self.request,
                "This stage is frozen. Withdraw teams instead, or "
                "use 'Unfreeze' on the league page if you intend to "
                "regenerate fixtures.",
            )
            return _list_redirect(self)
        return None

    def get(self, request, *args, **kwargs):
        return self._check_freeze() or super().get(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        return self._check_freeze() or super().post(request, *args, **kwargs)


class StageEntryListView(PublicOrMemberMixin, _StageScopedMixin, ListView):
    """Entries for one stage.

    Read-gated — visible to anyone who can see the tournament. Host-only
    chrome (add/edit/delete/withdraw/activate/copy buttons) is
    template-gated on ``can_edit``; the "Unfreeze" button on this page
    is additionally gated on ``is_frozen``.
    """

    template_name = "stage_entry/list.html"
    context_object_name = "entries"

    def get_queryset(self):
        return self.get_stage().entries.select_related("team").order_by("group", "seed", "id")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        stage = self.get_stage()
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["stage"] = stage
        ctx["is_frozen"] = _stage_has_frozen_entries(stage)
        ctx["can_edit"] = can_edit_tournament(self.request.user, self.tournament)
        # Pipeline-owned statuses that the UI must not override.
        ctx["pipeline_statuses"] = {
            StageEntry.Status.ADVANCED,
            StageEntry.Status.ELIMINATED,
        }
        ctx["nav_items"] = _nav_items(self.tournament)
        return ctx


class StageEntryCreateView(HostRequiredMixin, _StageScopedMixin, _FreezeGateMixin, CreateView):
    """Add a team to a stage. Host-only. Pre-freeze only."""

    form_class = StageEntryForm
    template_name = "stage_entry/form.html"

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["stage"] = self.get_stage()
        return kwargs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["stage"] = self.get_stage()
        ctx["nav_items"] = _nav_items(self.tournament)
        ctx["form_title"] = f"Add team to {self.get_stage().name}"
        ctx["submit_label"] = "Add"
        return ctx

    def form_valid(self, form):
        try:
            with transaction.atomic():
                self.object = form.save()
        except IntegrityError:
            # Race: form-level validate_unique and the DB unique
            # constraint both normally catch ``(stage, team)``
            # duplicates, but two concurrent POSTs can slip past form
            # validation. Surface as a form-level error, not a 500.
            form.add_error(None, "This team is already entered in this stage.")
            return self.form_invalid(form)
        return _list_redirect(self)


class StageEntryUpdateView(HostRequiredMixin, _StageScopedMixin, _FreezeGateMixin, UpdateView):
    """Edit ``group`` / ``seed`` on an entry. Host-only. Pre-freeze only.

    ``team`` is NOT editable here — the form drops the field on update
    (see ``StageEntryForm.__init__``). Changing the team identity means
    delete + re-create.
    """

    form_class = StageEntryForm
    template_name = "stage_entry/form.html"
    pk_url_kwarg = "eid"

    def get_queryset(self):
        return self.get_stage().entries.all()

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["stage"] = self.get_stage()
        return kwargs

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["stage"] = self.get_stage()
        ctx["nav_items"] = _nav_items(self.tournament)
        ctx["form_title"] = f"Edit entry: {self.object.team.name}"
        ctx["submit_label"] = "Save"
        return ctx

    def form_valid(self, form):
        with transaction.atomic():
            self.object = form.save()
        return _list_redirect(self)


class StageEntryDeleteView(HostRequiredMixin, _StageScopedMixin, DeleteView):
    """Hard-delete an entry. Host-only. Pre-freeze only.

    Post-freeze, the host's only option is Withdraw. The freeze check
    lives in ``post()`` rather than being composed via
    ``_FreezeGateMixin`` because the refusal message is tailored to
    the delete path ("use Withdraw instead"), not the generic freeze
    banner the mixin emits.

    HTTP DELETE is stripped for the same reason as other delete views
    in this codebase: ``DeletionMixin.delete()`` bypasses ``post()``,
    so a host with a CSRF token could bypass the freeze pre-check by
    sending a raw ``DELETE``.
    """

    http_method_names = ["get", "post", "head", "options"]
    template_name = "stage_entry/delete.html"
    pk_url_kwarg = "eid"
    context_object_name = "entry"

    def get_queryset(self):
        return self.get_stage().entries.select_related("team")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["stage"] = self.get_stage()
        ctx["nav_items"] = _nav_items(self.tournament)
        ctx.setdefault("delete_error", None)
        return ctx

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        if _stage_has_frozen_entries(self.get_stage()):
            ctx = self.get_context_data(object=self.object)
            ctx["delete_error"] = (
                "This stage is frozen. Hard delete is unavailable once "
                "fixtures have been generated — withdraw the team "
                "instead (their already-played matches stay intact)."
            )
            return self.render_to_response(ctx)
        return super().post(request, *args, **kwargs)

    def get_success_url(self):
        return reverse(
            "tournament:entry_list",
            kwargs={
                "slug": self.tournament.slug,
                "abbrev": self.get_league().abbrev,
                "pk": self.get_stage().pk,
            },
        )


class _StatusFlipView(HostRequiredMixin, _StageScopedMixin, View):
    """Shared POST-only base for Withdraw / Activate.

    Subclasses set :attr:`target_status` to the status to flip TO. The
    view refuses to overwrite ``advanced`` / ``eliminated`` — those
    are set by fixture/standings pipelines (#20, #25) and may carry
    invariants we cannot validate from here. The refusal is a banner
    + redirect, not a 400, so the UI stays frictionless.

    Works both pre- and post-freeze — Withdraw is the designed escape
    hatch once fixtures exist, so the freeze gate does NOT apply.
    """

    http_method_names = ["post", "options"]
    target_status: str = ""

    def post(self, request, *args, **kwargs):
        entry = get_object_or_404(self.get_stage().entries, pk=kwargs["eid"])
        pipeline_set = {
            StageEntry.Status.ADVANCED,
            StageEntry.Status.ELIMINATED,
        }
        if entry.status in pipeline_set:
            messages.error(
                request,
                f"Cannot change status of {entry.team.name}: the "
                f"fixtures pipeline marked it "
                f"'{entry.get_status_display().lower()}'. Override "
                "manually through the admin only if you know the "
                "invariant is still satisfied.",
            )
            return _list_redirect(self)
        if entry.status == self.target_status:
            # No-op. Still redirect with a gentle banner so the UX is
            # deterministic — the host clicked, something happened.
            messages.info(
                request,
                f"{entry.team.name} is already {entry.get_status_display().lower()}.",
            )
            return _list_redirect(self)
        entry.status = self.target_status
        entry.save(update_fields=["status"])
        return _list_redirect(self)


class StageEntryWithdrawView(_StatusFlipView):
    target_status = StageEntry.Status.WITHDRAWN


class StageEntryActivateView(_StatusFlipView):
    target_status = StageEntry.Status.ACTIVE


class StageEntryBulkCopyView(HostRequiredMixin, _StageScopedMixin, View):
    """Bulk "Copy all teams from league" action.

    Creates one ``StageEntry`` per ``Team`` in ``stage.league`` that is
    not already entered. Idempotent — re-running after a partial
    populate is safe. Blocked post-freeze (add-entry semantics).

    **Deliberate auditlog deviation:** uses ``bulk_create`` for speed,
    which bypasses ``django-auditlog``'s ``post_save`` hook. The
    rationale is in the spec (§6.6): the copy is a convenience action
    on an empty/partial stage; per-row audit entries would be noise.
    Swap to a per-row ``create()`` loop if #38 (audit log UI) later
    needs the granularity.
    """

    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        stage = self.get_stage()
        if _stage_has_frozen_entries(stage):
            messages.error(
                request,
                "This stage is frozen. Unfreeze it first if you intend to regenerate fixtures.",
            )
            return _list_redirect(self)

        with transaction.atomic():
            # Lock the stage row so a concurrent manual create cannot
            # slip past the "already entered" check and cause a unique
            # collision during bulk_create.
            Stage.objects.select_for_update().filter(pk=stage.pk).get()
            existing_team_ids = set(stage.entries.values_list("team_id", flat=True))
            new_entries = [
                StageEntry(stage=stage, team=team)
                for team in stage.league.teams.exclude(pk__in=existing_team_ids)
            ]
            StageEntry.objects.bulk_create(new_entries)

        count = len(new_entries)
        if count == 0:
            messages.info(
                request,
                f"No new teams to copy — every team in {stage.league.abbrev} is already entered.",
            )
        else:
            messages.success(
                request,
                f"Copied {count} team(s) from {stage.league.abbrev} into {stage.name}.",
            )
        return _list_redirect(self)


class StageUnfreezeView(HostRequiredMixin, _StageScopedMixin, View):
    """Clear ``frozen_at`` on every entry in the stage. Host-only.

    The per-row ``save()`` loop is intentional: ``QuerySet.update()``
    would be one SQL statement but bypass ``django-auditlog``. With
    ≤32 entries per stage the per-row save cost is negligible, and
    the audit trail ("who unfroze this stage, when") is required by
    the issue AC.

    ``frozen_at`` is written by fixture generation (#20); until that
    lands, this view is a benign no-op in practice — but the route
    exists so #20 only needs to set the column, not add UI.
    """

    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        stage = self.get_stage()
        count = 0
        with transaction.atomic():
            # Lock and re-read so a concurrent fixture-gen writing
            # frozen_at right now serialises behind us — avoids
            # clearing a frozen_at that was just set by another
            # process we should have waited for.
            Stage.objects.select_for_update().filter(pk=stage.pk).get()
            for entry in stage.entries.filter(frozen_at__isnull=False):
                entry.frozen_at = None
                entry.save(update_fields=["frozen_at"])
                count += 1

        if count == 0:
            messages.info(request, "Nothing to unfreeze on this stage.")
        else:
            messages.success(
                request,
                f"Unfroze {count} entry/entries. Fixtures may be regenerated.",
            )
        return _list_redirect(self)
