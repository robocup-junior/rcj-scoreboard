"""HTML class-based views for StageEntry CRUD (issue #14).

Mutating views use ``HostRequiredMixin``; read views use
``PublicOrMemberMixin``. Every view composes ``_StageScopedMixin`` so
URL tampering (entry pk under the wrong stage, stage pk under the
wrong league) 404s instead of silently editing the wrong row.

The "Populate from source stage standings" button rendered on the
entries list is wired up in ``StageEntryListView.get_context_data``
via ``_populate_gate``; the POST handler itself lives in
``core/auto_seed_views.py`` and calls
``soccer.services.auto_seed.auto_seed_from_source``. The button
here is template chrome only — no mutation goes through this file
for that flow.

Match-conversion on withdraw (§5.1 forfeit/cancel policy) is
deferred to #16 once match-editing tooling exists. Withdraw here is
a pure status flip; already-played matches keep their results.
"""

from django.contrib import messages
from django.db import IntegrityError, connection, transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.template.defaultfilters import pluralize
from django.urls import reverse
from django.views import View
from django.views.generic import ListView
from django.views.generic.edit import CreateView, DeleteView, UpdateView

from core.forms import StageEntryForm
from core.mixins import HostRequiredMixin, PublicOrMemberMixin, _StageScopedMixin
from core.models import Stage, StageEntry
from core.scopes import can_edit_tournament


def _list_url(view) -> str:
    """URL of the entries list for the view's current stage.

    Pure URL builder — no response object, no side effects. Useful
    as a ``get_success_url`` return value when a CBV composes its
    own response (e.g. ``DeleteView`` already constructs the
    redirect internally).
    """
    return reverse(
        "tournament:entry_list",
        kwargs={
            "slug": view.tournament.slug,
            "abbrev": view.get_league().abbrev,
            "pk": view.get_stage().pk,
        },
    )


def _list_redirect(view):
    """Redirect response to the entries list for the view's stage."""
    return redirect(_list_url(view))


def _stage_has_frozen_entries(stage) -> bool:
    """Single source of truth for the freeze gate.

    Returns True iff any ``StageEntry`` row for this stage has a
    non-null ``frozen_at``. Called twice by every mutating view: once
    pre-transaction to short-circuit obviously-frozen stages with a
    user-friendly redirect, and a second time **inside** the view's
    write transaction after ``select_for_update`` on the ``Stage``
    row so the freeze decision is consistent with the mutation.
    """
    return stage.entries.filter(frozen_at__isnull=False).exists()


def _lock_stage_for_write(stage):
    """Acquire the per-stage write lock that serialises every
    StageEntry mutation in this module.

    Must be called inside ``transaction.atomic()``. Every view that
    creates, edits, deletes, status-flips, bulk-copies, or unfreezes
    an entry takes this same lock so the following pairs are
    serialised as intended:

    - bulk-copy vs. manual create  (``(stage, team)`` unique races)
    - create/update/delete vs. fixture generation (#20) setting
      ``frozen_at`` on the same stage's entries
    - two simultaneous unfreezes (audit ordering)
    - status flip vs. pipeline status writes

    **SQLite caveat:** ``select_for_update()`` is a no-op on SQLite;
    the lock-based claims hold only under a backend with real
    row-level locking (Postgres). The production deployment is
    Postgres; dev/test SQLite will race under load but cannot drive
    the concurrency exploited by the scenarios above in single-
    process pytest runs.

    **Enforcement:** on Postgres a call outside ``transaction.atomic()``
    raises ``TransactionManagementError``, but on SQLite the same call
    is silently a no-op — a broken call site would not fail loudly
    in local tests. Guard explicitly so misuse is caught everywhere.
    """
    if not connection.in_atomic_block:
        raise RuntimeError(
            "_lock_stage_for_write() must be called inside transaction.atomic(); "
            "callers depend on the lock serialising with the subsequent write."
        )
    Stage.objects.select_for_update().filter(pk=stage.pk).get()


