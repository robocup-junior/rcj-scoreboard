# Referee Final-Result API Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let a logged-in referee mint a per-match capability token, hand it to the Flutter app via an HTTPS App Link, and have the app submit the official final result once at FullTime — reusing the existing match-result CAS write path.

**Architecture:** A hand-rolled JSON API inside the soccer app (`soccer/api/` + `soccer/urls_api.py`), mounted at `/api/v1/soccer/`. A `MatchCapabilityToken` (split selector/verifier hash, FK to one `Match`, short TTL, single-use, revocable) is the bearer credential and the match selector. Writes reuse `commit_match_result_cas()`; idempotency comes from a `ResultSubmission` record plus a recognize-our-own-write rule (no outer transaction, honoring the propagation contract). A session-authed view mints tokens; an App Link landing route and `.well-known` files complete the deep-link plumbing.

**Tech Stack:** Django 6.0, Python 3.14, PostgreSQL (SQLite in dev), `django-ratelimit`, `django-auditlog`, pytest. No DRF.

**Reference spec:** `docs/superpowers/specs/2026-06-17-referee-app-final-result-api-design.md`

## Global Constraints

- Python `>=3.14,<3.15`; Django `~=6.0`. Package manager is **uv** — run commands as `uv run <cmd>` (not poetry).
- No DRF; plain `django.views.View` + `JsonResponse`, matching the existing `MatchResultJSONView` style.
- API code lives in the **soccer app** (`soccer/api/`, `soccer/urls_api.py`); models in `soccer/models.py`. No new `INSTALLED_APPS` entry.
- API routes mount under `/api/v1/soccer/` (prefix); `/api/v1/` stays free for future per-app includes.
- Reuse `commit_match_result_cas`, `shadow_validate_match_payload`, `_coerce_nonneg_int`, `Match.auto_points_for`, `resolve_downstream_placeholders_best_effort` — do not reimplement the write/validation logic.
- Conventional Commits for every commit. Tests are pytest; `pytestmark = pytest.mark.django_db`; use factories from `core/tests/factories.py` and `soccer/tests/factories.py`.
- Bearer-token API routes are CSRF-exempt; the session-authed mint view is a CSRF-protected POST. Never mix the two.
- Actor for every write is `token.created_by` (a real `User`). Auth is re-checked at every API use, not just at mint.

---

## File Structure

- Create `soccer/api/__init__.py` — package marker.
- Create `soccer/api/auth.py` — `authenticate_capability_token(request)`.
- Create `soccer/api/views.py` — `MatchDetailAPIView`, `MatchResultAPIView`, helpers.
- Create `soccer/urls_api.py` — `app_name = "soccer_api"`, the two routes.
- Modify `soccer/models.py` — add `MatchCapabilityToken`, `ResultSubmission` (+ migration).
- Modify `rcj_scoreboard/settings.py` — referee-app settings constants.
- Modify `rcj_scoreboard/urls.py` — mount `/api/v1/soccer/`, the `/r/<token>/` landing, and `.well-known` files.
- Modify `soccer/views.py` — `MatchCapabilityTokenCreateView`, `RefereeAppLandingView`, `android_assetlinks`, `apple_app_site_association`.
- Modify `soccer/urls.py` — the session-authed mint route.
- Create `templates/soccer/referee_app_handoff.html`, `templates/soccer/referee_app_landing.html`.
- Modify `templates/soccer/match_edit.html` — "Open in referee app" button.
- Create `core/logging_filters.py` — token redaction filter; wire into `LOGGING`.
- Create tests under `soccer/tests/` per task.

---

### Task 1: Token + submission models

**Files:**
- Modify: `soccer/models.py` (add two models; ensure `import hashlib`, `import secrets`, and `from django.utils import timezone` / `from django.conf import settings` present)
- Create: `soccer/tests/test_capability_token_model.py`
- Migration: `soccer/migrations/`

**Interfaces:**
- Produces: `MatchCapabilityToken` with classmethod `mint(*, match, created_by, ttl) -> tuple[MatchCapabilityToken, str]` (returns `(token, "<selector>.<secret>")`), `verify_secret(secret: str) -> bool`, `is_live(now=None) -> bool`, `hash_secret(secret) -> str` (static); fields `selector, verifier_hash, match, created_by, expires_at, consumed_at, revoked_at, created_at`. `ResultSubmission` with `token, idempotency_key, request_hash, response_status, response_body, created_at` and unique `(token, idempotency_key)`.

- [ ] **Step 1: Write the failing test**

```python
# soccer/tests/test_capability_token_model.py
import datetime as dt

import pytest
from django.utils import timezone

from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    UserFactory,
)
from soccer.models import MatchCapabilityToken, ResultSubmission
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db


def _match():
    league = LeagueFactory(tournament=TournamentFactory())
    stage = StageFactory(league=league)
    return MatchFactory(
        stage=stage,
        home_team=TeamFactory(league=league),
        away_team=TeamFactory(league=league),
    )


def test_mint_returns_raw_selector_dot_secret_and_stores_only_hash():
    match = _match()
    user = UserFactory()
    token, raw = MatchCapabilityToken.mint(
        match=match, created_by=user, ttl=dt.timedelta(hours=3)
    )
    selector, _, secret = raw.partition(".")
    assert token.selector == selector
    assert token.verifier_hash != secret  # raw secret never stored
    assert token.verify_secret(secret) is True
    assert token.verify_secret("wrong") is False
    assert token.is_live() is True


def test_revoked_or_expired_token_is_not_live():
    match = _match()
    token, _ = MatchCapabilityToken.mint(
        match=match, created_by=UserFactory(), ttl=dt.timedelta(hours=3)
    )
    token.revoked_at = timezone.now()
    assert token.is_live() is False
    token.revoked_at = None
    token.expires_at = timezone.now() - dt.timedelta(minutes=1)
    assert token.is_live() is False


def test_result_submission_unique_per_token_and_key():
    match = _match()
    token, _ = MatchCapabilityToken.mint(
        match=match, created_by=UserFactory(), ttl=dt.timedelta(hours=3)
    )
    ResultSubmission.objects.create(
        token=token, idempotency_key="k1", request_hash="h", response_status=200, response_body={}
    )
    with pytest.raises(Exception):
        ResultSubmission.objects.create(
            token=token, idempotency_key="k1", request_hash="h2", response_status=200, response_body={}
        )
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_capability_token_model.py -v`
Expected: FAIL — `ImportError: cannot import name 'MatchCapabilityToken'`.

