# Match reopen endpoint + editor toast notification — Implementation Plan

> **Status: historical.** This plan was written before implementation
> began and reflects the original task breakdown. Four rounds of
> codex-exec review during implementation pushed the design in
> several directions the plan did not anticipate (see the companion
> spec's Status banner for the concrete drift). The plan is preserved
> for the design-rationale trail. Do not execute it against the
> current codebase.

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the host-only HTML reopen flow for completed/forfeited matches, with a `PendingToast`-backed cross-user notification that reaches the original reporter on their next page load.

**Architecture:** A new `core.PendingToast` model + context processor bridges `django.contrib.messages` across users. A `soccer.services.match_reopen.reopen_match` service encapsulates the CAS update, auditlog emission, toast queue, and downstream placeholder clear. Two HTML views (`MatchReopenConfirmView` GET, `MatchReopenView` POST) sit on top, matching the existing `tournament/delete.html` two-step confirm pattern and gated by `HostRequiredMixin`.

**Tech Stack:** Django 6.x, pytest + pytest-django, factory-boy, django-auditlog. No new runtime dependencies.

**Spec:** `docs/superpowers/specs/2026-04-23-match-reopen-design.md`.

---

## File structure

**Create:**
- `core/models.py` — add `PendingToast` model (append; do not split the file).
- `core/migrations/0011_pendingtoast.py` — autogen.
- `core/context_processors.py` — add `pending_toasts` function alongside existing `nav`.
- `core/tests/test_pending_toasts.py` — tests for the model + context processor.
- `soccer/services/match_reopen.py` — `ReopenOutcome` dataclass + `reopen_match` function.
- `soccer/tests/test_match_reopen.py` — end-to-end reopen tests.
- `templates/soccer/match_reopen_confirm.html` — confirm page.

**Modify:**
- `rcj_scoreboard/settings.py:69-75` — register `core.context_processors.pending_toasts` in `TEMPLATES[0]["OPTIONS"]["context_processors"]`.
- `soccer/views.py` — add `MatchReopenConfirmView` + `MatchReopenView`; set `can_reopen` in `MatchEditView.get` context.
- `soccer/urls.py` — add two URL patterns for reopen.
- `templates/soccer/match_edit_terminal.html` — add Reopen button gated by `can_reopen`.

**Do not touch:** `soccer/models.py`, `soccer/fixtures/resolve.py`, existing migrations, `core/mixins.py`.

---

## Task 1: Add `PendingToast` model

**Files:**
- Modify: `core/models.py` (append a new class at the end of the file)
- Create: `core/migrations/0011_pendingtoast.py` (autogen)
- Create: `core/tests/test_pending_toasts.py`

### Step 1: Write the failing model tests

- [ ] Create `core/tests/test_pending_toasts.py` with only the model tests for now (context-processor tests come in Task 2):

```python
"""Tests for the PendingToast model and context processor (#29)."""

import pytest

from core.models import PendingToast
from core.tests.factories import UserFactory

pytestmark = pytest.mark.django_db


class TestPendingToastModel:
    def test_create_defaults(self):
        user = UserFactory()
        toast = PendingToast.objects.create(
            recipient=user, level="warning", text="hello"
        )
        assert toast.delivered_at is None
        assert toast.created_at is not None
        assert toast.recipient == user
        assert toast.level == "warning"
        assert toast.text == "hello"

    def test_cascade_on_recipient_delete(self):
        user = UserFactory()
        PendingToast.objects.create(recipient=user, level="info", text="bye")
        user.delete()
        assert PendingToast.objects.count() == 0

    def test_str_contains_recipient_and_level(self):
        user = UserFactory()
        toast = PendingToast.objects.create(
            recipient=user, level="warning", text="hello"
        )
        s = str(toast)
        assert user.email in s
        assert "warning" in s
```

### Step 2: Run the tests and verify they fail

- [ ] Run:

```bash
uv run pytest core/tests/test_pending_toasts.py -v
```

Expected: ImportError / AttributeError on `from core.models import PendingToast`.

### Step 3: Add the model

- [ ] Append to `core/models.py` (end of file, after the final existing class):

```python
class PendingToast(models.Model):
    """Cross-user flash toast, drained on the recipient's next authed
    request by :func:`core.context_processors.pending_toasts`.

    Producers set ``level`` to one of ``"info" | "success" | "warning"
    | "error"``; the context processor maps unknown values to
    ``messages.INFO`` so a mis-typed producer never 500s a page.

    ``delivered_at`` is a "shown at least once" marker, not an
    acknowledgement. Delivered rows are kept for a short audit tail and
    purged later by an out-of-scope management command.
    """

    recipient = models.ForeignKey(
        "core.User",
        on_delete=models.CASCADE,
        related_name="pending_toasts",
    )
    level = models.CharField(max_length=16)
    text = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)
    delivered_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["recipient", "delivered_at"])]

    def __str__(self):
        return f"PendingToast({self.recipient.email}, {self.level}, created={self.created_at:%Y-%m-%d %H:%M})"
```

Note: `models.Model` and `models` are already imported in `core/models.py`. Do not add duplicate imports.

### Step 4: Generate the migration

- [ ] Run:

```bash
uv run python manage.py makemigrations core --name pendingtoast
```

Expected: creates `core/migrations/0011_pendingtoast.py`.

### Step 5: Run the tests and verify they pass

- [ ] Run:

```bash
uv run pytest core/tests/test_pending_toasts.py -v
```

Expected: all three tests pass.

### Step 6: Commit

- [ ] Run:

```bash
git add core/models.py core/migrations/0011_pendingtoast.py core/tests/test_pending_toasts.py
git commit -F - <<'EOF'
feat(core): #29 add PendingToast model

The match reopen flow (#29) needs a flash-style toast that reaches a
user who did not make the current request (the editor gets notified
when a host reopens their match). django.contrib.messages is
session-scoped and cannot do this, so PendingToast is the minimal
bridge: a recipient FK, a level string, the already-rendered text, and
a delivered_at marker that the context processor sets once the toast
has rendered through the standard messages template block.

- Model mirrors django.contrib.messages shape loosely (level as a
  string so producers do not need to import the messages constants).
- CASCADE on recipient: deleting a user clears their queue cleanly.
- Index on (recipient, delivered_at) keeps the drain query cheap on a
  large, mostly-delivered queue.
EOF
```

---

## Task 2: Add `pending_toasts` context processor

**Files:**
- Modify: `core/context_processors.py`
- Modify: `rcj_scoreboard/settings.py:69-75`
- Modify: `core/tests/test_pending_toasts.py` (add context-processor tests)

### Step 1: Write the failing context-processor tests

- [ ] Append to `core/tests/test_pending_toasts.py`:

```python
from django.contrib.auth.models import AnonymousUser
from django.contrib.messages import get_messages
from django.test import RequestFactory
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware

from core.context_processors import pending_toasts


def _prepared_request(user):
    """Build a GET request with session + messages middleware primed.

    The messages framework needs `request.session` and `request._messages`
    populated; both run via middleware in normal request handling.
    """
    request = RequestFactory().get("/")
    SessionMiddleware(lambda r: None).process_request(request)
    request.session.save()
    MessageMiddleware(lambda r: None).process_request(request)
    request.user = user
    return request


class TestPendingToastContextProcessor:
    def test_anonymous_request_returns_empty(self):
        request = RequestFactory().get("/")
        request.user = AnonymousUser()
        assert pending_toasts(request) == {}

    def test_request_with_no_rows_is_noop(self):
        user = UserFactory()
        request = _prepared_request(user)
        pending_toasts(request)
        assert list(get_messages(request)) == []

    def test_undelivered_rows_render_and_mark_delivered(self):
        user = UserFactory()
        t1 = PendingToast.objects.create(recipient=user, level="warning", text="first")
        t2 = PendingToast.objects.create(recipient=user, level="info", text="second")
        request = _prepared_request(user)
        pending_toasts(request)
        rendered = [str(m) for m in get_messages(request)]
        assert rendered == ["first", "second"]
        t1.refresh_from_db()
        t2.refresh_from_db()
        assert t1.delivered_at is not None
        assert t2.delivered_at is not None

    def test_delivered_rows_do_not_re_render(self):
        user = UserFactory()
        PendingToast.objects.create(
            recipient=user, level="info", text="old", delivered_at="2026-01-01T00:00Z"
        )
        request = _prepared_request(user)
        pending_toasts(request)
        assert list(get_messages(request)) == []

    def test_unknown_level_falls_back_to_info(self):
        from django.contrib.messages import constants as message_constants
        user = UserFactory()
        PendingToast.objects.create(recipient=user, level="bogus", text="fallback")
        request = _prepared_request(user)
        pending_toasts(request)
        [m] = list(get_messages(request))
        assert m.level == message_constants.INFO
        assert str(m) == "fallback"

    def test_cross_user_isolation(self):
        alice = UserFactory()
        bob = UserFactory()
        PendingToast.objects.create(recipient=alice, level="warning", text="alice only")
        request = _prepared_request(bob)
        pending_toasts(request)
        assert list(get_messages(request)) == []
```

### Step 2: Run the tests and verify they fail

- [ ] Run:

```bash
uv run pytest core/tests/test_pending_toasts.py::TestPendingToastContextProcessor -v
```

Expected: ImportError on `from core.context_processors import pending_toasts`.

### Step 3: Add the context processor

- [ ] Append to `core/context_processors.py`:

```python
from django.contrib import messages
from django.contrib.messages import constants as message_constants
from django.utils import timezone

from core.models import PendingToast

_LEVEL_MAP = {
    "info": message_constants.INFO,
    "success": message_constants.SUCCESS,
    "warning": message_constants.WARNING,
    "error": message_constants.ERROR,
}


def pending_toasts(request):
    """Drain undelivered :class:`core.models.PendingToast` rows for the
    authed user and push them onto ``django.contrib.messages`` so the
    existing ``base.html`` messages block renders them unchanged.

    Returns an empty dict; the work is a side effect on ``messages``.
    Anonymous / unauthed requests are no-ops.

    Idempotent under races: a concurrent second request would at worst
    render a row twice, never lose it — the ``UPDATE`` covers the same
    primary keys both callers read.
    """
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {}
    rows = list(
        PendingToast.objects.filter(
            recipient=user, delivered_at__isnull=True
        ).order_by("created_at")
    )
    for row in rows:
        messages.add_message(
            request,
            _LEVEL_MAP.get(row.level, message_constants.INFO),
            row.text,
        )
    if rows:
        PendingToast.objects.filter(pk__in=[r.pk for r in rows]).update(
            delivered_at=timezone.now()
        )
    return {}
```

### Step 4: Register the context processor in settings

- [ ] Open `rcj_scoreboard/settings.py` and find the `TEMPLATES` block (starts at line 63). Within `TEMPLATES[0]["OPTIONS"]["context_processors"]`, add the new processor directly after the existing `core.context_processors.nav` entry:

Replace:

```python
                # core/context_processors.py for the exposed keys.
                "core.context_processors.nav",
```

with:

```python
                # core/context_processors.py for the exposed keys.
                "core.context_processors.nav",
                # #29 — drains cross-user PendingToast rows into the standard
                # django.contrib.messages queue so the existing base.html
                # `{% for message in messages %}` block renders them.
                "core.context_processors.pending_toasts",
```

### Step 5: Run the tests and verify they pass

- [ ] Run:

```bash
uv run pytest core/tests/test_pending_toasts.py -v
```

Expected: all tests in both classes pass.

### Step 6: Commit

- [ ] Run:

```bash
git add core/context_processors.py core/tests/test_pending_toasts.py rcj_scoreboard/settings.py
git commit -F - <<'EOF'
feat(core): #29 drain PendingToast rows via context processor

Previously a cross-user toast required a custom messages backend or a
session surgery on the recipient; this commit adds a tiny context
processor that reads PendingToast rows for the authed user and pushes
them onto django.contrib.messages so the existing base.html messages
block renders them with no template changes.

- Level strings map to messages constants via a small dict; unknown
  values fall back to INFO so a bad producer never 500s a page.
- Marks delivered_at in one UPDATE after the SELECT; indexed on
  (recipient, delivered_at) keeps the drain cheap.
- Registered in TEMPLATES right after `nav`; anonymous requests are a
  no-op before the DB is touched.
EOF
```

---

## Task 3: Write `reopen_match` service (pure-Python core)

**Files:**
- Create: `soccer/services/match_reopen.py`
- Create: `soccer/tests/test_match_reopen.py` (service-level tests first; view tests later)

### Step 1: Write the failing service tests

- [ ] Create `soccer/tests/test_match_reopen.py`:

```python
"""Tests for the match reopen service + HTML views (#29)."""

import logging
from datetime import timedelta
from unittest.mock import patch

import pytest
from auditlog.models import LogEntry
from django.utils import timezone

from core.models import PendingToast
from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from soccer.models import Match
from soccer.services.match_reopen import ReopenOutcome, reopen_match
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db


def _completed_match(reporter=None):
    """Seed a COMPLETED match with a reporter, bypassing the edit form.

    Uses .save() (not .update()) so version starts at a known value and
    auditlog's pre-existing signal does not interfere with the reopen
    assertion (auditlog's UPDATE entry from the save is a separate row
    from the reopen entry this test inspects)."""
    tournament = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=tournament)
    stage = StageFactory(league=league)
    home = TeamFactory(league=league)
    away = TeamFactory(league=league)
    match = MatchFactory(
        stage=stage, home_team=home, away_team=away, status=Match.Status.SCHEDULED
    )
    match.status = Match.Status.COMPLETED
    match.home_goals = 3
    match.away_goals = 1
    match.home_points, match.away_points = Match.auto_points_for(3, 1, tournament)
    match.reported_by = reporter or UserFactory()
    match.reported_at = timezone.now()
    match.save()
    match.refresh_from_db()
    return tournament, match


class TestReopenServiceHappyPath:
    def test_completed_match_becomes_scheduled(self):
        tournament, match = _completed_match()
        host = UserFactory()
        pre_version = match.version

        outcome = reopen_match(
            match=match, actor=host, submitted_version=pre_version
        )

        assert isinstance(outcome, ReopenOutcome)
        assert outcome.ok is True
        assert outcome.reason is None
        assert outcome.match.status == Match.Status.SCHEDULED
        assert outcome.match.home_goals is None
        assert outcome.match.away_goals is None
        assert outcome.match.home_points is None
        assert outcome.match.away_points is None
        assert outcome.match.reported_by is None
        assert outcome.match.reported_at is None
        assert outcome.match.comment == ""
        assert outcome.match.version == pre_version + 1

    def test_forfeited_match_becomes_scheduled(self):
        tournament, match = _completed_match()
        match.status = Match.Status.FORFEITED
        match.home_goals = None
        match.away_goals = None
        match.home_points = 0
        match.away_points = tournament.points_win
        match.save()
        match.refresh_from_db()

        host = UserFactory()
        outcome = reopen_match(match=match, actor=host, submitted_version=match.version)
        assert outcome.ok is True
        assert outcome.match.status == Match.Status.SCHEDULED


class TestReopenServiceRejections:
    @pytest.mark.parametrize(
        "status",
        [
            Match.Status.SCHEDULED,
            Match.Status.CANCELLED,
            Match.Status.WITHDRAWN_FORFEIT,
        ],
    )
    def test_non_reopenable_status(self, status):
        tournament, match = _completed_match()
        # Bypass state-machine validation via QuerySet.update so we can
        # seed arbitrary terminal/scheduled statuses for the test.
        Match.objects.filter(pk=match.pk).update(status=status)
        match.refresh_from_db()
        host = UserFactory()
        outcome = reopen_match(match=match, actor=host, submitted_version=match.version)
        assert outcome.ok is False
        assert outcome.reason == "terminal_mismatch"

    def test_stale_version_fails_with_conflict(self):
        tournament, match = _completed_match()
        host = UserFactory()
        outcome = reopen_match(
            match=match, actor=host, submitted_version=match.version + 99
        )
        assert outcome.ok is False
        assert outcome.reason == "version_mismatch"


class TestReopenServiceToast:
    def test_toast_queued_for_original_reporter(self):
        reporter = UserFactory()
        tournament, match = _completed_match(reporter=reporter)
        host = UserFactory()
        outcome = reopen_match(match=match, actor=host, submitted_version=match.version)
        assert outcome.toast_queued is True
        [toast] = PendingToast.objects.filter(recipient=reporter)
        assert toast.level == "warning"
        assert match.code in toast.text
        assert host.email in toast.text
        assert "re-submission" in toast.text.lower()

    def test_no_toast_when_host_is_reporter(self):
        host = UserFactory()
        tournament, match = _completed_match(reporter=host)
        outcome = reopen_match(match=match, actor=host, submitted_version=match.version)
        assert outcome.toast_queued is False
        assert PendingToast.objects.count() == 0

    def test_null_reported_by_logs_warning_and_skips_toast(self, caplog):
        tournament, match = _completed_match()
        # QuerySet.update bypasses the completed-needs-reported_by
        # invariant; simulates the defensive "impossible but possible"
        # branch the service must handle cleanly.
        Match.objects.filter(pk=match.pk).update(reported_by=None, reported_at=None)
        match.refresh_from_db()
        host = UserFactory()
        with caplog.at_level(logging.WARNING, logger="soccer.services.match_reopen"):
            outcome = reopen_match(match=match, actor=host, submitted_version=match.version)
        assert outcome.ok is True
        assert outcome.toast_queued is False
        assert PendingToast.objects.count() == 0
        assert any("reported_by" in rec.getMessage() for rec in caplog.records)


class TestReopenServiceAuditLog:
    def test_reopen_emits_distinct_auditlog_entry(self):
        tournament, match = _completed_match()
        host = UserFactory()
        pre_count = LogEntry.objects.filter(actor=host).count()
        reopen_match(match=match, actor=host, submitted_version=match.version)
        entries = LogEntry.objects.filter(actor=host)
        assert entries.count() == pre_count + 1
        entry = entries.order_by("-timestamp").first()
        changes = entry.changes_dict
        assert changes.get("__action__") == ["", "reopen"]
        assert "status" in changes
        assert changes["status"][1] == Match.Status.SCHEDULED
        assert changes["version"][1] == str(match.version + 1)
```

### Step 2: Run the tests and verify they fail

- [ ] Run:

```bash
uv run pytest soccer/tests/test_match_reopen.py -v
```

Expected: ImportError on `from soccer.services.match_reopen import ReopenOutcome, reopen_match`.

### Step 3: Write the service

- [ ] Create `soccer/services/match_reopen.py`:

```python
"""Match reopen service (#29).

Single public entry point :func:`reopen_match` — shared by the HTML
view in this ticket and the API endpoint in #36. Everything the HTML
view does *except* rendering lives here.

The CAS + audit log + toast + downstream propagation all run inside
one :func:`django.db.transaction.atomic` block so the invariant "if
the row shows scheduled, the toast exists (when applicable) and the
audit entry exists" holds.
"""

from __future__ import annotations

import logging
import zoneinfo
from dataclasses import dataclass

from auditlog.models import LogEntry
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from core.models import PendingToast, User
from soccer.fixtures import resolve_downstream_placeholders
from soccer.models import Match

logger = logging.getLogger(__name__)

# Fields snapshotted pre-CAS to build the auditlog diff. Deliberately
# narrower than MATCH_RESULT_AUDIT_FIELDS in soccer.views — reopen
# writes a fixed shape, so only these fields can change.
_REOPEN_AUDIT_FIELDS = (
    "status",
    "home_goals",
    "away_goals",
    "home_points",
    "away_points",
    "comment",
    "reported_by_id",
    "reported_at",
    "version",
    "updated_at",
)

_REOPENABLE_STATUSES = (Match.Status.COMPLETED, Match.Status.FORFEITED)


@dataclass
class ReopenOutcome:
    """Return value of :func:`reopen_match`.

    ``match`` is always the caller's ``match`` object; on success it has
    been refreshed from the DB in place. On a CAS miss it is unchanged.
    """

    ok: bool
    match: Match
    reason: str | None = None
    toast_queued: bool = False
    propagation_failed: bool = False


def reopen_match(
    *, match: Match, actor: User, submitted_version: int
) -> ReopenOutcome:
    """Reopen a completed/forfeited match.

    Returns a :class:`ReopenOutcome`. ``reason`` is:

    - ``"terminal_mismatch"`` when the match is not in a reopenable
      status (only completed/forfeited can be reopened in v1);
    - ``"version_mismatch"`` when the optimistic-lock CAS missed
      (someone else wrote to the row after the caller fetched it);
    - ``None`` on success.
    """
    if match.status not in _REOPENABLE_STATUSES:
        return ReopenOutcome(ok=False, match=match, reason="terminal_mismatch")

    tournament = match.stage.league.tournament
    pre_snapshot = {f: getattr(match, f) for f in _REOPEN_AUDIT_FIELDS}
    pre_reporter_id = match.reported_by_id

    with transaction.atomic():
        updated = Match.objects.filter(
            pk=match.pk,
            version=submitted_version,
            status__in=_REOPENABLE_STATUSES,
        ).update(
            status=Match.Status.SCHEDULED,
            home_goals=None,
            away_goals=None,
            home_points=None,
            away_points=None,
            reported_by=None,
            reported_at=None,
            comment="",
            version=F("version") + 1,
            updated_at=timezone.now(),
        )
        if updated != 1:
            return ReopenOutcome(ok=False, match=match, reason="version_mismatch")

        match.refresh_from_db()

        changes = {
            f: [str(pre_snapshot[f]), str(getattr(match, f))]
            for f in _REOPEN_AUDIT_FIELDS
            if pre_snapshot[f] != getattr(match, f)
        }
        # Synthetic marker — #38 will formalise the tag vocabulary. Any
        # consumer can detect a reopen today via
        # ``entry.changes_dict["__action__"][1] == "reopen"``.
        changes["__action__"] = ["", "reopen"]
        LogEntry.objects.log_create(
            match,
            action=LogEntry.Action.UPDATE,
            actor=actor,
            changes=changes,
        )

        toast_queued = _queue_reopen_toast(
            match=match,
            actor=actor,
            tournament=tournament,
            pre_reporter_id=pre_reporter_id,
        )

        propagation_failed = not _propagate_downstream(match, actor=actor)

    return ReopenOutcome(
        ok=True,
        match=match,
        toast_queued=toast_queued,
        propagation_failed=propagation_failed,
    )


def _queue_reopen_toast(*, match, actor, tournament, pre_reporter_id) -> bool:
    """Queue a PendingToast for the original reporter, if any.

    Returns ``True`` iff a row was created. Suppresses:
    - the defensive NULL-reporter branch (logs a warning);
    - the self-reopen branch (actor was also the reporter).
    """
    if pre_reporter_id is None:
        logger.warning(
            "Match %s reopened with NULL reported_by; no toast queued.",
            match.code,
        )
        return False
    if pre_reporter_id == actor.id:
        return False

    try:
        tz = zoneinfo.ZoneInfo(tournament.timezone)
    except zoneinfo.ZoneInfoNotFoundError:
        logger.warning(
            "Tournament %s has invalid timezone %r; using UTC for toast timestamp.",
            tournament.slug,
            tournament.timezone,
        )
        tz = zoneinfo.ZoneInfo("UTC")
    local_hhmm = timezone.now().astimezone(tz).strftime("%H:%M")

    text = (
        f"Match {match.code} was reopened by {actor.email} ({local_hhmm}). "
        f"Needs re-submission."
    )
    PendingToast.objects.create(
        recipient_id=pre_reporter_id,
        level="warning",
        text=text,
    )
    return True


def _propagate_downstream(match, *, actor) -> bool:
    """Run downstream placeholder resolution in its own atomic block.

    Matches the shape of
    :func:`soccer.views.resolve_downstream_placeholders_best_effort` but
    stays inside this module to keep the service self-contained. Returns
    ``True`` on success, ``False`` on any failure — callers decide how
    to surface that. The reopen itself stands either way.
    """
    try:
        with transaction.atomic():
            resolve_downstream_placeholders(match, actor=actor)
    except Exception:
        logger.exception(
            "Downstream placeholder resolution failed for reopened feeder %s; "
            "feeder reopen stood, dependent matches not updated.",
            match.code,
        )
        return False
    return True
```

### Step 4: Run the tests and verify they pass

- [ ] Run:

```bash
uv run pytest soccer/tests/test_match_reopen.py::TestReopenServiceHappyPath soccer/tests/test_match_reopen.py::TestReopenServiceRejections soccer/tests/test_match_reopen.py::TestReopenServiceToast soccer/tests/test_match_reopen.py::TestReopenServiceAuditLog -v
```

Expected: all pass.

### Step 5: Commit

- [ ] Run:

```bash
git add soccer/services/match_reopen.py soccer/tests/test_match_reopen.py
git commit -F - <<'EOF'
feat(soccer): #29 add reopen_match service

Previously the only written path from completed/forfeited back to
scheduled was the blocked `_ALLOWED_NEXT_STATUS` map pointing at the
(unbuilt) reopen endpoint; this commit introduces the service function
that endpoint will call. The HTML view (next commit) and the API
endpoint (#36) both wrap this one function.

- CAS on (pk, version, status__in=REOPENABLE) so a concurrent writer
  cannot silently let a reopen bleed over an unrelated state change.
- Auditlog entry carries the real field diff plus a synthetic
  `__action__: ["", "reopen"]` key — a detectable needle that #38 can
  later formalise without a data migration.
- Queues a PendingToast for the original reporter inside the same
  atomic block so the "row says scheduled → toast exists" invariant
  holds. Suppresses toasts to self-reopens and to NULL reporters
  (logged; should not occur for completed rows but QuerySet.update
  bypasses validation).
- Downstream placeholder clear runs best-effort and sets
  propagation_failed on the outcome — matches the degradation policy
  of the normal write paths.
EOF
```

---

## Task 4: Add URLs + `MatchReopenConfirmView` (GET) + confirm template

**Files:**
- Modify: `soccer/urls.py`
- Modify: `soccer/views.py` (append near `MatchEditView`)
- Create: `templates/soccer/match_reopen_confirm.html`
- Modify: `soccer/tests/test_match_reopen.py` (add view tests for GET)

### Step 1: Write the failing view tests for GET

- [ ] Append to `soccer/tests/test_match_reopen.py`:

```python
from django.urls import reverse


def _host(tournament):
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=tournament, role="host")
    return user


def _editor(tournament):
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=tournament, role="editor")
    return user


class TestReopenConfirmURL:
    def test_reverses(self):
        tournament, match = _completed_match()
        url = reverse(
            "soccer:match_reopen_confirm",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        assert url.endswith(f"/matches/{match.code}/reopen/confirm/")

    def test_reopen_url_reverses(self):
        tournament, match = _completed_match()
        url = reverse(
            "soccer:match_reopen",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        assert url.endswith(f"/matches/{match.code}/reopen/")


class TestReopenConfirmGet:
    def test_host_sees_confirm_page(self, client):
        tournament, match = _completed_match()
        host = _host(tournament)
        client.force_login(host)
        url = reverse(
            "soccer:match_reopen_confirm",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = client.get(url)
        assert response.status_code == 200
        assert b'name="version"' in response.content
        assert f'value="{match.version}"'.encode() in response.content
        assert b"Reopen match" in response.content

    def test_editor_gets_403(self, client):
        tournament, match = _completed_match()
        editor = _editor(tournament)
        client.force_login(editor)
        url = reverse(
            "soccer:match_reopen_confirm",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = client.get(url)
        assert response.status_code == 403

    def test_anonymous_redirects_to_login(self, client):
        tournament, match = _completed_match()
        url = reverse(
            "soccer:match_reopen_confirm",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = client.get(url)
        assert response.status_code in (301, 302)
        assert "/accounts/login" in response["Location"]

    def test_notify_line_shows_when_reporter_is_not_host(self, client):
        reporter = UserFactory(email="alice@example.test")
        tournament, match = _completed_match(reporter=reporter)
        host = _host(tournament)
        client.force_login(host)
        url = reverse(
            "soccer:match_reopen_confirm",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = client.get(url)
        assert b"alice@example.test" in response.content
        assert b"will be notified" in response.content

    def test_notify_line_omitted_on_host_self_reopen(self, client):
        tournament = TournamentFactory(is_public=True)
        host = _host(tournament)
        # Seed a completed match where the reporter is the host.
        _, match = _completed_match(reporter=host)
        # _completed_match built a new tournament; rebuild with the
        # host's tournament to align permissions.
        match.stage.league.tournament = tournament
        match.stage.league.save()
        client.force_login(host)
        url = reverse(
            "soccer:match_reopen_confirm",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = client.get(url)
        assert response.status_code == 200
        assert b"will be notified" not in response.content

    def test_scheduled_match_redirects_with_warning(self, client):
        tournament = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league)
        match = MatchFactory(stage=stage, status=Match.Status.SCHEDULED)
        host = _host(tournament)
        client.force_login(host)
        url = reverse(
            "soccer:match_reopen_confirm",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = client.get(url, follow=False)
        assert response.status_code == 302
```

### Step 2: Run the tests and verify they fail

- [ ] Run:

```bash
uv run pytest soccer/tests/test_match_reopen.py::TestReopenConfirmURL soccer/tests/test_match_reopen.py::TestReopenConfirmGet -v
```

Expected: `NoReverseMatch` on `soccer:match_reopen_confirm`.

### Step 3: Wire the URLs

- [ ] Modify `soccer/urls.py`. After the existing `path("matches/<str:code>/result.json", ...)` entry, add:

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

### Step 4: Add the confirm view (GET only for this task)

- [ ] In `soccer/views.py`, add imports at the top if not present:

```python
from core.mixins import HostRequiredMixin
```

(The file already imports `EditorRequiredMixin` from the same module — just add `HostRequiredMixin` alongside it.)

- [ ] Append at the end of `soccer/views.py`:

```python
class MatchReopenConfirmView(HostRequiredMixin, View):
    """Confirm page for reopening a completed/forfeited match (#29).

    Host-only. Renders the snapshot of the current result, a warning
    banner, and a CSRF-protected form with a hidden ``version`` field.
    POST goes to :class:`MatchReopenView`.
    """

    def get_match(self) -> Match:
        return get_object_or_404(
            Match.objects.select_related(
                "stage__league__tournament",
                "home_team",
                "away_team",
                "venue",
                "reported_by",
            ),
            stage__league__tournament=self.tournament,
            code=self.kwargs["code"],
        )

    def get(self, request, *args, **kwargs):
        match = self.get_match()
        if match.status not in (Match.Status.COMPLETED, Match.Status.FORFEITED):
            messages.warning(
                request,
                f"Only completed or forfeited matches can be reopened. "
                f"{match.code} is currently {match.get_status_display()}.",
            )
            return redirect("tournament:dashboard", slug=self.tournament.slug)
        return render(
            request,
            "soccer/match_reopen_confirm.html",
            {
                "tournament": self.tournament,
                "match": match,
                "conflict": False,
            },
        )


class MatchReopenView(HostRequiredMixin, View):
    """POST target for match reopen (#29). Host-only. See #36 for the API twin."""

    # Implemented in Task 5.
    def post(self, request, *args, **kwargs):
        raise NotImplementedError  # filled in Task 5
```

### Step 5: Create the confirm template

- [ ] Create `templates/soccer/match_reopen_confirm.html`:

```django
{% extends "base.html" %}

{% block title %}Reopen {{ match.code }} — {{ tournament.name }}{% endblock %}

{% block content %}
<div class="container py-3">
  <h1 class="h3 mb-3">
    <span class="lg-code">{{ match.code }}</span>
    {{ match.stage.league.name }} · {{ match.stage.name }}
  </h1>

  {% include "soccer/_match_edit_meta.html" %}

  {% if conflict %}
    <div class="alert alert-danger" role="alert">
      This match was updated by someone else since you opened this page.
      Refresh and try again.
    </div>
  {% endif %}

  <div class="alert alert-warning" role="alert">
    <p class="mb-1"><strong>You are about to reopen this match.</strong></p>
    <p class="mb-1">Goals and points will be cleared; the match returns to scheduled status.</p>
    {% if match.reported_by and match.reported_by != request.user %}
      <p class="mb-0">
        The editor who entered the original result
        (<code>{{ match.reported_by.email }}</code>)
        will be notified on their next page load.
      </p>
    {% endif %}
  </div>

  <table class="table table-sm w-auto">
    <tbody>
      <tr><th>Status</th><td>{{ match.get_status_display }}</td></tr>
      <tr><th>Home goals</th><td>{{ match.home_goals|default_if_none:"—" }}</td></tr>
      <tr><th>Away goals</th><td>{{ match.away_goals|default_if_none:"—" }}</td></tr>
      <tr><th>Home points</th><td>{{ match.home_points|default_if_none:"—" }}</td></tr>
      <tr><th>Away points</th><td>{{ match.away_points|default_if_none:"—" }}</td></tr>
      <tr><th>Comment</th><td>{{ match.comment|default:"—" }}</td></tr>
    </tbody>
  </table>

  <form method="post"
        action="{% url 'soccer:match_reopen' slug=tournament.slug code=match.code %}">
    {% csrf_token %}
    <input type="hidden" name="version" value="{{ match.version }}">
    <button type="submit" class="btn btn-danger">Reopen match</button>
    <a href="{% url 'soccer:match_edit' slug=tournament.slug code=match.code %}"
       class="btn btn-outline-secondary">Cancel</a>
  </form>
</div>
{% endblock %}
```

### Step 6: Run the tests and verify they pass

- [ ] Run:

```bash
uv run pytest soccer/tests/test_match_reopen.py::TestReopenConfirmURL soccer/tests/test_match_reopen.py::TestReopenConfirmGet -v
```

Expected: all pass. (The `TestReopenConfirmGet::test_notify_line_omitted_on_host_self_reopen` may need its test body to avoid the tournament-rebinding dance — if it fails, simplify by seeding via `_host(tournament)` THEN building the match with `reporter=host` against that tournament.)

### Step 7: Commit

- [ ] Run:

```bash
git add soccer/urls.py soccer/views.py templates/soccer/match_reopen_confirm.html soccer/tests/test_match_reopen.py
git commit -F - <<'EOF'
feat(soccer): #29 add reopen confirm page + URL routes

Previously a host terminated at the match-edit terminal page with a
dead-end "a host must reopen it" banner; this commit wires up the
confirm GET view and its template so that banner's promised affordance
now exists. POST handler stubbed (NotImplementedError) and filled in
the next commit.

- Two URLs under soccer: /reopen/confirm/ (GET) and /reopen/ (POST),
  mirroring the tournament/delete.html two-step pattern.
- HostRequiredMixin refuses editors with 403 via the existing predicate.
- Confirm template renders the current result snapshot, a warning
  banner (with a conditional "editor will be notified" line), and a
  CSRF-protected form carrying the hidden version field.
- Scheduled-status short-circuit flashes a warning and redirects,
  matching the narrow race where status flipped between click and GET.
EOF
```

---

## Task 5: Implement `MatchReopenView` (POST)

**Files:**
- Modify: `soccer/views.py` (replace the `NotImplementedError` stub)
- Modify: `soccer/tests/test_match_reopen.py` (add POST tests)

### Step 1: Write the failing POST tests

- [ ] Append to `soccer/tests/test_match_reopen.py`:

```python
class TestReopenPost:
    def _reopen_url(self, tournament, match):
        return reverse(
            "soccer:match_reopen",
            kwargs={"slug": tournament.slug, "code": match.code},
        )

    def test_host_post_succeeds_and_redirects(self, client):
        tournament, match = _completed_match()
        host = _host(tournament)
        client.force_login(host)
        response = client.post(
            self._reopen_url(tournament, match),
            {"version": match.version},
        )
        assert response.status_code == 302
        match.refresh_from_db()
        assert match.status == Match.Status.SCHEDULED

    def test_editor_post_returns_403(self, client):
        tournament, match = _completed_match()
        editor = _editor(tournament)
        client.force_login(editor)
        response = client.post(
            self._reopen_url(tournament, match),
            {"version": match.version},
        )
        assert response.status_code == 403
        match.refresh_from_db()
        assert match.status == Match.Status.COMPLETED

    def test_anonymous_post_redirects_to_login(self, client):
        tournament, match = _completed_match()
        response = client.post(
            self._reopen_url(tournament, match),
            {"version": match.version},
        )
        assert response.status_code in (301, 302)

    def test_stale_version_renders_409(self, client):
        tournament, match = _completed_match()
        host = _host(tournament)
        client.force_login(host)
        response = client.post(
            self._reopen_url(tournament, match),
            {"version": match.version + 99},
        )
        assert response.status_code == 409
        assert b"updated by someone else" in response.content
        match.refresh_from_db()
        assert match.status == Match.Status.COMPLETED

    def test_missing_version_renders_409(self, client):
        tournament, match = _completed_match()
        host = _host(tournament)
        client.force_login(host)
        response = client.post(self._reopen_url(tournament, match), {})
        assert response.status_code == 409

    def test_non_reopenable_status_redirects_with_warning(self, client):
        tournament = TournamentFactory(is_public=True)
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league)
        match = MatchFactory(stage=stage, status=Match.Status.SCHEDULED)
        host = _host(tournament)
        client.force_login(host)
        response = client.post(
            self._reopen_url(tournament, match),
            {"version": match.version},
        )
        assert response.status_code == 302
```

### Step 2: Run the tests and verify they fail

- [ ] Run:

```bash
uv run pytest soccer/tests/test_match_reopen.py::TestReopenPost -v
```

Expected: failures / 500s because `MatchReopenView.post` raises `NotImplementedError`.

### Step 3: Implement the POST handler

- [ ] Add `from soccer.services.match_reopen import reopen_match` to the imports in `soccer/views.py`.

- [ ] Replace the `MatchReopenView` stub in `soccer/views.py` with:

```python
class MatchReopenView(HostRequiredMixin, View):
    """POST target for match reopen (#29). Host-only.

    Wraps :func:`soccer.services.match_reopen.reopen_match`. Dispatches
    on the service outcome's ``reason`` field:

    - ok          → 302 redirect to dashboard with success flash.
    - version_mismatch → 409 re-render of the confirm page with banner.
    - terminal_mismatch → 302 redirect with a warning flash.
    """

    def get_match(self) -> Match:
        return get_object_or_404(
            Match.objects.select_related(
                "stage__league__tournament",
                "home_team",
                "away_team",
                "venue",
                "reported_by",
            ),
            stage__league__tournament=self.tournament,
            code=self.kwargs["code"],
        )

    def _parse_version(self, post):
        raw = post.get("version", "")
        try:
            return int(raw)
        except (TypeError, ValueError):
            return None

    def post(self, request, *args, **kwargs):
        match = self.get_match()
        submitted_version = self._parse_version(request.POST)

        if submitted_version is None:
            return render(
                request,
                "soccer/match_reopen_confirm.html",
                {"tournament": self.tournament, "match": match, "conflict": True},
                status=409,
            )

        outcome = reopen_match(
            match=match, actor=request.user, submitted_version=submitted_version
        )

        if outcome.reason == "terminal_mismatch":
            messages.warning(
                request,
                f"{match.code} is {match.get_status_display()} and cannot be reopened.",
            )
            return redirect("tournament:dashboard", slug=self.tournament.slug)

        if outcome.reason == "version_mismatch":
            return render(
                request,
                "soccer/match_reopen_confirm.html",
                {"tournament": self.tournament, "match": match, "conflict": True},
                status=409,
            )

        # Success branch.
        messages.success(request, f"Match {match.code} reopened.")
        if outcome.toast_queued:
            messages.info(request, "Editor notified.")
        if outcome.propagation_failed:
            messages.warning(
                request,
                f"Downstream bracket propagation failed for {match.code}. "
                f"Please check dependent matches.",
            )
        return redirect("tournament:dashboard", slug=self.tournament.slug)
```

### Step 4: Run the tests and verify they pass

- [ ] Run:

```bash
uv run pytest soccer/tests/test_match_reopen.py -v
```

Expected: all tests across all classes pass.

### Step 5: Commit

- [ ] Run:

```bash
git add soccer/views.py soccer/tests/test_match_reopen.py
git commit -F - <<'EOF'
feat(soccer): #29 wire POST handler for match reopen

Fills in the MatchReopenView POST stub from the previous commit. The
view is a thin dispatcher over reopen_match's outcome: ok redirects
with success flash, version_mismatch re-renders the confirm page at
409 with the conflict banner, terminal_mismatch redirects with a
warning. A malformed/missing version is treated as a conflict (safer
than a 400 — keeps the user in the flow).

- Adds host-side feedback flashes that mirror the outcome: success,
  "Editor notified" when toast_queued, and a warning when downstream
  propagation failed.
- Reuses the confirm template for the 409 re-render — no dedicated
  conflict template needed since the only visible delta is the banner.
EOF
```

---

## Task 6: Add the Reopen button to `match_edit_terminal.html`

**Files:**
- Modify: `soccer/views.py` (set `can_reopen` context in `MatchEditView.get`)
- Modify: `templates/soccer/match_edit_terminal.html`
- Modify: `soccer/tests/test_match_reopen.py`

### Step 1: Write the failing UI tests

- [ ] Append to `soccer/tests/test_match_reopen.py`:

```python
class TestReopenButtonOnTerminalPage:
    def test_host_sees_reopen_button_on_completed(self, client):
        tournament, match = _completed_match()
        host = _host(tournament)
        client.force_login(host)
        url = reverse(
            "soccer:match_edit",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = client.get(url)
        assert response.status_code == 200
        assert b"Reopen" in response.content
        expected_href = reverse(
            "soccer:match_reopen_confirm",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        assert expected_href.encode() in response.content

    def test_editor_does_not_see_reopen_button(self, client):
        tournament, match = _completed_match()
        editor = _editor(tournament)
        client.force_login(editor)
        url = reverse(
            "soccer:match_edit",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = client.get(url)
        assert response.status_code == 200
        # The edit view renders the terminal page for terminal-status
        # matches (match_edit_terminal.html); the Reopen button must
        # not appear there for editors.
        assert b"Reopen" not in response.content

    def test_cancelled_match_hides_reopen_button(self, client):
        tournament, match = _completed_match()
        Match.objects.filter(pk=match.pk).update(status=Match.Status.CANCELLED)
        host = _host(tournament)
        client.force_login(host)
        url = reverse(
            "soccer:match_edit",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = client.get(url)
        assert response.status_code == 200
        assert b"Reopen" not in response.content
```

### Step 2: Run the tests and verify they fail

- [ ] Run:

```bash
uv run pytest soccer/tests/test_match_reopen.py::TestReopenButtonOnTerminalPage -v
```

Expected: the "host sees" test fails (no button rendered); the "editor does not see" and "cancelled" tests already pass vacuously.

### Step 3: Set `can_reopen` in `MatchEditView.get`

- [ ] Open `soccer/views.py` and find `MatchEditView.get` (around line 205). Update the `if match.status in TERMINAL_STATUSES:` branch:

Replace:

```python
        if match.status in TERMINAL_STATUSES:
            return render(
                request,
                "soccer/match_edit_terminal.html",
                {"tournament": self.tournament, "match": match},
            )
```

with:

```python
        if match.status in TERMINAL_STATUSES:
            return render(
                request,
                "soccer/match_edit_terminal.html",
                {
                    "tournament": self.tournament,
                    "match": match,
                    "can_reopen": False,
                },
            )
```

Note: `TERMINAL_STATUSES` is `{CANCELLED, WITHDRAWN_FORFEIT}` (from `soccer/views.py:29`), neither of which is reopenable. Terminal matches never get the button. The completed/forfeited branch is below this one in the view.

- [ ] Also, for completed/forfeited (the `else` branch that renders `match_edit.html`), the terminal template is NOT used — so we do not need to flip `can_reopen` there. But the completed/forfeited status redirects to `match_edit_terminal.html` via a *different* branch that we need to add.

Wait — re-read. `TERMINAL_STATUSES` in the existing code is `{CANCELLED, WITHDRAWN_FORFEIT}`. Completed/forfeited matches fall through to `match_edit.html` (the form). But `match_edit_terminal.html` is only shown for cancelled/withdrawn, which are NOT reopenable.

So the Reopen button belongs on the `match_edit.html` page (for completed/forfeited, which ARE reopenable), not on `match_edit_terminal.html`.

Redo: the button goes on `match_edit.html`, visible when:
- `match.status in {COMPLETED, FORFEITED}` — but that's a state the form normally allows transitions OUT of. Check: `_ALLOWED_NEXT_STATUS[COMPLETED] = {COMPLETED}` means the form only lets you amend (stay completed) — there's no option to go to scheduled via the form. So reopen is the only path back to scheduled from completed/forfeited, and the form does not offer it.
- `can_edit_tournament(request.user, tournament)` is true.

- [ ] Correction: replace the above "if match.status in TERMINAL_STATUSES" edit. Instead, inside the else branch (which renders `match_edit.html`), set `can_reopen` in its context:

```python
        form = MatchResultForm(instance=match)
        return render(
            request,
            "soccer/match_edit.html",
            {
                "tournament": self.tournament,
                "match": match,
                "form": form,
                "can_reopen": (
                    match.status in (Match.Status.COMPLETED, Match.Status.FORFEITED)
                    and can_edit_tournament(request.user, self.tournament)
                ),
            },
        )
```

- [ ] Add the import at the top of `soccer/views.py` if not already present:

```python
from core.scopes import can_edit_tournament
```

### Step 4: Render the button in `match_edit.html`

- [ ] Open `templates/soccer/match_edit.html`. Find a good landing spot — near the bottom of the header/meta block or inline with other form actions. Add:

```django
{% if can_reopen %}
  <a href="{% url 'soccer:match_reopen_confirm' slug=tournament.slug code=match.code %}"
     class="btn btn-warning">Reopen match</a>
{% endif %}
```

Note: the exact line to insert near depends on the current template shape. Open the file, find where the "Save" / form buttons live, and add the Reopen button alongside them. If the template renders meta info first then a form, put the button in the meta area so the form's submit buttons stay adjacent to the form body.

- [ ] Fix the failing test `test_host_sees_reopen_button_on_completed` — it currently GETs `soccer:match_edit`, which for a `COMPLETED` match renders `match_edit.html` (not `match_edit_terminal.html`). Keep the test as-is; this is the correct target.

- [ ] Fix `test_editor_does_not_see_reopen_button` — `match_edit.html` renders for editors (they can amend a completed match). The `can_reopen` flag will be False for editors (`can_edit_tournament` returns False for editor memberships per `core/scopes.py:96-106`), so the button is hidden. Assertion stands.

- [ ] Fix `test_cancelled_match_hides_reopen_button` — cancelled status renders `match_edit_terminal.html` (not `match_edit.html`), and that template has no Reopen button. Assertion stands.

### Step 5: Run the tests and verify they pass

- [ ] Run:

```bash
uv run pytest soccer/tests/test_match_reopen.py::TestReopenButtonOnTerminalPage -v
```

Expected: all three pass.

### Step 6: Run the full reopen test file + the existing match-edit tests

- [ ] Run:

```bash
uv run pytest soccer/tests/test_match_reopen.py soccer/tests/test_match_edit_view.py -v
```

Expected: all pass. No regressions.

### Step 7: Commit

- [ ] Run:

```bash
git add soccer/views.py templates/soccer/match_edit.html soccer/tests/test_match_reopen.py
git commit -F - <<'EOF'
feat(soccer): #29 expose Reopen affordance on match edit

Previously a host on a completed/forfeited match saw only the
amend-in-place form; this commit adds the visible Reopen link that
hosts can use to escape out of the completed state. Editors do not
see the button (gated by can_edit_tournament via core.scopes), and
cancelled/withdrawn rows (which are not reopenable in v1) do not get
the button either because they render the terminal template.

- can_reopen flag computed in MatchEditView.get, gated on both status
  and can_edit_tournament so the template stays dumb.
- Button links to the soccer:match_reopen_confirm URL added in the
  previous commit.
EOF
```

---

## Task 7: Full-flow integration tests (toast delivery, auditlog, downstream)

**Files:**
- Modify: `soccer/tests/test_match_reopen.py` — add the last three test classes from the spec's test plan.

### Step 1: Write end-to-end tests that weren't covered in earlier tasks

- [ ] Append to `soccer/tests/test_match_reopen.py`:

```python
from django.contrib.messages import get_messages


class TestReopenToastEndToEnd:
    def test_editor_sees_toast_on_next_page_load(self, client):
        reporter = UserFactory(email="alice@example.test")
        tournament, match = _completed_match(reporter=reporter)
        TournamentMembershipFactory(
            user=reporter, tournament=tournament, role="editor"
        )
        host = _host(tournament)

        # Host reopens via the actual view.
        client.force_login(host)
        client.post(
            reverse("soccer:match_reopen",
                    kwargs={"slug": tournament.slug, "code": match.code}),
            {"version": match.version},
        )
        client.logout()

        # Alice logs in and hits any tournament-scoped page.
        client.force_login(reporter)
        response = client.get(
            reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
        )
        assert response.status_code == 200
        rendered = [str(m) for m in get_messages(response.wsgi_request)]
        # The list may already be drained by the render; the toast text
        # must appear in the response body either way since the context
        # processor runs before template render.
        assert b"was reopened by" in response.content
        assert match.code.encode() in response.content

    def test_toast_only_appears_once(self, client):
        reporter = UserFactory()
        tournament, match = _completed_match(reporter=reporter)
        TournamentMembershipFactory(
            user=reporter, tournament=tournament, role="editor"
        )
        host = _host(tournament)

        client.force_login(host)
        client.post(
            reverse("soccer:match_reopen",
                    kwargs={"slug": tournament.slug, "code": match.code}),
            {"version": match.version},
        )
        client.logout()

        client.force_login(reporter)
        url = reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
        first = client.get(url)
        second = client.get(url)
        assert b"was reopened by" in first.content
        assert b"was reopened by" not in second.content


class TestReopenDownstreamPropagation:
    def test_propagation_failure_does_not_fail_reopen(self, client):
        tournament, match = _completed_match()
        host = _host(tournament)
        client.force_login(host)
        url = reverse(
            "soccer:match_reopen",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        with patch(
            "soccer.services.match_reopen.resolve_downstream_placeholders",
            side_effect=RuntimeError("boom"),
        ):
            response = client.post(url, {"version": match.version})
        assert response.status_code == 302
        match.refresh_from_db()
        assert match.status == Match.Status.SCHEDULED
        follow = client.get(response["Location"])
        assert b"propagation failed" in follow.content.lower() or b"dependent matches" in follow.content.lower()
```

### Step 2: Run the new tests

- [ ] Run:

```bash
uv run pytest soccer/tests/test_match_reopen.py::TestReopenToastEndToEnd soccer/tests/test_match_reopen.py::TestReopenDownstreamPropagation -v
```

Expected: all pass. If `test_editor_sees_toast_on_next_page_load` fails because `tournament:dashboard` does not render the toast (dashboard may redirect for non-host visibility), substitute the URL with one that the editor can access and that renders `base.html` — e.g. `soccer:results_entry` for the same tournament.

### Step 3: Run the whole suite to catch regressions

- [ ] Run:

```bash
uv run pytest -x
```

Expected: all green.

### Step 4: Commit

- [ ] Run:

```bash
git add soccer/tests/test_match_reopen.py
git commit -F - <<'EOF'
test(soccer): #29 cover toast delivery + propagation failure end-to-end

Rounds out the #29 test plan with the two cases that can only be
checked above the service layer: the editor actually seeing the toast
on their next page load through the real request/response cycle, and
the host's warning flash when downstream propagation throws.

- Uses the real reopen view + dashboard request, not a synthesised
  request — exercises context processor + template rendering.
- Patches resolve_downstream_placeholders to raise to cover the
  graceful-degradation branch without needing an SE fixture.
EOF
```

---

## Task 8: Open follow-up issues

**Files:**
- None (GitHub operations via `gh`).

### Step 1: Open the packaging follow-up issue

- [ ] Run:

```bash
gh issue create --title "Consider packaging PendingToast + context processor as a library" --body "$(cat <<'EOF'
## Context

Issue #29 added a small cross-user toast layer (\`core.PendingToast\` +
\`core.context_processors.pending_toasts\`). Existing third-party libs
like \`django-user-messages\` cover the same shape, but we rolled our
own to keep dependencies minimal and control the Django/Python floor.

## Scope

- Evaluate whether the pair is general enough to extract into its own
  package (hypothetical name: \`django-pending-toasts\` or similar).
- If yes: factor behind a thin interface, publish to a separate repo,
  re-introduce as a dependency here.
- If no: document why not in this ticket's resolution.

## Out of scope

- Any refactor that breaks the current #29 behaviour. The library should
  be a drop-in replacement for what \`core.PendingToast\` offers today.

EOF
)" --label "area:core" --label "kind:housekeeping"
```

### Step 2: Commit (no code change, just a marker)

- [ ] No commit required — the issue is the deliverable. Note the issue number for the followup section in the spec if desired; the spec already references this follow-up in prose, so no update is mandatory.

---

## Self-review

**Spec coverage:**
- §1 data model → Task 1.
- §2 context processor → Task 2.
- §3 service → Task 3.
- §4 HTML endpoint (GET confirm + POST) → Tasks 4 + 5.
- §5 template → Task 4.
- §6 tests → Tasks 1, 2, 3, 4, 5, 6, 7 (each task carries its own tests).
- Follow-up: packaging issue → Task 8.

**Placeholder scan:** two mild soft-spots, both flagged inline:

1. Task 4 step 6 — the "notify line omitted on host-self reopen" test sets up a tournament awkwardly. The inline note tells the engineer to simplify if it fails; the simplification path is concrete ("seed via `_host(tournament)` then build the match with `reporter=host`").
2. Task 7 step 2 — if the dashboard URL does not render for the editor, the inline note tells them to use `soccer:results_entry` instead.

These are "adapt to the observed test-harness state" rather than blanket TODOs; the engineer has enough information to make the call.

**Type consistency:** `ReopenOutcome` dataclass and `reopen_match` signature are identical across Tasks 3, 5, 7. `PendingToast` fields identical across Tasks 1, 2, 7. URL names (`soccer:match_reopen_confirm`, `soccer:match_reopen`) identical across Tasks 4, 5, 6, 7.