# Statuses whose transitions are owned by the fixture/standings
# pipeline (#20, #25). The UI refuses to overwrite these; a host who
# really needs to must go through the Django admin.
_PIPELINE_STATUSES = frozenset({StageEntry.Status.ADVANCED, StageEntry.Status.ELIMINATED})


def _populate_gate(stage, *, can_edit):
    """Return ``(button_visible, source_stage_or_None)`` for the
    'Populate from source' affordance on the entries list.

    Visible iff: host + SE target + soccer_config + non-null
    seed_source_stage + zero Match rows on the target. All five
    conditions short-circuit in order of cheapest first.
    """
    from soccer.models import STAGE_TYPE_SINGLE_ELIM, Match

    if not can_edit:
        return False, None
    if stage.stage_type != STAGE_TYPE_SINGLE_ELIM:
        return False, None
    config = getattr(stage, "soccer_config", None)
    if config is None or config.seed_source_stage_id is None:
        return False, None
    if Match.objects.filter(stage=stage).exists():
        return False, None
    return True, config.seed_source_stage


def _freeze_redirect_or_none(view):
    """Return a redirect to the entries list if the stage is frozen.

    Called at the top of every mutating view's GET/POST so frozen
    stages short-circuit with a user-friendly banner instead of
    falling through to form rendering. This is only the UX layer —
    the authoritative freeze check happens AFTER
    ``_lock_stage_for_write`` inside each view's write transaction.
    """
    if _stage_has_frozen_entries(view.get_stage()):
        messages.error(
            view.request,
            "This stage is frozen. Withdraw teams instead, or "
            "use 'Unfreeze' on the league page if you intend to "
            "regenerate fixtures.",
        )
        return _list_redirect(view)
    return None


def _stage_context(view, stage) -> dict:
    """Base template context for a stage-scoped page: the
    ``{tournament, league, stage}`` triple every stage template
    expects. Shared by ``_ConfirmPageMixin`` and the auto-seed
    confirm page (``core.auto_seed_views._confirm_context``).
    """
    return {
        "tournament": view.tournament,
        "league": view.get_league(),
        "stage": stage,
    }


class _ConfirmPageMixin:
    """Shared GET scaffolding for stage-scoped confirm pages.

    ``_context()`` returns the ``_stage_context`` triple merged with
    the view's ``_extra_context(stage)``; ``get`` renders
    ``template_name`` with it. Keyword arguments to ``_context``
    pass through to ``_extra_context`` (e.g. the Swiss next-round
    view's optional ``plan=``). Compose with ``_StageScopedMixin``,
    which supplies ``self.tournament`` / ``get_league()`` /
    ``get_stage()``.
    """

    def _extra_context(self, stage, **kwargs) -> dict:
        return {}

    def _context(self, **kwargs) -> dict:
        stage = self.get_stage()
        ctx = _stage_context(self, stage)
        ctx.update(self._extra_context(stage, **kwargs))
        return ctx

    def get(self, request, *args, **kwargs):
        return render(request, self.template_name, self._context())