- [ ] **Step 3: Add the models**

Append to `soccer/models.py` (confirm `import hashlib`, `import secrets`, `from django.conf import settings`, `from django.utils import timezone` are imported at the top; add any missing):

```python
class MatchCapabilityToken(models.Model):
    """Per-match, single-use bearer credential for the referee app.

    The link carries ``<selector>.<secret>``. ``selector`` is the public,
    indexed lookup key; ``verifier_hash`` is the SHA-256 of the high-entropy
    secret, compared in constant time. The token IS the match selector, so a
    write can only ever land on ``match``.
    """

    SELECTOR_BYTES = 16
    SECRET_BYTES = 32

    selector = models.CharField(max_length=64, unique=True)
    verifier_hash = models.CharField(max_length=64)
    match = models.ForeignKey(
        "soccer.Match", on_delete=models.CASCADE, related_name="capability_tokens"
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="minted_capability_tokens",
    )
    expires_at = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"token for {self.match_id} (sel={self.selector[:6]}…)"

    @staticmethod
    def hash_secret(secret: str) -> str:
        return hashlib.sha256(secret.encode("utf-8")).hexdigest()

    @classmethod
    def mint(cls, *, match, created_by, ttl):
        selector = secrets.token_urlsafe(cls.SELECTOR_BYTES)
        secret = secrets.token_urlsafe(cls.SECRET_BYTES)
        token = cls.objects.create(
            selector=selector,
            verifier_hash=cls.hash_secret(secret),
            match=match,
            created_by=created_by,
            expires_at=timezone.now() + ttl,
        )
        return token, f"{selector}.{secret}"

    def verify_secret(self, secret: str) -> bool:
        return secrets.compare_digest(self.verifier_hash, self.hash_secret(secret))

    def is_live(self, now=None) -> bool:
        now = now or timezone.now()
        return self.revoked_at is None and self.expires_at > now


class ResultSubmission(models.Model):
    """Idempotency record: one row per accepted (token, idempotency_key)."""

    token = models.ForeignKey(
        MatchCapabilityToken, on_delete=models.CASCADE, related_name="submissions"
    )
    idempotency_key = models.CharField(max_length=128)
    request_hash = models.CharField(max_length=64)
    response_status = models.PositiveSmallIntegerField()
    response_body = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["token", "idempotency_key"],
                name="soccer_resultsubmission_token_key_uniq",
            )
        ]
```

- [ ] **Step 4: Make and run the migration, then the test**

Run: `uv run python manage.py makemigrations soccer && uv run pytest soccer/tests/test_capability_token_model.py -v`
Expected: migration created; tests PASS.

- [ ] **Step 5: Commit**

```bash
git add soccer/models.py soccer/migrations/ soccer/tests/test_capability_token_model.py
git commit -F - <<'EOF'
feat: add MatchCapabilityToken + ResultSubmission models

Adds the per-match, single-use bearer credential (split selector/verifier
hash) the referee app uses to submit a final result, plus the idempotency
record keyed by (token, idempotency_key).

- MatchCapabilityToken.mint() returns "<selector>.<secret>"; only the
  verifier hash is stored; verify_secret() is constant-time
- ResultSubmission has a unique (token, idempotency_key) constraint
EOF
```

---

### Task 2: Bearer-token authenticator

**Files:**
- Create: `soccer/api/__init__.py` (empty)
- Create: `soccer/api/auth.py`
- Create: `soccer/tests/test_api_auth.py`

**Interfaces:**
- Consumes: `MatchCapabilityToken` (Task 1), `core.scopes.can_enter_results`.
- Produces: `authenticate_capability_token(request) -> MatchCapabilityToken | None` — returns the live, authorized token for the `Authorization: Bearer <selector>.<secret>` header, else `None`. Re-checks `created_by.is_active` and `can_enter_results` on every call.

- [ ] **Step 1: Write the failing test**

```python
# soccer/tests/test_api_auth.py
import datetime as dt

import pytest
from django.test import RequestFactory

from core.models import TournamentMembership
from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from soccer.api.auth import authenticate_capability_token
from soccer.models import MatchCapabilityToken
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db


def _editor_token():
    tournament = TournamentFactory()
    league = LeagueFactory(tournament=tournament)
    stage = StageFactory(league=league)
    match = MatchFactory(
        stage=stage,
        home_team=TeamFactory(league=league),
        away_team=TeamFactory(league=league),
    )
    editor = UserFactory()
    TournamentMembershipFactory(
        user=editor, tournament=tournament, role=TournamentMembership.Role.EDITOR
    )
    token, raw = MatchCapabilityToken.mint(
        match=match, created_by=editor, ttl=dt.timedelta(hours=3)
    )
    return token, raw, editor


def _req(raw):
    return RequestFactory().get("/", HTTP_AUTHORIZATION=f"Bearer {raw}")


def test_valid_token_authenticates():
    token, raw, _ = _editor_token()
    assert authenticate_capability_token(_req(raw)).pk == token.pk


@pytest.mark.parametrize("header", ["", "Bearer ", "Bearer nodothere", "Token x.y"])
def test_malformed_headers_return_none(header):
    assert authenticate_capability_token(RequestFactory().get("/", HTTP_AUTHORIZATION=header)) is None


def test_wrong_secret_returns_none():
    token, raw, _ = _editor_token()
    selector = raw.split(".")[0]
    assert authenticate_capability_token(_req(f"{selector}.wrongsecret")) is None


def test_revoked_membership_after_mint_returns_none():
    token, raw, editor = _editor_token()
    TournamentMembership.objects.filter(user=editor).delete()
    assert authenticate_capability_token(_req(raw)) is None


def test_inactive_user_returns_none():
    token, raw, editor = _editor_token()
    editor.is_active = False
    editor.save(update_fields=["is_active"])
    assert authenticate_capability_token(_req(raw)) is None
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_api_auth.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'soccer.api'`.

