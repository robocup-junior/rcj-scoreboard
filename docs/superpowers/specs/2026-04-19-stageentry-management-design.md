# StageEntry Management UI — Design Spec

**Issue:** [#14 — StageEntry management UI](https://github.com/robocup-junior/rcj-scoreboard/issues/14)
**Parent spec:** [`2026-04-15-rcj-scoreboard-design.md`](2026-04-15-rcj-scoreboard-design.md) §5.1, §7.4
**Depends on:** #7 (`core.StageEntry` model), #11 (League + Stage CRUD)
**Status:** implemented + reviewed; amendments below supersede the
pre-review sections where they conflict

---

## 0. Implementation amendments (post-review)

Two rounds of codex review drove concrete changes after the spec was
written. The sections below are the authoritative description of the
current implementation; the older sections (§6.2, §6.6, §6.7, §7.2)
remain for historical context but conflict where noted.

### 0.1 Concurrency protocol: lock-then-recheck

Every mutating view (create, update, delete, withdraw, activate,
bulk-copy, unfreeze) follows the same protocol:

1. Enter ``transaction.atomic()``.
2. Call ``_lock_stage_for_write(stage)`` — a ``SELECT … FOR UPDATE``
   on the ``Stage`` row — which serialises every StageEntry writer
   for this stage. Fixture generation (#20) must follow the same
   contract when setting ``frozen_at``.
3. For create/update/delete/bulk-copy: re-check
   ``_stage_has_frozen_entries(stage)`` and refuse if True. The
   pre-transaction check is a UX shortcut, not the correctness
   guarantee.
4. For withdraw/activate/unfreeze: additionally ``select_for_update``
   the target ``StageEntry`` row(s) in the same order as the stage
   lock, re-read the status/``frozen_at``, and save. Always
   ``Stage → StageEntry`` to keep the lock order graph acyclic.

``bulk_create`` passes ``ignore_conflicts=True`` as a defensive
second layer against any residual race (SQLite has no real
``SELECT FOR UPDATE`` so the primary lock is a no-op there). SQLite
is called out in the ``_lock_stage_for_write`` docstring.

### 0.2 Freeze gate: helper, not mixin

The originally-proposed ``_FreezeGateMixin`` (§7.2) is not
implemented. Reason: it only composed into 2 of 6 mutating views
(delete and bulk-copy inline their own checks; withdraw/activate
and unfreeze deliberately bypass it), so the "shared abstraction"
wasn't shared enough to pay its cost. It is replaced by
``_freeze_redirect_or_none(view)`` — a plain helper that create and
update call explicitly from their ``get`` / ``post`` overrides. The
authoritative freeze decision is still the in-transaction re-check
described above.

### 0.3 Status flip: helper + two tiny views

The originally-proposed ``_StatusFlipView`` base class is not
implemented. Replaced by ``_flip_entry_status(view, target_status)``
— a free function called from ``StageEntryWithdrawView.post`` and
``StageEntryActivateView.post``. Same scoping, locking, and
pipeline-status guard as the original plan; simpler call graph.

### 0.4 Unfreeze: per-row save loop (not ``update()``)

§6.7 originally showed ``QuerySet.update()`` and flagged the audit
trade-off. The implementation picked the per-row ``save()`` loop
explicitly to keep django-auditlog capturing one ``LogEntry`` per
cleared ``frozen_at``. The loop runs inside the stage-row lock plus
a ``select_for_update`` on the frozen entries, so two concurrent
unfreezes produce a clean, ordered audit trail.

### 0.5 HTTP method constraints

``StageEntryCreateView`` and ``StageEntryUpdateView`` explicitly set
``http_method_names = ["get", "post", "head", "options"]`` — Django's
default ``ProcessFormView.put`` delegates to ``post``, and without
this constraint an authenticated host with a CSRF token could mutate
via raw ``PUT`` and bypass the freeze preflight.

### 0.6 UI copy

The "pipeline-set" label originally proposed for the list view was
replaced with "Managed by fixtures" (plus a tooltip explaining the
admin is the override path), per review.

---

## 1. Scope

Per-stage CRUD for `StageEntry` rows, gated by `HostRequiredMixin`
(editors read-only — Phase 1 policy). Adds a dedicated management page
per stage, a bulk "Copy teams from league" action, a host-only
"Unfreeze" button on the stage once `frozen_at` is set, and registers
`StageEntry` with `django-auditlog` so the unfreeze audit trail is
captured.

**In scope**

- New view module `core/stage_entry_views.py` with:
  - `StageEntryListView` (read; `PublicOrMemberMixin`)
  - `StageEntryCreateView`, `StageEntryUpdateView`,
    `StageEntryDeleteView`, `StageEntryBulkCopyView`,
    `StageEntryWithdrawView`, `StageEntryActivateView`,
    `StageUnfreezeView` (mutate; `HostRequiredMixin`)
- New `_StageScopedMixin` in `core/mixins.py`, resolves
  `self.get_stage()` from `<pk>` under the already-scoped league
- New form `StageEntryForm` in `core/forms.py` (pinned `stage`, team
  picker scoped to `stage.league.teams` and excluding already-entered)
- `auditlog.register(StageEntry)` in `core/models.py`
- Templates under `templates/stage_entry/` (list + form + delete)
- URL routes mounted under
  `/t/<slug>/leagues/<abbrev>/stages/<pk>/` in
  `core/tournament_urls.py`
- "Manage entries" button on `league_detail.html`'s stage list,
  host-only; "Unfreeze" button on the same list when
  `stage.frozen_entries_exist`
- Tests: form, view CRUD, bulk copy, withdraw/activate, unfreeze +
  audit, permission matrix, URL-tampering 404s, freeze-state lockout

**Out of scope (explicit non-goals)**

- **"Populate from source stage standings" button — deferred to #25.**
  The AC calls it a "thin UI wrapper around #25," but #25 needs
  standings from fixtures (#20–#23) which do not exist yet. #25 picks
  this up and adds the button next to "Copy from league" on the list
  page. (Tracked inline: see §12 hand-off notes.)
- **Match-conversion on withdraw** — §5.1's forfeit/cancel flow
  (scheduled matches convert to `withdrawn_forfeit` or cancelled) lands
  with #16 once `Match` exists. #14 ships withdraw as a pure status
  flip.
- **Fixture generation and frozen_at *writing*** — #20–#23. #14 ships
  only the *reading* side (lockouts, unfreeze button).
- Drag-drop seed reorder — seeds are set by fixture generation; the
  manual `seed` edit field is the escape hatch for this issue.
- DRF endpoints for StageEntry — #31/#34.
- Standings calculation / "advanced"/"eliminated" status automation —
  emerges with #25 + fixtures.
- CSV import of entries — not in issue AC.

---

## 2. Decisions (brainstorm summary)

| # | Decision | Rationale |
|---|---|---|
| Q1 | No populate-from-source button in #14 | #25 needs fixtures (#20+) that do not exist yet; stub UI would be churn |
| Q2 | Ship Unfreeze button now (`frozen_at is not null`) | ~15 LoC; lets #20 just *set* `frozen_at` without re-touching the UI; lets us register StageEntry with auditlog now |
| Q3 | Withdraw = pure status flip | `Match` does not exist; no matches to convert; hook would be speculative plumbing |
| Q4 | Dedicated per-stage page | Matches every other CRUD pattern in the codebase (Team/Venue/League) |
| Q5 | Pre-freeze: remove + withdraw; post-freeze: withdraw only, `group`/`seed` read-only | Mirrors `StageDeleteView`'s delete-while-empty / withdraw-once-populated philosophy |
| Arch | One view per action | Consistent with every other CRUD; permission matrix is per-view and obvious |

---

## 3. URL routes

Added to `core/tournament_urls.py`, nested under the existing
`leagues/<abbrev>/stages/<pk>/` prefix:

```python
path(
    "leagues/<str:abbrev>/stages/<int:pk>/entries/",
    stage_entry_views.StageEntryListView.as_view(),
    name="entry_list",
),
path(
    "leagues/<str:abbrev>/stages/<int:pk>/entries/new/",
    stage_entry_views.StageEntryCreateView.as_view(),
    name="entry_create",
),
path(
    "leagues/<str:abbrev>/stages/<int:pk>/entries/copy-from-league/",
    stage_entry_views.StageEntryBulkCopyView.as_view(),
    name="entry_copy_from_league",
),
path(
    "leagues/<str:abbrev>/stages/<int:pk>/entries/<int:eid>/edit/",
    stage_entry_views.StageEntryUpdateView.as_view(),
    name="entry_edit",
),
path(
    "leagues/<str:abbrev>/stages/<int:pk>/entries/<int:eid>/delete/",
    stage_entry_views.StageEntryDeleteView.as_view(),
    name="entry_delete",
),
path(
    "leagues/<str:abbrev>/stages/<int:pk>/entries/<int:eid>/withdraw/",
    stage_entry_views.StageEntryWithdrawView.as_view(),
    name="entry_withdraw",
),
path(
    "leagues/<str:abbrev>/stages/<int:pk>/entries/<int:eid>/activate/",
    stage_entry_views.StageEntryActivateView.as_view(),
    name="entry_activate",
),
path(
    "leagues/<str:abbrev>/stages/<int:pk>/unfreeze/",
    stage_entry_views.StageUnfreezeView.as_view(),
    name="stage_unfreeze",
),
```

**URL-kwarg naming:** `pk` = stage pk (matches existing `stage_edit` /
`stage_delete`); `eid` = entry pk. Separate names avoid shadowing in
views that need both.

---

## 4. `_StageScopedMixin`

Added to `core/mixins.py`:

```python
class _StageScopedMixin(_LeagueScopedMixin):
    """Adds ``self.get_stage()`` resolving the stage from a URL kwarg.

    Scopes by ``league`` so a pk tampered into the URL under the wrong
    league returns 404, not a silent cross-league edit. Same pattern
    as ``StageUpdateView.get_queryset``.
    """

    stage_url_kwarg = "pk"

    def get_stage(self) -> Stage:
        if not hasattr(self, "_stage_cache"):
            self._stage_cache = get_object_or_404(
                Stage,
                pk=self.kwargs.get(self.stage_url_kwarg),
                league=self.get_league(),
            )
        return self._stage_cache
```

Import `Stage` in `core/mixins.py` (currently only imports `League`,
`Tournament`). No dispatch override; like `_LeagueScopedMixin`, it is
compose-only.

---

## 5. `StageEntryForm`

Added to `core/forms.py`:

```python
class StageEntryForm(forms.ModelForm):
    """Form for creating or editing a single StageEntry.

    The ``stage`` FK is pinned by the view before ``validate_unique``
    runs; the team picker is narrowed to the stage's league and (on
    create) excludes teams already entered into this stage. ``group``
    and ``seed`` are optional integers; the view toggles them to
    read-only post-freeze.
    """

    class Meta:
        model = StageEntry
        fields = ["team", "group", "seed"]

    def __init__(self, *args, stage=None, **kwargs):
        super().__init__(*args, **kwargs)
        if stage is None:
            raise TypeError("StageEntryForm requires stage=")
        self._stage = stage
        self.instance.stage = stage

        qs = Team.objects.filter(league=stage.league)
        if self.instance.pk is None:
            qs = qs.exclude(stage_entries__stage=stage)
        self.fields["team"].queryset = qs.order_by("name")
```

- `stage` kwarg is required (raise `TypeError`, not `ValueError`,
  because this is a programmer-error — the view is wired wrong, not a
  user input problem). Mirrors the `TeamForm(league=)` pattern.
- `instance.stage = stage` pins the FK so `(stage, team)` unique
  validation runs on create.
- Exclude-already-entered: the unique constraint would catch it
  server-side, but the picker is cleaner with it filtered.
- No `clean_team()` cross-league check — `stage.league.teams` already
  narrows the queryset; the model-level `StageEntry.clean()` is the
  belt-and-braces guard.

---

## 6. Views

All in new file `core/stage_entry_views.py`.

### 6.1 `StageEntryListView`

```python
class StageEntryListView(PublicOrMemberMixin, _StageScopedMixin, ListView):
    """Entries for one stage.

    Read-gated — visible to anyone who can see the tournament. Host-only
    chrome (add/edit/delete/withdraw/activate/copy/unfreeze buttons) is
    template-gated on ``can_edit``.
    """

    template_name = "stage_entry/list.html"
    context_object_name = "entries"

    def get_queryset(self):
        return (
            self.get_stage()
            .entries.select_related("team")
            .order_by("group", "seed", "id")
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        stage = self.get_stage()
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["stage"] = stage
        ctx["is_frozen"] = stage.entries.filter(frozen_at__isnull=False).exists()
        ctx["can_edit"] = can_edit_tournament(self.request.user, self.tournament)
        ctx["nav_items"] = _nav_items(self.tournament)
        return ctx
```

`is_frozen` is the single source of truth the template uses to toggle
read-only. See §7.2 on the freeze gate implementation.

### 6.2 `StageEntryCreateView`

```python
class StageEntryCreateView(HostRequiredMixin, _StageScopedMixin, CreateView):
    form_class = StageEntryForm
    template_name = "stage_entry/form.html"

    def dispatch(self, request, *args, **kwargs):
        # Role check first, then freeze gate: rejecting with 409 before
        # auth would leak the freeze state to anonymous callers.
        response = super().dispatch(request, *args, **kwargs)
        return response

    def get(self, request, *args, **kwargs):
        if self._is_frozen():
            return self._render_frozen()
        return super().get(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        if self._is_frozen():
            return self._render_frozen()
        return super().post(request, *args, **kwargs)

    def _is_frozen(self):
        return self.get_stage().entries.filter(frozen_at__isnull=False).exists()

    def _render_frozen(self):
        return redirect("tournament:entry_list", slug=..., abbrev=..., pk=...)
        # See §7.2 for final shape; likely re-render list with error banner.

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["stage"] = self.get_stage()
        return kwargs

    def form_valid(self, form):
        try:
            with transaction.atomic():
                self.object = form.save()
        except IntegrityError:
            form.add_error(None, "This team is already entered in this stage.")
            return self.form_invalid(form)
        return redirect(
            "tournament:entry_list",
            slug=self.tournament.slug,
            abbrev=self.get_league().abbrev,
            pk=self.get_stage().pk,
        )
```

The freeze gate is shared across all mutating views — §7.2 pulls it
into a `_FreezeGateMixin` so the duplication above is one import, not
three copies.

### 6.3 `StageEntryUpdateView`

Same shape as create, but:

- `get_queryset()` scopes to `self.get_stage().entries` so cross-stage
  URL tampering 404s.
- `pk_url_kwarg = "eid"` (since `pk` is the stage).
- Freeze gate: post-freeze, `group`/`seed` are rendered read-only and
  the form rejects POSTs that would change them (template + view
  check, §7.2). The `team` field is always read-only on update — team
  identity is immutable for a given entry.

### 6.4 `StageEntryDeleteView`

```python
class StageEntryDeleteView(HostRequiredMixin, _StageScopedMixin, DeleteView):
    http_method_names = ["get", "post", "head", "options"]
    template_name = "stage_entry/delete.html"
    pk_url_kwarg = "eid"

    def get_queryset(self):
        return self.get_stage().entries.all()

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        # Pre-freeze only. Post-freeze host must use Withdraw.
        if self.get_stage().entries.filter(frozen_at__isnull=False).exists():
            ctx = self.get_context_data(object=self.object)
            ctx["delete_error"] = (
                "This stage is frozen. Withdraw the team instead; hard "
                "delete is unavailable once fixtures have been generated."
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
```

`http_method_names` strips raw `DELETE` (same reason as
`LeagueDeleteView` / `StageDeleteView` — `DeletionMixin.delete()`
bypasses `post()`).

### 6.5 `StageEntryWithdrawView` / `StageEntryActivateView`

POST-only (no GET form; the button is a one-click action). Flip
`status` between `ACTIVE` and `WITHDRAWN`:

```python
class StageEntryWithdrawView(HostRequiredMixin, _StageScopedMixin, View):
    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        entry = get_object_or_404(
            self.get_stage().entries, pk=kwargs["eid"]
        )
        entry.status = StageEntry.Status.WITHDRAWN
        entry.save(update_fields=["status"])
        return redirect("tournament:entry_list", ...)
```

`StageEntryActivateView` mirrors it with `Status.ACTIVE`. Withdraw
works both pre- and post-freeze — that is the whole point of
withdrawing: the correct action once fixtures exist. Re-activation is
allowed in any status except `ADVANCED`/`ELIMINATED` (those are set
by #20's pipeline and should not be overridden through the UI);
attempting to re-activate one of those returns a banner and no-ops.

The status flip does not bypass `django-auditlog` — the registry hook
captures the save.

### 6.6 `StageEntryBulkCopyView`

> **Superseded by §0.1.** The snippet below pre-dates the stage-lock
> protocol and the ``ignore_conflicts=True`` safety net. See §0.1
> for the current implementation.

```python
class StageEntryBulkCopyView(HostRequiredMixin, _StageScopedMixin, View):
    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        stage = self.get_stage()
        if stage.entries.filter(frozen_at__isnull=False).exists():
            messages.error(request, "Stage is frozen; unfreeze first.")
            return redirect("tournament:entry_list", ...)

        with transaction.atomic():
            # Lock the stage so a concurrent create cannot slip past
            # the "already entered" check.
            Stage.objects.select_for_update().filter(pk=stage.pk).get()
            existing_team_ids = set(
                stage.entries.values_list("team_id", flat=True)
            )
            new_entries = [
                StageEntry(stage=stage, team=team)
                for team in stage.league.teams.exclude(
                    pk__in=existing_team_ids
                )
            ]
            StageEntry.objects.bulk_create(new_entries)

        messages.success(
            request,
            f"Copied {len(new_entries)} team(s) from {stage.league.abbrev}.",
        )
        return redirect("tournament:entry_list", ...)
```

- Idempotent: already-entered teams are silently skipped. Running the
  action twice is a no-op (lets a host re-run after adding teams to
  the league mid-stage).
- `bulk_create` is used for speed; it bypasses `auto_now_add`? — no,
  `auto_now_add` works with bulk_create as of Django 4.0. Still,
  because `bulk_create` bypasses `save()` signals, `django-auditlog`
  does NOT log these creations. This is a **deliberate deviation**
  from "every mutating action is audit-logged": bulk copy is a
  convenience action on an empty/partial stage where per-row audit
  entries are noise. The *copy event itself* is covered by the
  caller's session log (user triggered the POST), which is sufficient
  for the "who copied this stage's roster" question.
  - If we want per-row audit, swap `bulk_create` for a loop of
    `StageEntry.objects.create(...)`. The spec picks `bulk_create`
    for now; §12 flags this as a deviation to revisit if #38 (audit
    log UI) needs per-row granularity.
- `SELECT FOR UPDATE` on the stage row closes the TOCTOU window
  between "read existing_team_ids" and "bulk_create" — a concurrent
  manual create would otherwise be able to insert a duplicate and
  hit the unique constraint.

### 6.7 `StageUnfreezeView`

> **Superseded by §0.1 and §0.4.** The snippet below still shows the
> ``QuerySet.update()`` alternative that the implementation rejected,
> and does not include the R3 confirmation page. See §0.4 for the
> per-row save loop and §0.1 for the lock protocol.

```python
class StageUnfreezeView(HostRequiredMixin, _StageScopedMixin, View):
    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        stage = self.get_stage()
        with transaction.atomic():
            # Lock and re-read so a concurrent fixture-gen that is
            # setting frozen_at right now serialises behind us.
            Stage.objects.select_for_update().filter(pk=stage.pk).get()
            stage.entries.filter(frozen_at__isnull=False).update(
                frozen_at=None
            )
        messages.success(request, "Stage unfrozen. Fixtures may be regenerated.")
        return redirect("tournament:entry_list", ...)
```

- `update()` is used instead of a loop because it is one SQL
  statement and avoids the per-row save overhead.
- **Auditlog implication of `update()`:** `QuerySet.update()` bypasses
  `django-auditlog`'s `post_save` hook. To capture the unfreeze event,
  we pair it with an explicit `LogEntry.objects.log_create` call, or
  we switch to a loop of `entry.save(update_fields=["frozen_at"])`.
  The spec picks the **loop** (simpler; audit-correctness wins over
  micro-perf — a stage has at most ~32 entries). Details:

  ```python
  for entry in stage.entries.filter(frozen_at__isnull=False):
      entry.frozen_at = None
      entry.save(update_fields=["frozen_at"])
  ```

  This emits one auditlog `LogEntry` per row with `action=update` and
  `changes={"frozen_at": [old_iso, None]}`. That is exactly the audit
  trail the AC asks for.
- `#20` is responsible for writing `frozen_at` in the first place.
  Until #20 lands, `stage.entries.filter(frozen_at__isnull=False)`
  is always empty in practice; the unfreeze view renders a benign
  "nothing to unfreeze" banner via the test path.
  - The button is template-gated on `is_frozen`, so users will never
    see it in #14's lifetime — but the route exists and is tested.

---

## 7. Cross-cutting concerns

### 7.1 Permission matrix

| Action | Anonymous (public tournament) | Member (non-role) | Editor | Host |
|---|---|---|---|---|
| List entries | ✓ | ✓ | ✓ | ✓ |
| Add entry | ✗ | ✗ | ✗ | ✓ |
| Edit entry (group/seed) | ✗ | ✗ | ✗ | ✓ |
| Delete entry | ✗ | ✗ | ✗ | ✓ |
| Withdraw / Activate | ✗ | ✗ | ✗ | ✓ |
| Bulk copy from league | ✗ | ✗ | ✗ | ✓ |
| Unfreeze | ✗ | ✗ | ✗ | ✓ |

Private tournaments: List is gated by `PublicOrMemberMixin` which
404s non-members. Editor is scorekeeper-only per Phase 1 (see
`feedback_editor_role_phase1.md`).

### 7.2 Freeze gate — `_FreezeGateMixin`

> **Superseded by §0.2.** The ``_FreezeGateMixin`` class below is not
> implemented; the freeze check is a plain helper
> (``_freeze_redirect_or_none``) called explicitly from the 2 views
> that need the preflight. The authoritative lock-then-recheck
> protocol is in §0.1.

Three mutating views need the same check:
`StageEntryCreateView`, `StageEntryUpdateView`, `StageEntryDeleteView`.
(Withdraw/Activate and Unfreeze are *always* allowed;
BulkCopy has its own inline check with a messages banner.)

```python
class _FreezeGateMixin:
    """Block create/edit/delete once any entry in the stage is frozen.

    Composed AFTER HostRequiredMixin + _StageScopedMixin so the role
    and visibility checks run first (leaking 'stage is frozen' to
    non-hosts would be an information disclosure).
    """

    def dispatch(self, request, *args, **kwargs):
        response = super().dispatch(request, *args, **kwargs)
        return response  # see _check() below

    def _check_freeze(self):
        if self.get_stage().entries.filter(frozen_at__isnull=False).exists():
            messages.error(
                self.request,
                "This stage is frozen. Withdraw teams instead, or use "
                "'Unfreeze' if you intend to regenerate fixtures.",
            )
            return redirect(
                "tournament:entry_list",
                slug=self.tournament.slug,
                abbrev=self.get_league().abbrev,
                pk=self.get_stage().pk,
            )
        return None

    def get(self, request, *args, **kwargs):
        redirect_response = self._check_freeze()
        return redirect_response or super().get(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        redirect_response = self._check_freeze()
        return redirect_response or super().post(request, *args, **kwargs)
```

Composition order for a mutating view:
`class X(HostRequiredMixin, _StageScopedMixin, _FreezeGateMixin, ...):`.
`HostRequiredMixin.dispatch()` runs first (auth + role); then
`_FreezeGateMixin.get/post()` runs before the base CBV's verb handler.

**Why not check in `dispatch`?** Dispatch redirects would also catch
HEAD/OPTIONS, which should continue to 200. Checking in `get` / `post`
scopes the redirect to verbs the user actually uses.

### 7.3 Update-view: `group`/`seed` post-freeze behavior

The update view is *never* reached post-freeze because of the freeze
gate above — the redirect back to the list page is simpler than
conditionally rendering a read-only form. Template-level gating on
the list page's "Edit" button (hidden when `is_frozen`) completes
the lockout. Test #23 asserts the dispatch-level redirect.

### 7.4 Auditlog registration

Append to `core/models.py`:

```python
auditlog.register(StageEntry)
```

This captures every `StageEntry.save()` — including the unfreeze
loop, the withdraw/activate flips, the per-row create from the
regular create view. `bulk_create` in `StageEntryBulkCopyView`
bypasses auditlog (§6.6 — deliberate deviation).

### 7.5 Template gating (`league_detail.html`)

Add two changes to the existing `templates/league/detail.html` stage
rows:

1. "Manage entries" button linking to `entry_list` (always visible —
   read-gated by the target view).
2. Host-only, conditional on `stage.has_frozen_entries`:
   an "Unfreeze" button POSTing to `stage_unfreeze`.

To avoid an N+1 on the stage list, annotate the queryset in
`LeagueDetailView`:

```python
ctx["stages"] = self.get_league().stages.annotate(
    has_frozen_entries=models.Exists(
        StageEntry.objects.filter(
            stage=models.OuterRef("pk"), frozen_at__isnull=False
        )
    )
).order_by("order")
```

Existing test coverage on `league_detail` is extended with one
assertion each: the "Manage entries" link is rendered, and the
unfreeze button is hidden when no frozen entries exist (test #24).

---

## 8. Templates

All new under `templates/stage_entry/`.

### 8.1 `list.html`

Extends `base.html`. Breadcrumb trail:
Tournament → League → Stage → Entries.

- Table: `#`, `Team`, `Country`, `Group`, `Seed`, `Status`, `Actions`.
- Row actions (host-only, conditional on `is_frozen`):
  - Pre-freeze + active: Edit, Withdraw, Remove
  - Pre-freeze + withdrawn: Edit, Activate, Remove
  - Post-freeze + active: Withdraw (only)
  - Post-freeze + withdrawn: Activate (only)
  - `advanced` / `eliminated` rows: no actions (display-only, set by
    #20's pipeline)
- Top bar (host-only):
  - Pre-freeze: "Add team" link, "Copy from league" form-button
  - Post-freeze: banner "Stage is frozen" + "Unfreeze" form-button
- Uses `countries` template tag for the country column (same as
  `team/list.html`).

### 8.2 `form.html`

Extends `base.html`. Reuses the `core/templates/includes/form.html`
partial (same as `team/form.html` if that exists; otherwise inline
a standard Django form render).

### 8.3 `delete.html`

Extends `base.html`. Single-button confirmation (no typed-entry
gate; pre-freeze deletes are recoverable via re-add). Shows team
name and status for context.

---

## 9. Tests

Coverage expectation follows the existing pattern:
`core/tests/test_stage_entry_views.py` (new file) + small extensions
to `core/tests/test_league_views.py` for the league-detail template
changes.

### 9.1 Form tests (`test_stage_entry_forms.py`, new file)

1. `StageEntryForm` with no `stage=` raises `TypeError`.
2. Team picker narrowed to `stage.league.teams`.
3. Team picker on create excludes teams already entered in the stage.
4. Update form drops the `team` field entirely — entry identity is
   immutable; swapping the team means delete + re-create. (The
   spec originally called for including the current team in the
   picker on update; the implementation took the stricter route.)
5. `form.save()` pins `stage`; missing `team` → validation error.
6. Duplicate `(stage, team)` at validation surfaces as a form error
   on `__all__` (the unique validator), not a 500.

### 9.2 View tests (`test_stage_entry_views.py`, new file)

**List view (3 tests)**
7. Anonymous can GET list for a public tournament (200).
8. Anonymous on a private tournament gets 404 (no leak).
9. Host sees "Add team" / "Copy" / per-row action buttons; anonymous
   does not.

**Create (3 tests)**
10. Host POST creates a new `StageEntry` and redirects to list.
11. Editor POST returns 403 (Phase 1 policy).
12. Cross-league team submitted → form error (happens via queryset
    narrowing, so reject with a field error).

**Update (3 tests)**
13. Host POST edits `group` / `seed` and persists.
14. URL tampering: edit `eid=X` under wrong stage pk → 404.
15. POST cannot change `team` (field absent from the update form).

**Delete (3 tests)**
16. Host POST on pre-freeze entry deletes row, redirects.
17. Host POST on frozen-stage entry renders delete page with
    `delete_error`, row preserved.
18. Raw HTTP `DELETE` returns 405 (http_method_names strip).

**Withdraw / Activate (3 tests)**
19. Host POST on active entry flips status to `withdrawn`.
20. Host POST on withdrawn entry re-activates to `active`.
21. Host POST on `advanced` entry → no-op + info banner
    (cannot override pipeline-set states).

**Bulk copy (3 tests)**
22. Host POST with 4 teams in league, 0 entries → creates 4 entries.
23. Re-POST is idempotent — still 4 entries, no exception.
    Already-entered teams are skipped.
24. Frozen stage → messages banner, no new rows, 302 to list.

**Unfreeze + freeze gate (5 tests)**
25. Post-freeze create GET → 302 to list + messages banner.
26. Post-freeze update GET → 302 to list + messages banner.
27. Post-freeze delete POST → delete page with `delete_error`.
28. Host POST on unfreeze: clears `frozen_at` on all entries, emits
    per-row auditlog entries with `changes.frozen_at = [iso, None]`.
29. Unfreeze on a not-frozen stage is a benign no-op (still 200/302
    + "nothing to unfreeze" banner).

**Permissions (4 tests)**
30. Editor GET list → 200 (read allowed).
31. Editor POST any mutate view → 403.
32. Anonymous POST → 302 to login (private) or 403 (public).
33. URL tampering: stage `pk` under wrong league `abbrev` → 404.

### 9.3 League-detail extensions (`test_league_views.py` extension)

34. League detail page renders "Manage entries" link for each stage.
35. Stages without frozen entries do not render the "Unfreeze"
    button, even for hosts.
36. When a stage has a frozen entry, the unfreeze button appears for
    hosts and is hidden from editors / anonymous.

### 9.4 Auditlog (`test_stage_entry_views.py`)

37. Creating a `StageEntry` via the create view produces one
    `LogEntry` with `action=create`.
38. Withdrawing an entry produces one `LogEntry` with
    `action=update` and `changes.status = ["active", "withdrawn"]`.
39. Bulk copy produces **zero** `LogEntry` rows (documents the
    deliberate `bulk_create` deviation from §6.6).
40. Unfreezing N entries produces N `LogEntry` rows with
    `changes.frozen_at = [iso, None]`.

Target: ~30–40 tests; existing pattern for this codebase (team /
venue CRUD each run around 25–35).

---

## 10. Migrations

No new migrations. `core.StageEntry` already exists from #7. The
single schema-adjacent change is registering the model with
`django-auditlog`, which emits no DDL.

---

## 11. File changes summary

| File | Change |
|---|---|
| `core/stage_entry_views.py` | **New** — 7 view classes + ``_lock_stage_for_write`` / ``_freeze_redirect_or_none`` / ``_flip_entry_status`` helpers (see §0 for the helper-function refactor) |
| `core/mixins.py` | Add `_StageScopedMixin` |
| `core/forms.py` | Add `StageEntryForm` |
| `core/models.py` | Add `auditlog.register(StageEntry)` |
| `core/tournament_urls.py` | Add 8 new URL routes |
| `core/league_views.py` | Annotate stages queryset with `has_frozen_entries` |
| `templates/stage_entry/list.html` | **New** |
| `templates/stage_entry/form.html` | **New** |
| `templates/stage_entry/delete.html` | **New** |
| `templates/league/detail.html` | Add "Manage entries" + conditional "Unfreeze" buttons |
| `core/tests/test_stage_entry_forms.py` | **New** — ~6 tests |
| `core/tests/test_stage_entry_views.py` | **New** — ~30 tests |
| `core/tests/test_league_views.py` | Extend with 3 template-gating tests |

No other files touched; no soccer-app changes.

---

## 12. Parent-spec deviations and hand-offs

- **"Populate from source stage standings" button not shipped** — see
  §1. Hand-off: update issue #25 body (or add a comment) pointing
  back to this spec so the follow-up knows the UI slot is reserved
  next to "Copy from league" on the list template.
- **`bulk_create` in `StageEntryBulkCopyView` bypasses `django-
  auditlog`** — §6.6. Flagged in tests (#39) and documented in the
  view docstring. Can be swapped to a per-row create loop if #38's
  audit UI needs the granularity.
- **Withdraw is a pure status flip** — §5.1's forfeit/cancel logic
  lands with #16 once `Match` exists. Documented inline on
  `StageEntryWithdrawView`.
- **`frozen_at` writing is not in scope** — #20 writes it. #14 ships
  only the enforcement + escape hatch.
- **`StageUnfreezeView` uses a per-row `save()` loop, not
  `QuerySet.update()`** — §6.7. Trades a single SQL statement for
  full auditlog coverage; at ≤32 entries per stage the perf cost is
  negligible.
- **Re-activation of `advanced`/`eliminated`** is refused via a UI
  banner rather than a 403 — these states are set by #20's pipeline
  and may carry implicit match/standings invariants we cannot yet
  validate. Conservative default: no override.

---