class _FreezePreflightMixin:
    """GET/POST preflight shared by the pre-freeze-only form views
    (create / update): short-circuit frozen stages with the
    user-friendly redirect from ``_freeze_redirect_or_none`` before
    any form processing. This is only the UX layer — the
    authoritative freeze check still runs inside each view's write
    transaction (see the ``form_valid`` implementations).
    """

    def get(self, request, *args, **kwargs):
        return _freeze_redirect_or_none(self) or super().get(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        return _freeze_redirect_or_none(self) or super().post(request, *args, **kwargs)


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
        from soccer.models import Match

        ctx = super().get_context_data(**kwargs)
        stage = self.get_stage()
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["stage"] = stage
        ctx["is_frozen"] = _stage_has_frozen_entries(stage)
        ctx["has_matches"] = Match.objects.filter(stage=stage).exists()
        ctx["can_edit"] = can_edit_tournament(self.request.user, self.tournament)
        ctx["pipeline_statuses"] = _PIPELINE_STATUSES
        ctx["can_populate_from_source"], ctx["source_stage"] = _populate_gate(
            stage, can_edit=ctx["can_edit"]
        )
        return ctx


class StageEntryCreateView(HostRequiredMixin, _StageScopedMixin, _FreezePreflightMixin, CreateView):
    """Add a team to a stage. Host-only. Pre-freeze only."""

    # Strip PUT/PATCH/DELETE/TRACE. Django's ``ProcessFormView.put``
    # defaults to delegating to ``post``, so without this constraint
    # an authenticated host with a CSRF token could mutate via a raw
    # ``PUT``, bypassing the freeze check.
    http_method_names = ["get", "post", "head", "options"]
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
        ctx["form_title"] = f"Add team to {self.get_stage().name}"
        ctx["submit_label"] = "Add"
        return ctx

    def form_valid(self, form):
        stage = self.get_stage()
        try:
            with transaction.atomic():
                # Take the per-stage write lock BEFORE re-checking
                # freeze state, so a fixture-gen that is about to set
                # ``frozen_at`` on this stage's entries either commits
                # fully before us (and we see the freeze and refuse)
                # or commits fully after us (and we have already
                # inserted). Without this, the GET/POST preflight via
                # ``_freeze_redirect_or_none`` is TOCTOU: a stage that
                # was unfrozen at preflight can freeze before
                # form_valid runs, and the new entry would land with
                # frozen_at=NULL alongside frozen siblings.
                _lock_stage_for_write(stage)
                if _stage_has_frozen_entries(stage):
                    form.add_error(
                        None,
                        "This stage was frozen while you were editing. "
                        "Reload the page; the entry was not created.",
                    )
                    return self.form_invalid(form)
                self.object = form.save()
        except IntegrityError:
            # Race: the form-level ``validate_unique`` and the DB
            # unique constraint normally catch ``(stage, team)``
            # duplicates, but a concurrent bulk-copy running without
            # the stage lock (or against an inconsistent SQLite
            # backend) can slip past both. Surface as a form-level
            # error rather than a 500.
            form.add_error(None, "This team is already entered in this stage.")
            return self.form_invalid(form)
        return _list_redirect(self)


class StageEntryUpdateView(HostRequiredMixin, _StageScopedMixin, _FreezePreflightMixin, UpdateView):
    """Edit ``group`` / ``seed`` on an entry. Host-only. Pre-freeze only.

    ``team`` is NOT editable here — the form drops the field on update
    (see ``StageEntryForm.__init__``). Changing the team identity means
    delete + re-create.
    """

    # Same rationale as ``StageEntryCreateView``: strip PUT so the
    # default ProcessFormView PUT → POST delegation cannot bypass
    # the freeze check.
    http_method_names = ["get", "post", "head", "options"]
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
        ctx["form_title"] = f"Edit entry: {self.object.team.name}"
        ctx["submit_label"] = "Save"
        return ctx

    def form_valid(self, form):
        stage = self.get_stage()
        with transaction.atomic():
            _lock_stage_for_write(stage)
            if _stage_has_frozen_entries(stage):
                form.add_error(
                    None,
                    "This stage was frozen while you were editing. "
                    "Reload the page; no changes were saved.",
                )
                return self.form_invalid(form)
            # Re-fetch the target row INSIDE the stage lock. Django's
            # ``UpdateView.get_object()`` ran during dispatch BEFORE
            # ``_lock_stage_for_write`` — a concurrent pre-freeze
            # delete landing in that window would leave us about to
            # ``form.save()`` a row that no longer exists, and
            # Django's save-by-pk path can silently INSERT a resurrected
            # row if the UPDATE affects zero rows. The locked re-fetch
            # guarantees we're writing to a row we hold a lock on, and
            # translates the delete-race to a clean 404.
            locked = get_object_or_404(
                stage.entries.select_for_update(),
                pk=self.object.pk,
            )
            # Apply the validated fields directly to the locked row
            # so the write is explicit — no chance of the ORM picking
            # an INSERT path if the row's pk somehow mismatched.
            locked.group = form.cleaned_data.get("group")
            locked.seed = form.cleaned_data.get("seed")
            locked.save(update_fields=["group", "seed"])
            self.object = locked
        return _list_redirect(self)


class StageEntryDeleteView(HostRequiredMixin, _StageScopedMixin, DeleteView):
    """Hard-delete an entry. Host-only. Pre-freeze only.

    Post-freeze, the host's only option is Withdraw. The freeze check
    lives inline in ``post()`` rather than being preflighted via
    ``_freeze_redirect_or_none`` because the refusal message is
    tailored to the delete path ("use Withdraw instead") — it
    renders the delete template with a specific ``delete_error``
    rather than redirecting with a generic banner.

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
        return ctx

    def post(self, request, *args, **kwargs):
        stage = self.get_stage()
        with transaction.atomic():
            # Lock the stage, then re-fetch the target entry INSIDE
            # the lock. The previous implementation loaded
            # ``self.object`` via ``DeleteView.get_object()`` before
            # the lock, so a concurrent delete/update would have
            # operated on a stale snapshot. Now we always work from
            # a locked row, and a gone row becomes a clean 404.
            _lock_stage_for_write(stage)
            self.object = get_object_or_404(
                stage.entries.select_for_update().select_related("team"),
                pk=kwargs["eid"],
            )
            if _stage_has_frozen_entries(stage):
                ctx = self.get_context_data(object=self.object)
                ctx["delete_error"] = (
                    "This stage is frozen. Hard delete is unavailable once "
                    "fixtures have been generated — withdraw the team "
                    "instead (their already-played matches stay intact)."
                )
                return self.render_to_response(ctx)
            # Delete the locked row directly instead of going through
            # ``DeleteView.delete()``/``form_valid`` — keeps the whole
            # write path inside this ``atomic()`` block with no
            # intermediate self.object swap.
            self.object.delete()
        return _list_redirect(self)


def _flip_entry_status(view, target_status):
    """Shared body for Withdraw and Activate.

    Reads the entry pk from ``view.kwargs["eid"]`` and the request
    from ``view.request``; callers pass only the target status.
    Scopes the entry lookup through ``view.get_stage()`` (404 on
    cross-stage URL tampering), then inside a single atomic block:
    locks the stage row, locks the target entry row, re-reads the
    status, refuses overwrites of pipeline-owned states (``advanced``
    / ``eliminated``), and saves. Pre- and post-freeze both work —
    withdraw is the designed escape hatch once fixtures exist.
    """
    request = view.request
    entry_id = view.kwargs["eid"]
    stage = view.get_stage()
    with transaction.atomic():
        # Lock order Stage → StageEntry is the same order every
        # writer in this module uses; see ``_lock_stage_for_write``
        # for the contract. The lookup runs INSIDE the lock so a
        # concurrent delete cannot disappear between a preflight
        # existence check and the real read — ``get_object_or_404``
        # translates the resulting DoesNotExist into a clean 404.
        _lock_stage_for_write(stage)
        entry = get_object_or_404(
            stage.entries.select_for_update().select_related("team"),
            pk=entry_id,
        )
        if entry.status in _PIPELINE_STATUSES:
            messages.error(
                request,
                f"Cannot change status of {entry.team.name}: the "
                f"fixtures pipeline marked it "
                f"'{entry.get_status_display().lower()}'. Override "
                "manually through the admin only if you know the "
                "invariant is still satisfied.",
            )
            return _list_redirect(view)
        if entry.status == target_status:
            messages.info(
                request,
                f"{entry.team.name} is already {entry.get_status_display().lower()}.",
            )
            return _list_redirect(view)
        entry.status = target_status
        entry.save(update_fields=["status"])
    return _list_redirect(view)


class StageEntryWithdrawView(HostRequiredMixin, _StageScopedMixin, View):
    """Flip an entry's status to ``withdrawn``. Host-only. POST-only.

    Works both pre- and post-freeze — once fixtures exist, withdraw
    is the correct way to remove a team from play without touching
    matches that have already been scheduled.
    """

    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        return _flip_entry_status(self, StageEntry.Status.WITHDRAWN)


class StageEntryActivateView(HostRequiredMixin, _StageScopedMixin, View):
    """Flip a ``withdrawn`` entry back to ``active``. Host-only.
    POST-only."""

    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        return _flip_entry_status(self, StageEntry.Status.ACTIVE)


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

        with transaction.atomic():
            # Lock the stage row and re-check freeze inside the same
            # transaction — the pre-transaction check is a UX
            # shortcut, not a correctness guarantee. Without the
            # re-check a fixture-gen freezing this stage could slip
            # between them.
            _lock_stage_for_write(stage)
            if _stage_has_frozen_entries(stage):
                messages.error(
                    request,
                    "This stage is frozen. Unfreeze it first if you intend to regenerate fixtures.",
                )
                return _list_redirect(self)

            existing_team_ids = set(stage.entries.values_list("team_id", flat=True))
            new_entries = [
                StageEntry(stage=stage, team=team)
                for team in stage.league.teams.exclude(pk__in=existing_team_ids)
            ]
            # ``ignore_conflicts=True`` hardens against the residual
            # race where a manual create slipped through on SQLite
            # (no SELECT FOR UPDATE) or under a backend that downgrades
            # the lock: the ``(stage, team)`` unique constraint then
            # silently drops any colliding row rather than raising
            # IntegrityError. We report ``count`` from the
            # pre-collision list because bulk_create does not
            # reliably populate returned PKs with ``ignore_conflicts``.
            # A small overcount (1-2 rows under an actual race) is
            # acceptable; re-running is idempotent.
            StageEntry.objects.bulk_create(new_entries, ignore_conflicts=True)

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


class StageUnfreezeView(HostRequiredMixin, _StageScopedMixin, _ConfirmPageMixin, View):
    """Clear ``frozen_at`` on every entry in the stage. Host-only.

    **UX: GET first, POST to commit.** Once fixture generation (#20)
    lands, unfreezing a live stage and regenerating fixtures is a
    high-impact action. The previous single-click POST form (from
    either the list page or the league detail page) made an
    accidental misclick the most likely on-call incident for this
    view. The GET now renders a confirmation page that explains the
    consequences; the POST performs the work.

    The per-row ``save()`` loop is intentional: ``QuerySet.update()``
    would be one SQL statement but bypass ``django-auditlog``. With
    ≤32 entries per stage the per-row save cost is negligible, and
    the audit trail ("who unfroze this stage, when") is required by
    the issue AC.

    ``frozen_at`` is written by fixture generation (#20); until that
    lands, this view is a benign no-op in practice — but the route
    exists so #20 only needs to set the column, not add UI.
    """

    http_method_names = ["get", "post", "head", "options"]
    template_name = "stage_entry/unfreeze_confirm.html"

    def _extra_context(self, stage):
        from soccer.models import Match

        return {
            "frozen_count": stage.entries.filter(frozen_at__isnull=False).count(),
            "match_count": Match.objects.filter(stage=stage).count(),
        }

    def post(self, request, *args, **kwargs):
        from core.models import StageRound
        from soccer.models import Match

        stage = self.get_stage()
        with transaction.atomic():
            _lock_stage_for_write(stage)
            match_count = Match.objects.filter(stage=stage).count()
            # Delete Match rows first; Match has the FK to StageRound,
            # so StageRound won't cascade from Match deletion — we
            # clean them up explicitly afterwards.
            Match.objects.filter(stage=stage).delete()
            StageRound.objects.filter(stage=stage).delete()
            entries = list(stage.entries.select_for_update().filter(frozen_at__isnull=False))
            count = len(entries)
            for entry in entries:
                entry.frozen_at = None
                entry.save(update_fields=["frozen_at"])

        if count == 0 and match_count == 0:
            messages.info(request, "Nothing to unfreeze on this stage.")
        elif match_count == 0:
            messages.success(
                request,
                f"Unfroze {count} entry/entries. Regenerate fixtures from Entries.",
            )
        else:
            messages.success(
                request,
                f"Unfroze {count} entry/entries and removed {match_count} "
                f"match{pluralize(match_count, 'es')}. "
                f"Regenerate fixtures from Entries.",
            )
        return _list_redirect(self)