- [ ] **Step 3: Implement the authenticator**

Create `soccer/api/__init__.py` (empty) and `soccer/api/auth.py`:

```python
"""Bearer-token authentication for the referee result API."""

from __future__ import annotations

from core.scopes import can_enter_results
from soccer.models import MatchCapabilityToken

_PREFIX = "Bearer "


def authenticate_capability_token(request):
    """Return the live, authorized MatchCapabilityToken for the request's
    bearer credential, or None.

    Re-checks the minting user's membership on every call so a revoked
    Editor loses the token before its TTL expires.
    """
    header = request.META.get("HTTP_AUTHORIZATION", "")
    if not header.startswith(_PREFIX):
        return None
    selector, sep, secret = header[len(_PREFIX):].strip().partition(".")
    if not sep or not selector or not secret:
        return None
    try:
        token = (
            MatchCapabilityToken.objects.select_related(
                "match__stage__league__tournament", "created_by"
            ).get(selector=selector)
        )
    except MatchCapabilityToken.DoesNotExist:
        return None
    if not token.verify_secret(secret) or not token.is_live():
        return None
    user = token.created_by
    tournament = token.match.stage.league.tournament
    if not user.is_active or not can_enter_results(user, tournament):
        return None
    return token
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest soccer/tests/test_api_auth.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add soccer/api/__init__.py soccer/api/auth.py soccer/tests/test_api_auth.py
git commit -F - <<'EOF'
feat: add bearer-token authenticator for the referee API

Parses the `Authorization: Bearer <selector>.<secret>` header, looks the
token up by selector, constant-time-verifies the secret, and re-checks
liveness + the minting user's can_enter_results on every call.
EOF
```

---

### Task 3: `GET /api/v1/soccer/match/` + URL wiring

**Files:**
- Create: `soccer/api/views.py` (GET view + shared helpers)
- Create: `soccer/urls_api.py`
- Modify: `rcj_scoreboard/urls.py` (replace the empty `/api/v1/` placeholder mount)
- Create: `soccer/tests/test_api_match_detail.py`

**Interfaces:**
- Consumes: `authenticate_capability_token` (Task 2); `soccer.scheduling.effective_match_duration`.
- Produces: route name `soccer_api:match_detail` at `/api/v1/soccer/match/`; helper `_match_payload(match) -> dict`.

- [ ] **Step 1: Write the failing test**

```python
# soccer/tests/test_api_match_detail.py
import datetime as dt

import pytest
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from soccer.models import MatchCapabilityToken
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db


def _token():
    tournament = TournamentFactory(timezone="Europe/Bratislava")
    league = LeagueFactory(tournament=tournament)
    stage = StageFactory(league=league)
    match = MatchFactory(
        stage=stage,
        home_team=TeamFactory(league=league, name="Alpha"),
        away_team=TeamFactory(league=league, name="Beta"),
    )
    editor = UserFactory()
    TournamentMembershipFactory(
        user=editor, tournament=tournament, role=TournamentMembership.Role.EDITOR
    )
    _t, raw = MatchCapabilityToken.mint(
        match=match, created_by=editor, ttl=dt.timedelta(hours=3)
    )
    return match, raw


def test_match_detail_returns_config(client):
    match, raw = _token()
    resp = client.get(reverse("soccer_api:match_detail"), HTTP_AUTHORIZATION=f"Bearer {raw}")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["match_code"] == match.code
    assert body["home_team"] == "Alpha"
    assert body["away_team"] == "Beta"
    assert body["timezone"] == "Europe/Bratislava"
    assert isinstance(body["duration_seconds"], int)
    assert body["version"] == match.version


def test_match_detail_without_token_is_401(client):
    _match, _raw = _token()
    resp = client.get(reverse("soccer_api:match_detail"))
    assert resp.status_code == 401
    assert resp.json()["reason"] == "unauthorized"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_api_match_detail.py -v`
Expected: FAIL — `NoReverseMatch: 'soccer_api' is not a registered namespace`.

- [ ] **Step 3: Create the view, the URLconf, and wire the root mount**

Create `soccer/api/views.py`:

```python
"""JSON views for the referee result API (token-authenticated)."""

import hashlib
import json

from django.http import JsonResponse
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt
from django_ratelimit.decorators import ratelimit

from soccer.scheduling import effective_match_duration

from .auth import authenticate_capability_token


def _match_payload(match):
    tournament = match.stage.league.tournament
    return {
        "match_code": match.code,
        "home_team": match.home_team.name if match.home_team_id else None,
        "away_team": match.away_team.name if match.away_team_id else None,
        "venue": match.venue.short_name if match.venue_id else None,
        "scheduled_start": match.scheduled_start.isoformat() if match.scheduled_start else None,
        "duration_seconds": int(effective_match_duration(match).total_seconds()),
        "timezone": tournament.timezone,
        "version": match.version,
        "status": match.status,
    }


@method_decorator(csrf_exempt, name="dispatch")
class MatchDetailAPIView(View):
    @method_decorator(ratelimit(key="ip", rate="120/h", method="GET", block=False))
    def get(self, request):
        if getattr(request, "limited", False):
            return JsonResponse({"ok": False, "reason": "rate_limited"}, status=429)
        token = authenticate_capability_token(request)
        if token is None:
            return JsonResponse({"ok": False, "reason": "unauthorized"}, status=401)
        return JsonResponse({"ok": True, **_match_payload(token.match)}, status=200)
```

Create `soccer/urls_api.py`:

