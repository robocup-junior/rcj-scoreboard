# Match reopen endpoint + editor toast notification (#29)

> **Status: historical.** This spec captures the design at brainstorm
> time. Four rounds of codex review drove material changes during
> implementation — audit tagging moved from a synthetic ``changes``
> key to ``LogEntry.additional_data``; the two-view split collapsed to
> one ``MatchReopenView``; ``ReopenOutcome`` lost ``ok`` and ``match``
> fields; ``PendingToast.level`` became a ``TextChoices`` with a DB
> ``CheckConstraint`` and a sanitation migration; toast delivery is
> now per-row CAS-claimed, capped at 50/request; propagation runs
> post-commit with a required ``expected_feeder_version`` staleness
> guard; the reopen service uses ``atomic(durable=True)`` and the view
> opts out of ``ATOMIC_REQUESTS``. Read the code for the current shape
> — this document is kept for the design-rationale trail, not as a
> truth source for the implementation.

## Context

Closes the #27 / #28 loop for host interventions. When an editor's
submitted result turns out to be wrong, a host needs a single explicit,
audit-logged step that returns the match to `scheduled` and tells the
original reporter to re-enter it. Today there is no such path: the state
machine blocks `completed → scheduled` (`soccer/models.py:591-594`), and
the existing terminal-match edit view already points at the reopen
endpoint without providing one (`soccer/views.py:242-247`).

Spec references:
- §5.2 state machine — `completed → scheduled` and `forfeited → completed` are
  blocked and require the reopen path.