```python
"""Token-authenticated referee API, mounted at /api/v1/soccer/."""

from django.urls import path

from soccer.api import views

app_name = "soccer_api"

urlpatterns = [
    path("match/", views.MatchDetailAPIView.as_view(), name="match_detail"),
    path("match/result/", views.MatchResultAPIView.as_view(), name="match_result"),
]
```

> Note: `MatchResultAPIView` is added in Task 4; this import line will fail until then, so add the `match/result/` route only after Task 4's view exists, OR add a temporary stub. To keep tasks independently runnable, add the stub now:

In `soccer/api/views.py`, add below `MatchDetailAPIView`:

```python
@method_decorator(csrf_exempt, name="dispatch")
class MatchResultAPIView(View):
    def post(self, request):
        return JsonResponse({"ok": False, "reason": "not_implemented"}, status=501)
```

In `rcj_scoreboard/urls.py`, replace the placeholder line:

```python
    # `/api/v1/` — versioned JSON API root. Root owns the namespace; each
    # app mounts its own subtree below it (e.g. soccer at /api/v1/soccer/).
    path("api/v1/soccer/", include("soccer.urls_api")),
```

(Remove the old `path("api/v1/", include(([], "api_v1")))` line and its DRF comment.)

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest soccer/tests/test_api_match_detail.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add soccer/api/views.py soccer/urls_api.py rcj_scoreboard/urls.py soccer/tests/test_api_match_detail.py
git commit -F - <<'EOF'
feat: add GET /api/v1/soccer/match/ and wire the API mount

Adds the match-detail endpoint the referee app calls to auto-configure
its screen, mounted under /api/v1/soccer/ so the soccer app owns only its
subtree and /api/v1/ stays free for future per-app includes.

- MatchDetailAPIView returns code/teams/venue/scheduled_start/
  duration_seconds/timezone/version/status for the token's match
- MatchResultAPIView stubbed (501) pending the next task
EOF
```

---

### Task 4: `POST /api/v1/soccer/match/result/`

**Files:**
- Modify: `soccer/api/views.py` (replace the `MatchResultAPIView` stub)
- Create: `soccer/tests/test_api_match_result.py`

**Interfaces:**
- Consumes: `authenticate_capability_token`; `soccer.views.commit_match_result_cas`, `shadow_validate_match_payload`, `_coerce_nonneg_int`; `Match.auto_points_for`; `resolve_downstream_placeholders_best_effort`; `MatchCapabilityToken`, `ResultSubmission`, `Match`.
- Produces: route `soccer_api:match_result`; behavior per spec §4.2.

- [ ] **Step 1: Write the failing tests**

```python
# soccer/tests/test_api_match_result.py
import datetime as dt

import pytest
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from soccer.models import Match, MatchCapabilityToken, ResultSubmission
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db

URL = None  # resolved per test via reverse


def _setup():
    tournament = TournamentFactory()
    league = LeagueFactory(tournament=tournament)
    stage = StageFactory(league=league)
    match = MatchFactory(
        stage=stage,
        home_team=TeamFactory(league=league),
        away_team=TeamFactory(league=league),
        status=Match.Status.SCHEDULED,
    )
    editor = UserFactory()
    TournamentMembershipFactory(
        user=editor, tournament=tournament, role=TournamentMembership.Role.EDITOR
    )
    token, raw = MatchCapabilityToken.mint(
        match=match, created_by=editor, ttl=dt.timedelta(hours=3)
    )
    return match, token, raw, editor


def _post(client, raw, body):
    return client.post(
        reverse("soccer_api:match_result"),
        data=body,
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {raw}",
    )


def test_happy_path_completes_match(client):
    match, token, raw, editor = _setup()
    resp = _post(client, raw, {"home_goals": 2, "away_goals": 1, "version": match.version, "idempotency_key": "k1"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True and body["home_goals"] == 2
    match.refresh_from_db()
    assert match.status == Match.Status.COMPLETED
    assert match.reported_by_id == editor.pk
    token.refresh_from_db()
    assert token.consumed_at is not None


def test_replay_same_key_returns_original_200(client):
    match, token, raw, _ = _setup()
    body = {"home_goals": 2, "away_goals": 1, "version": match.version, "idempotency_key": "k1"}
    first = _post(client, raw, body)
    second = _post(client, raw, body)
    assert second.status_code == 200
    assert second.json() == first.json()
    assert ResultSubmission.objects.filter(token=token, idempotency_key="k1").count() == 1


def test_same_key_different_payload_is_409_reuse(client):
    match, token, raw, _ = _setup()
    _post(client, raw, {"home_goals": 2, "away_goals": 1, "version": match.version, "idempotency_key": "k1"})
    resp = _post(client, raw, {"home_goals": 5, "away_goals": 5, "version": match.version, "idempotency_key": "k1"})
    assert resp.status_code == 409
    assert resp.json()["reason"] == "idempotency_key_reused"


def test_stale_version_while_scheduled_is_conflict(client):
    match, token, raw, _ = _setup()
    Match.objects.filter(pk=match.pk).update(version=match.version + 1)
    resp = _post(client, raw, {"home_goals": 1, "away_goals": 0, "version": match.version, "idempotency_key": "k1"})
    assert resp.status_code == 409
    assert resp.json()["reason"] == "conflict"


def test_host_completed_first_is_terminal(client):
    match, token, raw, editor = _setup()
    Match.objects.filter(pk=match.pk).update(
        status=Match.Status.COMPLETED, home_goals=3, away_goals=3, reported_by=UserFactory()
    )
    resp = _post(client, raw, {"home_goals": 1, "away_goals": 0, "version": match.version, "idempotency_key": "k1"})
    assert resp.status_code == 409
    assert resp.json()["reason"] == "terminal"


def test_recognize_own_committed_write_after_lost_response(client):
    # Simulate: CAS already committed our result, but the ResultSubmission
    # row was never written (crash). A retry must return 200, not 409.
    match, token, raw, editor = _setup()
    Match.objects.filter(pk=match.pk).update(
        status=Match.Status.COMPLETED, home_goals=2, away_goals=1, reported_by=editor
    )
    resp = _post(client, raw, {"home_goals": 2, "away_goals": 1, "version": match.version, "idempotency_key": "k1"})
    assert resp.status_code == 200
    assert resp.json()["ok"] is True


def test_missing_idempotency_key_is_422(client):
    match, token, raw, _ = _setup()
    resp = _post(client, raw, {"home_goals": 1, "away_goals": 0, "version": match.version})
    assert resp.status_code == 422
    assert "idempotency_key" in resp.json()["errors"]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_api_match_result.py -v`
Expected: FAIL — stub returns 501 / assertions fail.

- [ ] **Step 3: Implement the result view**

In `soccer/api/views.py`, add imports near the top:

```python
from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone

from soccer.models import Match, ResultSubmission
from soccer.services.match_writes import resolve_downstream_placeholders_best_effort
from soccer.views import (
    _coerce_nonneg_int,
    commit_match_result_cas,
    shadow_validate_match_payload,
)
```

Add the module-level helper:

```python
def _request_hash(home, away, comment):
    blob = json.dumps(
        {"home_goals": home, "away_goals": away, "comment": comment}, sort_keys=True
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()
```

Replace the `MatchResultAPIView` stub with:

```python
@method_decorator(csrf_exempt, name="dispatch")
class MatchResultAPIView(View):
    @method_decorator(ratelimit(key="ip", rate="120/h", method="POST", block=False))
    def post(self, request):
        if getattr(request, "limited", False):
            return JsonResponse({"ok": False, "reason": "rate_limited"}, status=429)
        token = authenticate_capability_token(request)
        if token is None:
            return JsonResponse({"ok": False, "reason": "unauthorized"}, status=401)

        body = self._parse_body(request)
        if body is None:
            return JsonResponse(
                {"ok": False, "reason": "invalid", "errors": {"__all__": ["malformed body"]}},
                status=422,
            )

        errors = {}
        home = _coerce_nonneg_int(body.get("home_goals"), "home_goals", errors)
        away = _coerce_nonneg_int(body.get("away_goals"), "away_goals", errors)
        version = _coerce_nonneg_int(body.get("version"), "version", errors)
        idem = body.get("idempotency_key")
        if not isinstance(idem, str) or not idem.strip():
            errors["idempotency_key"] = ["required"]
        comment = body.get("comment", "") or ""
        if not isinstance(comment, str):
            errors["comment"] = ["must be a string"]
        elif "\x00" in comment:
            errors["comment"] = ["must not contain NUL bytes"]
        if errors:
            return JsonResponse({"ok": False, "reason": "invalid", "errors": errors}, status=422)

        idem = idem.strip()[:128]
        comment = comment.strip()[:2000]
        req_hash = _request_hash(home, away, comment)

        prior = ResultSubmission.objects.filter(token=token, idempotency_key=idem).first()
        if prior is not None:
            if prior.request_hash != req_hash:
                return JsonResponse({"ok": False, "reason": "idempotency_key_reused"}, status=409)
            return JsonResponse(prior.response_body, status=prior.response_status)

        match = token.match
        tournament = match.stage.league.tournament
        hp, ap = Match.auto_points_for(home, away, tournament)
        payload = {
            "status": Match.Status.COMPLETED,
            "home_goals": home,
            "away_goals": away,
            "home_points": hp,
            "away_points": ap,
            "comment": comment,
            "reported_by": token.created_by,
            "reported_at": timezone.now(),
            "version": F("version") + 1,
            "updated_at": timezone.now(),
        }

        model_errors = shadow_validate_match_payload(match, payload)
        if model_errors:
            return JsonResponse(
                {"ok": False, "reason": "invalid", "errors": {k: list(v) for k, v in model_errors.items()}},
                status=422,
            )

        committed = commit_match_result_cas(
            match=match,
            payload=payload,
            submitted_version=version,
            actor=token.created_by,
            extra_filters={
                "status": Match.Status.SCHEDULED,
                "home_team__isnull": False,
                "away_team__isnull": False,
            },
        )
        if committed:
            propagation_failed = not resolve_downstream_placeholders_best_effort(
                match, actor=token.created_by, expected_feeder_version=match.version
            )
            out = self._success_body(match, propagation_failed)
            self._finalize(token, idem, req_hash, 200, out)
            return JsonResponse(out, status=200)

        current = Match.objects.get(pk=match.pk)
        if (
            current.status == Match.Status.COMPLETED
            and current.home_goals == home
            and current.away_goals == away
            and current.reported_by_id == token.created_by_id
        ):
            out = self._success_body(current, propagation_failed=False)
            self._finalize(token, idem, req_hash, 200, out)
            return JsonResponse(out, status=200)

        current_state = {
            "status": current.status,
            "home_goals": current.home_goals,
            "away_goals": current.away_goals,
            "version": current.version,
        }
        if current.status != Match.Status.SCHEDULED:
            return JsonResponse(
                {"ok": False, "reason": "terminal", "current": {**current_state, "reported_by": current.reported_by_id}},
                status=409,
            )
        return JsonResponse({"ok": False, "reason": "conflict", "current": current_state}, status=409)

    def _parse_body(self, request):
        if request.content_type == "application/json":
            try:
                raw = json.loads(request.body.decode("utf-8") or "{}")
            except json.JSONDecodeError:
                return None
            return raw if isinstance(raw, dict) else None
        return request.POST

    def _success_body(self, match, propagation_failed):
        return {
            "ok": True,
            "code": match.code,
            "home_goals": match.home_goals,
            "away_goals": match.away_goals,
            "home_points": match.home_points,
            "away_points": match.away_points,
            "version": match.version,
            "propagation_failed": propagation_failed,
        }

    def _finalize(self, token, idem, req_hash, status, out):
        try:
            with transaction.atomic():
                if token.consumed_at is None:
                    token.consumed_at = timezone.now()
                    token.save(update_fields=["consumed_at"])
                ResultSubmission.objects.create(
                    token=token,
                    idempotency_key=idem,
                    request_hash=req_hash,
                    response_status=status,
                    response_body=out,
                )
        except IntegrityError:
            # A concurrent finalize for the same key already won; nothing to do.
            pass
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest soccer/tests/test_api_match_result.py -v`
Expected: PASS (all cases).

- [ ] **Step 5: Commit**

```bash
git add soccer/api/views.py soccer/tests/test_api_match_result.py
git commit -F - <<'EOF'
feat: add POST /api/v1/soccer/match/result/

Implements the final-result write: idempotency replay, reuse of
commit_match_result_cas, terminal-vs-conflict classification on a CAS
miss, and a recognize-our-own-write rule so a retry after a lost response
returns the original 200 rather than a false conflict.

- Reuses _coerce_nonneg_int / shadow_validate_match_payload / auto_points
- Records ResultSubmission + consumes the token on success
- 429 on rate limit, 401 unauth, 422 invalid, 409 conflict/terminal/reuse
EOF
```

---

### Task 5: Session-authed token minting + match-page button

**Files:**
- Modify: `soccer/views.py` (add `MatchCapabilityTokenCreateView`; ensure imports for `settings`, `messages`, `redirect`, `render`, `get_object_or_404`, `MatchCapabilityToken`)
- Modify: `soccer/urls.py`
- Create: `templates/soccer/referee_app_handoff.html`
- Modify: `templates/soccer/match_edit.html` (add the button)
- Modify: `rcj_scoreboard/settings.py` (add `REFEREE_TOKEN_TTL`)
- Create: `soccer/tests/test_referee_app_mint.py`

**Interfaces:**
- Consumes: `EditorRequiredMixin` (sets `self.tournament`), `MatchCapabilityToken.mint`, `settings.REFEREE_TOKEN_TTL`.
- Produces: route `soccer:match_referee_app` at `t/<slug>/matches/<code>/referee-app/`, POST-only.

- [ ] **Step 1: Write the failing test**

```python
# soccer/tests/test_referee_app_mint.py
import pytest
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from soccer.models import Match, MatchCapabilityToken
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db


def _setup():
    tournament = TournamentFactory()
    league = LeagueFactory(tournament=tournament)
    stage = StageFactory(league=league)
    match = MatchFactory(
        stage=stage,
        home_team=TeamFactory(league=league),
        away_team=TeamFactory(league=league),
        status=Match.Status.SCHEDULED,
    )
    editor = UserFactory()
    TournamentMembershipFactory(
        user=editor, tournament=tournament, role=TournamentMembership.Role.EDITOR
    )
    return tournament, match, editor


def _url(tournament, match):
    return reverse("soccer:match_referee_app", kwargs={"slug": tournament.slug, "code": match.code})


def test_post_mints_token_and_returns_app_link(client):
    tournament, match, editor = _setup()
    client.force_login(editor)
    resp = client.post(_url(tournament, match))
    assert resp.status_code == 200
    assert resp["Cache-Control"] == "no-store"
    token = MatchCapabilityToken.objects.get(match=match)
    assert token.created_by_id == editor.pk
    assert b"/r/" in resp.content


def test_get_is_not_allowed(client):
    tournament, match, editor = _setup()
    client.force_login(editor)
    resp = client.get(_url(tournament, match))
    assert resp.status_code == 405


def test_anonymous_cannot_mint(client):
    tournament, match, _ = _setup()
    resp = client.post(_url(tournament, match))
    assert resp.status_code in (302, 403, 404)
    assert not MatchCapabilityToken.objects.filter(match=match).exists()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_referee_app_mint.py -v`
Expected: FAIL — `NoReverseMatch` for `soccer:match_referee_app`.

- [ ] **Step 3: Add the setting, the view, the URL, and the templates**

In `rcj_scoreboard/settings.py` (near other app constants):

```python
import datetime as _dt_ttl  # if datetime not already imported as a usable alias

REFEREE_TOKEN_TTL = _dt_ttl.timedelta(hours=3)
REFEREE_APP_STORE_URL = env(
    "REFEREE_APP_STORE_URL",
    default="https://play.google.com/store/apps/details?id=com.robocup.rcj_soccer",
)
```

(If `datetime` is already imported in settings, reuse it instead of the alias.)

In `soccer/views.py`, confirm/add imports:

```python
from django.conf import settings
from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render

from soccer.models import MatchCapabilityToken
```

Add the view:

```python
class MatchCapabilityTokenCreateView(EditorRequiredMixin, View):
    """POST-only: mint a per-match referee-app token and return the App Link.

    Auth is tournament-wide (EditorRequiredMixin), exactly like the result
    form — the capability token, not this gate, scopes the write to one match.
    """

    def post(self, request, *args, **kwargs):
        match = get_object_or_404(
            Match.objects.select_related("stage__league__tournament"),
            stage__league__tournament=self.tournament,
            code=self.kwargs["code"],
        )
        if match.status != Match.Status.SCHEDULED:
            messages.error(request, "Only scheduled matches can be opened in the referee app.")
            return redirect("soccer:match_edit", slug=self.tournament.slug, code=match.code)
        _token, raw = MatchCapabilityToken.mint(
            match=match, created_by=request.user, ttl=settings.REFEREE_TOKEN_TTL
        )
        app_link = request.build_absolute_uri(f"/r/{raw}")
        resp = render(
            request, "soccer/referee_app_handoff.html", {"app_link": app_link, "match": match}
        )
        resp["Cache-Control"] = "no-store"
        resp["Referrer-Policy"] = "no-referrer"
        return resp
```

In `soccer/urls.py`, add to `urlpatterns`:

```python
    path(
        "matches/<str:code>/referee-app/",
        views.MatchCapabilityTokenCreateView.as_view(),
        name="match_referee_app",
    ),
```

Create `templates/soccer/referee_app_handoff.html`:

```html
{% extends "base.html" %}
{% block content %}
  <h1>Open match {{ match.code }} in the referee app</h1>
  <p>Tap to open the RoboCup Soccer referee app on this device:</p>
  <p><a href="{{ app_link }}" rel="noreferrer">Open referee app</a></p>
{% endblock %}
```

In `templates/soccer/match_edit.html`, add near the existing form (inside the page, alongside the result form):

```html
<form method="post" action="{% url 'soccer:match_referee_app' slug=tournament.slug code=match.code %}">
  {% csrf_token %}
  <button type="submit">Open in referee app</button>
</form>
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest soccer/tests/test_referee_app_mint.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add soccer/views.py soccer/urls.py rcj_scoreboard/settings.py templates/soccer/referee_app_handoff.html templates/soccer/match_edit.html soccer/tests/test_referee_app_mint.py
git commit -F - <<'EOF'
feat: mint referee-app capability tokens from the match page

Adds a POST-only, Editor-gated action that mints a per-match capability
token as the logged-in referee and returns the App Link, with no-store /
no-referrer headers so the token is not cached.

- REFEREE_TOKEN_TTL setting (default 3h)
- "Open in referee app" button on the match-edit page (CSRF form)
EOF
```

---

### Task 6: App Link landing page + `.well-known` verification files

**Files:**
- Modify: `soccer/views.py` (add `RefereeAppLandingView`, `android_assetlinks`, `apple_app_site_association`)
- Modify: `rcj_scoreboard/urls.py` (add `/r/<token>/` and the two `.well-known` routes)
- Modify: `rcj_scoreboard/settings.py` (Android/iOS app identity settings)
- Create: `templates/soccer/referee_app_landing.html`
- Create: `soccer/tests/test_referee_app_link.py`

**Interfaces:**
- Produces: `/r/<str:token>/` (name `referee_app_link`), `/.well-known/assetlinks.json`, `/.well-known/apple-app-site-association`.

- [ ] **Step 1: Write the failing test**

```python
# soccer/tests/test_referee_app_link.py
import pytest
from django.test import override_settings
from django.urls import reverse

pytestmark = pytest.mark.django_db


def test_landing_page_sets_no_store_and_does_not_echo_token(client):
    resp = client.get("/r/abc.def/")
    assert resp.status_code == 200
    assert resp["Cache-Control"] == "no-store"
    assert b"abc.def" not in resp.content  # token never echoed into HTML


@override_settings(
    REFEREE_APP_ANDROID_PACKAGE="com.robocup.rcj_soccer",
    REFEREE_APP_ANDROID_SHA256_FINGERPRINTS=["AA:BB:CC"],
)
def test_assetlinks_json_shape(client):
    resp = client.get("/.well-known/assetlinks.json")
    assert resp.status_code == 200
    data = resp.json()
    assert data[0]["target"]["package_name"] == "com.robocup.rcj_soccer"
    assert data[0]["target"]["sha256_cert_fingerprints"] == ["AA:BB:CC"]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_referee_app_link.py -v`
Expected: FAIL — 404 for `/r/abc.def/` and `/.well-known/assetlinks.json`.

- [ ] **Step 3: Add settings, views, routes, and the template**

In `rcj_scoreboard/settings.py`:

```python
REFEREE_APP_ANDROID_PACKAGE = env("REFEREE_APP_ANDROID_PACKAGE", default="com.robocup.rcj_soccer")
REFEREE_APP_ANDROID_SHA256_FINGERPRINTS = env.list("REFEREE_APP_ANDROID_SHA256_FINGERPRINTS", default=[])
REFEREE_APP_IOS_APP_IDS = env.list("REFEREE_APP_IOS_APP_IDS", default=[])
```

In `soccer/views.py`:

```python
from django.http import JsonResponse  # if not already imported


class RefereeAppLandingView(View):
    """Fallback page for the App Link when the app is not installed.

    When the app IS installed the OS intercepts /r/<token> and this view is
    never hit. It never echoes the token into the (cacheable) HTML.
    """

    def get(self, request, token):
        resp = render(
            request,
            "soccer/referee_app_landing.html",
            {"store_url": settings.REFEREE_APP_STORE_URL},
        )
        resp["Cache-Control"] = "no-store"
        resp["Referrer-Policy"] = "no-referrer"
        return resp


def android_assetlinks(request):
    return JsonResponse(
        [
            {
                "relation": ["delegate_permission/common.handle_all_urls"],
                "target": {
                    "namespace": "android_app",
                    "package_name": settings.REFEREE_APP_ANDROID_PACKAGE,
                    "sha256_cert_fingerprints": settings.REFEREE_APP_ANDROID_SHA256_FINGERPRINTS,
                },
            }
        ],
        safe=False,
    )


def apple_app_site_association(request):
    return JsonResponse(
        {
            "applinks": {
                "apps": [],
                "details": [
                    {"appID": app_id, "paths": ["/r/*"]}
                    for app_id in settings.REFEREE_APP_IOS_APP_IDS
                ],
            }
        }
    )
```

In `rcj_scoreboard/urls.py`, add to `urlpatterns` (import the callables/view from `soccer.views`):

```python
from soccer.views import (
    RefereeAppLandingView,
    android_assetlinks,
    apple_app_site_association,
)

    path("r/<str:token>/", RefereeAppLandingView.as_view(), name="referee_app_link"),
    path(".well-known/assetlinks.json", android_assetlinks, name="android_assetlinks"),
    path(".well-known/apple-app-site-association", apple_app_site_association, name="apple_app_site_association"),
```

Create `templates/soccer/referee_app_landing.html`:

```html
{% extends "base.html" %}
{% block content %}
  <h1>RoboCup Soccer referee app</h1>
  <p>If the app didn't open automatically, install it and try the link again:</p>
  <p><a href="{{ store_url }}" rel="noreferrer">Get the app</a></p>
{% endblock %}
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest soccer/tests/test_referee_app_link.py -v`
Expected: PASS.

> Deploy note (not code): the real Android SHA-256 fingerprint(s) and iOS appID come from the Flutter app's signing config (keystore / Play App Signing / Apple Developer account) in the `soccer-referee-app` repo, supplied via the `REFEREE_APP_*` env vars. Until set, the lists are empty and App Link auto-verification will not engage — the landing fallback still works.

- [ ] **Step 5: Commit**

```bash
git add soccer/views.py rcj_scoreboard/urls.py rcj_scoreboard/settings.py templates/soccer/referee_app_landing.html soccer/tests/test_referee_app_link.py
git commit -F - <<'EOF'
feat: add App Link landing page and .well-known verification files

Serves the /r/<token> fallback page (no-store, never echoes the token)
and the assetlinks.json / apple-app-site-association files that bind the
HTTPS links to the referee app, driven by REFEREE_APP_* settings.
EOF
```

---

### Task 7: Redact capability tokens from application logs

**Files:**
- Create: `core/logging_filters.py`
- Modify: `rcj_scoreboard/settings.py` (attach the filter to the `LOGGING` handlers)
- Create: `core/tests/test_logging_filters.py`

**Interfaces:**
- Produces: `core.logging_filters.RedactRefereeToken` (a `logging.Filter`).

- [ ] **Step 1: Write the failing test**

```python
# core/tests/test_logging_filters.py
import logging

from core.logging_filters import RedactRefereeToken


def test_redacts_token_in_path_message():
    f = RedactRefereeToken()
    rec = logging.LogRecord("x", logging.INFO, "", 0, 'GET /r/sel.secret HTTP/1.1', None, None)
    assert f.filter(rec) is True
    assert "sel.secret" not in rec.getMessage()
    assert "/r/[redacted]" in rec.getMessage()


def test_redacts_token_in_args():
    f = RedactRefereeToken()
    rec = logging.LogRecord("x", logging.INFO, "", 0, "%s", ("/r/sel.secret",), None)
    f.filter(rec)
    assert "sel.secret" not in rec.getMessage()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest core/tests/test_logging_filters.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'core.logging_filters'`.

- [ ] **Step 3: Implement the filter and wire it**

Create `core/logging_filters.py`:

```python
"""Logging filter that scrubs referee capability tokens from log records.

The App Link path is /r/<selector>.<secret>; the secret must never persist
in application logs. Proxy/gunicorn access logs are redacted separately at
deploy time (kind:ops); this covers Django's own loggers.
"""

import logging
import re

_TOKEN_RE = re.compile(r"/r/[^/\s\"']+")
_REPLACEMENT = "/r/[redacted]"


def _scrub(value):
    return _TOKEN_RE.sub(_REPLACEMENT, value) if isinstance(value, str) else value


class RedactRefereeToken(logging.Filter):
    def filter(self, record):
        if isinstance(record.msg, str):
            record.msg = _scrub(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(_scrub(a) for a in record.args)
        elif isinstance(record.args, dict):
            record.args = {k: _scrub(v) for k, v in record.args.items()}
        return True
```

In `rcj_scoreboard/settings.py`, inside the `LOGGING` dict, add a `filters` entry and attach it to the console handler (adapt to the existing handler name):

```python
LOGGING["filters"] = {
    **LOGGING.get("filters", {}),
    "redact_referee_token": {"()": "core.logging_filters.RedactRefereeToken"},
}
for _handler in LOGGING.get("handlers", {}).values():
    _handler.setdefault("filters", []).append("redact_referee_token")
```

(If `LOGGING` is defined as a literal, add `"filters": [...]` to each handler and the `filters` block inline instead of mutating it.)

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest core/tests/test_logging_filters.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add core/logging_filters.py rcj_scoreboard/settings.py core/tests/test_logging_filters.py
git commit -F - <<'EOF'
feat: redact referee capability tokens from application logs

Adds a logging.Filter that replaces /r/<token> with /r/[redacted] in
Django log records so the secret half of a capability link is never
persisted. Proxy/gunicorn access-log redaction is a separate deploy step.
EOF
```

---

### Task 8: Full-suite regression + spec coverage check

**Files:** none (verification task).

- [ ] **Step 1: Run the whole test suite**

Run: `uv run pytest -q`
Expected: PASS (no regressions in existing soccer/core tests).

- [ ] **Step 2: Run linters/formatters**

Run: `uv run ruff check . && uv run ruff format --check .`
Expected: clean (pre-commit hooks also enforce this).

- [ ] **Step 3: Manual smoke (optional)**

Run: `uv run python manage.py migrate && uv run python manage.py runserver`
Then mint a token from a match-edit page as an Editor, confirm `/api/v1/soccer/match/` returns the config with the `Authorization: Bearer <token>` header, and `POST /api/v1/soccer/match/result/` completes the match.

- [ ] **Step 4: Commit (if any lint fixups were needed)**

```bash
git add -A && git commit -F - <<'EOF'
chore: lint + full-suite green for referee result API
EOF
```

---

## Self-Review

**Spec coverage:**
- §4.1 GET match-detail → Task 3. §4.2 POST result (idempotency, CAS reuse, terminal/conflict classification, recognize-own-write) → Task 4. §4.3 mint (POST+CSRF, tournament-wide auth, no-store) → Task 5. §5.1/§5.2 models (split token, single-use, unique idempotency) → Task 1. Auth recheck-at-use → Task 2. App Links + `.well-known` + `/r/<token>` fallback → Task 6. Log redaction → Task 7. Rate limiting → Tasks 3+4. Full regression → Task 8.
- Out of scope per spec and not planned: Flutter app, live MQTT path, the deferred `User`↔`Referee` assignment gate (issue #59).

**Placeholder scan:** No "TBD"/"handle errors" placeholders; the only externally-sourced values (Android fingerprint, iOS appID) are settings-driven with an explicit deploy note, not code placeholders.

**Type consistency:** `authenticate_capability_token` returns a `MatchCapabilityToken | None` and is used identically in Tasks 3 and 4. `MatchCapabilityToken.mint(*, match, created_by, ttl) -> (token, raw)` used identically in Tasks 1, 2, 5. Route names `soccer_api:match_detail` / `soccer_api:match_result` / `soccer:match_referee_app` / `referee_app_link` consistent across tasks and templates.