- §9.7 editor/host collaboration — the in-app toast wording and UX.
- §12.2a companion endpoint — the API shape (this issue delivers the HTML
  half; #36 wraps the same service for the API).

This design covers **#29 only**. The API endpoint (#36) reuses the
service function built here; the auditlog tag vocabulary lands formally
in #38. No protest/dispute workflow (Phase 3+).

## Goals

1. A host-only HTML endpoint that reopens a `{completed, forfeited}`
   match, clears result fields, bumps version, audit-logs the event.
2. An in-app toast delivered to the original `reported_by` on their next
   authed request, per the spec wording.
3. A reusable `reopen_match` service so #36 can call it unchanged.
4. Optimistic-lock behavior identical to other match writes in the
   codebase, so the HTML and future API paths behave the same under
   concurrency.

## Non-goals

- Dispute / protest status (Phase 3+, per #29 "out of scope").
- API endpoint surface — #36 delivers that on top of this service.
- Host-facing audit UI — #40.
- Formal auditlog action taxonomy — #38 defines the tag vocabulary; this
  ticket emits a detectable needle that #38 can later formalise.
- Retention / purge of delivered toasts — out of scope; a future
  management command handles this.

## Architecture

### Data model — `core.PendingToast`

The toast mechanism has to deliver a flash to a user who did not make
the current request. `django.contrib.messages` cannot do this: its
storage is session-scoped by design (the `add_message(request, ...)`
call resolves to `request.session` under both the session and the
fallback-cookie backends).

Candidates evaluated:
- `django-user-messages` (matthiask) — a near-perfect fit, ~120 LOC,
  maintained, integrates transparently with `{{ messages }}`. Rejected
  to keep the dependency footprint small on a project that targets
  newest stable Django/Python; the model is small enough to own.
- `django-notifications-hq` — wrong shape (activity-stream with its own
  UI, unread counts, JSON feed). Not a flash.
- `django-stored-messages` — abandoned (2016).

**Follow-up:** open an issue to consider packaging `core.PendingToast`
+ context processor as a reusable library once the shape stabilises.

Model (in `core/models.py` alongside `User`/`Tournament`/`RegionAdmin`):

```python
class PendingToast(models.Model):
    recipient = models.ForeignKey(
        "core.User", on_delete=models.CASCADE, related_name="pending_toasts",
    )
    level = models.CharField(max_length=16)   # maps to messages levels
    text = models.TextField()                  # rendered as-is in the alert
    created_at = models.DateTimeField(auto_now_add=True)
    delivered_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["recipient", "delivered_at"])]
```

Notes:
- `level` is a plain `CharField` so producers can set it without
  importing `django.contrib.messages` constants. The context processor
  maps `"info" | "success" | "warning" | "error"` to the framework's
  integer levels; unknown strings fall back to `INFO`.
- `delivered_at` is a "shown at least once" marker. A delivered row is
  inert from then on; we keep it as a short audit tail, purged later by
  an out-of-scope management command.
- `on_delete=CASCADE` so deleting a user clears their queue.
- No `sender` / `tournament` / `match` FKs. The `text` is rendered at
  produce-time; the model stays generic. Future callers that need
  structured context can extend it.

### Toast delivery — `core.context_processors.pending_toasts`

Registered in `TEMPLATES["OPTIONS"]["context_processors"]` alongside the
existing `core.context_processors.nav`:

```python
_LEVEL_MAP = {
    "info": messages.INFO,
    "success": messages.SUCCESS,
    "warning": messages.WARNING,
    "error": messages.ERROR,
}

def pending_toasts(request):
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {}
    rows = list(
        PendingToast.objects
        .filter(recipient=user, delivered_at__isnull=True)
        .order_by("created_at")
    )
    for row in rows:
        messages.add_message(
            request,
            _LEVEL_MAP.get(row.level, messages.INFO),
            row.text,
        )
    if rows:
        PendingToast.objects.filter(pk__in=[r.pk for r in rows]).update(
            delivered_at=timezone.now()
        )
    return {}
```

Properties:
- Single `SELECT` + at most one `UPDATE` per request, indexed on
  `(recipient, delivered_at)`.
- Returns `{}`; the side effect is the `messages.add_message` calls,
  which the existing `base.html:77-86` block renders via the standard
  Django messages framework. **No template changes.**
- Idempotent under races: a concurrent second request would at worst
  render the toast twice, never lose it.
- Unknown `level` string falls back to `INFO` so a bad producer cannot
  500 a page.
- JSON endpoints that do not render a template still drain the queue
  via the context processor, but since `base.html` is not rendered the
  user does not see it. That is correct behavior — the editor's next
  HTML page load delivers it.

### Reopen service — `soccer/services/match_reopen.py`

One public function, shared with #36:

```python
@dataclass
class ReopenOutcome:
    ok: bool
    match: Match
    reason: str | None = None            # "terminal_mismatch" | "version_mismatch"
    toast_queued: bool = False
    propagation_failed: bool = False


def reopen_match(*, match: Match, actor: User, submitted_version: int) -> ReopenOutcome:
    ...
```

Behavior:

1. **Status pre-check.** If `match.status not in {COMPLETED, FORFEITED}` →
   return `ok=False, reason="terminal_mismatch"`. `CANCELLED` and
   `WITHDRAWN_FORFEIT` are not reopenable in v1.
2. **CAS update** inside `transaction.atomic()`:

   ```python
   Match.objects.filter(
       pk=match.pk,
       version=submitted_version,
       status__in=[Match.Status.COMPLETED, Match.Status.FORFEITED],
   ).update(
       status=Match.Status.SCHEDULED,
       home_goals=None, away_goals=None,
       home_points=None, away_points=None,
       reported_by=None, reported_at=None,
       comment="",
       version=F("version") + 1,
       updated_at=timezone.now(),
   )
   ```

   Zero rows → `ok=False, reason="version_mismatch"`. The `status__in`
   filter on the `.filter(...)` clause is belt-and-braces: if the row
   flipped out of a reopenable status between the pre-check and the CAS,
   the update still refuses rather than silently overwrite an unrelated
   state.
3. **Audit log entry** (per #38 AC "Match reopen events emit a distinct
   `LogEntry` tagged `action=reopen` (detectable via change-message
   inspection)"). Emitted explicitly because `QuerySet.update()`
   bypasses `auditlog`'s signal. Uses
   `LogEntry.objects.log_create(match, action=UPDATE, actor=actor,
   changes={...})`, and the `changes` dict carries both the real field
   transitions built from the pre-CAS snapshot AND a synthetic
   `"__action__": ["", "reopen"]` marker. The marker is detectable today
   by `changes_dict["__action__"][1] == "reopen"`; #38 can formalise
   the tag scheme later without a data migration.
4. **Toast queue** — create a `PendingToast` when:
   - `reported_by_id` was non-NULL pre-CAS, AND
   - `reported_by_id != actor.id`.

   Level `"warning"`. Text format (spec §9.7 wording):

   ```
   Match {match.code} was reopened by {actor.email} ({hh:mm}). Needs re-submission.
   ```

   `hh:mm` is the reopen time rendered in the tournament's IANA timezone
   via the same `zoneinfo.ZoneInfo(tournament.timezone)` pattern the
   results-entry grid uses, with a UTC fallback on `ZoneInfoNotFoundError`
   and a `logger.warning` (consistent with
   `MatchResultsEntryView.get:554-568`).
5. **Suppressions.**
   - `reported_by` is NULL (should be impossible for
     `{completed, forfeited}` but `QuerySet.update` bypasses
     validation): reopen succeeds, no toast, `logger.warning` logs the
     anomaly.
   - `reported_by == actor`: reopen succeeds, no toast. The host already
     knows what they did.
6. **Downstream placeholder clear.** Call
   `resolve_downstream_placeholders_best_effort(match, actor=actor)` —
   same helper the normal write paths use
   (`soccer/views.py:391, 699`). A now-`scheduled` feeder clears any
   downstream slots it had resolved, matching the documented behavior
   at `soccer/fixtures/resolve.py:172`. Failure sets
   `propagation_failed=True` on the outcome; the reopen itself still
   stands.
7. **Refresh** `match` in place and return.

All of CAS + audit log + toast + propagation happen inside one
`transaction.atomic()` block. Either the whole reopen lands or nothing
does — the invariant "if the row shows `scheduled`, the toast row (if
applicable) exists and the audit entry exists" holds.

### HTML endpoint — `MatchReopenConfirmView` + `MatchReopenView`

Two views, mirroring the existing two-step confirm pattern used by
`tournament/delete.html` and `league/delete.html` in this codebase. New
URLs in `soccer/urls.py`:

```python
path(
    "matches/<str:code>/reopen/confirm/",
    views.MatchReopenConfirmView.as_view(),
    name="match_reopen_confirm",
),
path(
    "matches/<str:code>/reopen/",
    views.MatchReopenView.as_view(),
    name="match_reopen",
),
```

Both views use `HostRequiredMixin` from `core.mixins` — editors return
403 via the existing mixin contract
(`core/mixins.py:145-149`). Region admins and site admins pass the
`can_edit_tournament` predicate and are allowed.

`MatchReopenConfirmView` (GET-only):
- Fetches the match scoped to `self.tournament`.
- Returns a redirect with a warning flash if status is not
  `{COMPLETED, FORFEITED}` (narrow race window between button click
  and GET).
- Renders `soccer/match_reopen_confirm.html` with `tournament`, `match`,
  and `conflict=False`.

`MatchReopenView` (POST-only):
- Parses `version` from the POST; on parse failure, re-renders the
  confirm page with `conflict=True` (banner: "Session expired, please
  retry").
- Calls `reopen_match(match=..., actor=request.user,
  submitted_version=...)`.
- Dispatch:

  | `reason` | Response |
  |---|---|
  | `None` (ok) | `302` to `tournament:dashboard`. Success flash: `"Match {code} reopened."`. Plus a warning flash when `propagation_failed`. Plus an info flash `"Editor notified."` when `toast_queued` (host-side feedback only; does not affect the editor's toast). |
  | `"terminal_mismatch"` | Flash warning, `302` to `tournament:dashboard`. |
  | `"version_mismatch"` | Re-render confirm page with `conflict=True` and `status=409`. |

CSRF handled by Django's standard `{% csrf_token %}` in the form. No
JavaScript required.

A "Reopen" button is added to `match_edit_terminal.html`, shown only
when:
- `match.status in {COMPLETED, FORFEITED}` (not `CANCELLED` /
  `WITHDRAWN_FORFEIT`), AND
- `can_edit_tournament(request.user, tournament)` is true.

`MatchEditView.get` passes `can_reopen` in the template context for
this; the predicate is cached there to avoid a second check from the
template.

### Confirm template — `soccer/match_reopen_confirm.html`

New template, minimal. Matches `match_edit_terminal.html` visually so
the host sees a continuation of the terminal view.

Structure:
- Heading: `{{ match.code }}` + league/stage subline.
- `{% include "soccer/_match_edit_meta.html" %}` for venue/schedule.
- Warning banner (`.alert-warning`): three short lines.
  1. "You are about to reopen this match."
  2. "Goals and points will be cleared; the match returns to scheduled status."
  3. Conditional: "The editor who entered the original result
     ({{ match.reported_by.email }}) will be notified on their next
     page load." — rendered when `reported_by` exists and is not the
     current user.
- Read-only snapshot table: current status, home/away goals, home/away
  points, comment — same shape as `match_edit_terminal.html`.
- 409 banner (conditional on `conflict=True`): "This match was updated
  by someone else since you opened this page. Refresh and try again."
- Form (`method="post"`):
  - Action: `{% url 'soccer:match_reopen' slug=tournament.slug code=match.code %}`.
  - `{% csrf_token %}`.
  - Hidden `<input type="hidden" name="version" value="{{ match.version }}">`.
  - Buttons: primary `.btn-danger` labelled "Reopen match"; plain
    `.btn-outline-secondary` "Cancel" link back to `soccer:match_edit`.

## Failure modes

- **Host clicks reopen twice fast** (rare but possible): the second POST
  hits a CAS miss (version already bumped) → `409` re-render. No double
  reopen.
- **Two hosts reopen the same match concurrently**: same — the loser
  gets a `409` re-render.
- **Editor is reading a stale edit form at the time of reopen**: their
  next submit already hits the existing terminal-match check
  (`soccer/views.py:229-248`) and is redirected with the "must reopen"
  flash — unchanged.
- **Toast producer fails mid-reopen**: the whole reopen is in one
  `transaction.atomic()` — the CAS rolls back with the toast.
- **Downstream propagation fails**: the feeder reopen stands; the host
  sees a warning flash. Same degradation policy as the normal write
  paths.
- **Context processor races with two requests from the same user**: at
  worst the toast renders twice. Acceptable; the underlying data is
  consistent.

## Migration impact

- One new model: `core.PendingToast` → one migration.
- No changes to existing models. `Match` / `User` / `Tournament` are
  untouched.
- Settings change: add `core.context_processors.pending_toasts` to
  `TEMPLATES["OPTIONS"]["context_processors"]`.

## Testing strategy

Two new test files.

`core/tests/test_pending_toasts.py` — covers the toast primitive:
- Model defaults, CASCADE on recipient delete, `__str__`.
- Context processor: anonymous no-op; no-rows no-`UPDATE`; drain-and-mark;
  cross-user isolation; unknown level falls back to `INFO`; redirect path
  still delivers via session-persisted messages.

`soccer/tests/test_match_reopen.py` — covers reopen end-to-end:
- Permissions: host / region admin succeed, editor 403, anonymous
  redirect to login.
- State machine: reopen from `COMPLETED` / `FORFEITED` succeeds;
  `SCHEDULED` / `CANCELLED` / `WITHDRAWN_FORFEIT` rejected.
- Optimistic lock: stale `version` → 409 with banner; missing `version`
  → same; concurrent double reopen → second 409s cleanly.
- Toast delivery: queued for Alice when host reopens Alice's match;
  Alice's next HTML request renders it; subsequent request shows
  nothing; host self-reopen creates no toast; NULL `reported_by`
  suppresses toast and logs a warning.
- Audit log: one `LogEntry` with `actor=host`, the `__action__` needle
  plus real field transitions.
- Downstream propagation: SE feeder reopen clears a previously-resolved
  downstream slot; propagation failure (patched) does not fail the
  reopen but raises a host-visible warning flash.
- Confirm-page render: GET as host renders the hidden version and the
  "editor notified" line when applicable; GET as editor returns 403.

No JavaScript tests (no JS shipped).

## Follow-ups (separate issues)

- Consider packaging `core.PendingToast` + its context processor as a
  reusable mini-library (alternative to adopting `django-user-messages`
  as an external dep later).
- `#36` API reopen endpoint — will call `reopen_match` unchanged.
- `#38` auditlog taxonomy — formalise the `action=reopen` tag scheme;
  this ticket's `__action__` change-key marker is the stopgap.
- A management command to purge delivered `PendingToast` rows older
  than N days.
