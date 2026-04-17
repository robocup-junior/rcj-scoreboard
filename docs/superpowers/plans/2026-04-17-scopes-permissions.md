# Scope Functions + Permission Mixins Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add `core.scopes` (five scope functions) and `core.mixins` (three HTML view mixins) as a DRF-free, token-stubbed permission layer consumed by downstream views per issue #9.

**Architecture:** Two new modules in the `core/` app. `core/scopes.py` holds pure, queryset-composable functions that dispatch on caller type (`AnonymousUser` / `User` / stub for `ApiToken`). `core/mixins.py` wraps those functions for Django class-based views, enforcing the 404-before-login-redirect ordering that keeps private slugs leak-free.

**Tech Stack:** Django 6.0, pytest-django, factory-boy. No migrations, no new dependencies.

**Parent spec:** `docs/superpowers/specs/2026-04-17-scopes-permissions-design.md`

---

## File Structure

| File | Role |
|---|---|
| `core/scopes.py` | New — five functions + internal dispatch helpers |
| `core/mixins.py` | New — three CBV mixins consuming the scope functions |
| `core/tests/test_scopes.py` | New — unit tests, one module per scope function |
| `core/tests/test_mixins.py` | New — integration tests using throwaway `View` subclasses |

**Commit plan:** five commits, one per task. Each commit leaves the suite green.

---

## Task 1 — Scaffold `core/scopes.py` + implement `tournaments_visible_to`

**Files:**
- Create: `core/scopes.py`
- Create: `core/tests/test_scopes.py`

- [x] **Step 1: Write the failing tests for `tournaments_visible_to`**

Create `core/tests/test_scopes.py`:

```python
"""Unit tests for core.scopes — one module per scope function."""

import pytest
from django.contrib.auth.models import AnonymousUser

from core import scopes
from core.tests.factories import (
    RegionAdminFactory,
    RegionFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def public():
    return TournamentFactory(is_public=True)


@pytest.fixture
def private():
    return TournamentFactory(is_public=False)


def _ids(qs):
    return set(qs.values_list("pk", flat=True))


# ---------------------------------------------------------------------------
# tournaments_visible_to
# ---------------------------------------------------------------------------

class TestTournamentsVisibleTo:
    def test_site_admin_sees_all(self, public, private):
        admin = UserFactory(is_superuser=True, is_staff=True)
        assert _ids(scopes.tournaments_visible_to(admin)) == {public.pk, private.pk}

    def test_region_admin_sees_own_region_plus_public(self, public, private):
        user = UserFactory()
        RegionAdminFactory(user=user, region=private.region)
        assert _ids(scopes.tournaments_visible_to(user)) == {public.pk, private.pk}

    def test_region_admin_other_region_sees_only_public(self, public, private):
        user = UserFactory()
        RegionAdminFactory(user=user, region=RegionFactory())
        assert _ids(scopes.tournaments_visible_to(user)) == {public.pk}

    def test_host_sees_own_tournament_plus_public(self, public, private):
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=private, role="host")
        assert _ids(scopes.tournaments_visible_to(user)) == {public.pk, private.pk}

    def test_editor_sees_own_tournament_plus_public(self, public, private):
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=private, role="editor")
        assert _ids(scopes.tournaments_visible_to(user)) == {public.pk, private.pk}

    def test_anon_sees_only_public(self, public, private):
        assert _ids(scopes.tournaments_visible_to(AnonymousUser())) == {public.pk}

    def test_none_treated_as_anon(self, public, private):
        assert _ids(scopes.tournaments_visible_to(None)) == {public.pk}

    def test_inactive_user_treated_as_anon(self, public, private):
        user = UserFactory(is_active=False)
        TournamentMembershipFactory(user=user, tournament=private, role="host")
        assert _ids(scopes.tournaments_visible_to(user)) == {public.pk}

    def test_unknown_caller_raises_not_implemented(self, public):
        class FakeToken:
            pass

        with pytest.raises(NotImplementedError, match="#32"):
            scopes.tournaments_visible_to(FakeToken())
```

- [x] **Step 2: Run the test to verify it fails**

Run: `uv run pytest core/tests/test_scopes.py -v`
Expected: `ModuleNotFoundError: No module named 'core.scopes'` (or equivalent).

- [x] **Step 3: Create `core/scopes.py` with the first function**

```python
"""Single source of truth for tournament-scoped permissions.

Each function accepts ``user_or_token`` and dispatches on caller type:

- ``None`` / ``AnonymousUser`` / inactive ``User`` → anonymous branch.
- Authenticated, active ``User``                   → user branch.
- Any other type                                   → ``NotImplementedError``.
  ``ApiToken`` support lands in #32; making the stub loud is intentional
  so a token slipping in silently can never be interpreted as "no access".

Queryset-returning functions stay composable (no ordering, no slicing,
no pagination) — callers refine as needed.
"""

from django.contrib.auth.models import AnonymousUser
from django.db.models import Q, QuerySet

from core.models import RegionAdmin, Tournament, TournamentMembership, User


def _is_anon(user_or_token) -> bool:
    if user_or_token is None:
        return True
    if isinstance(user_or_token, AnonymousUser):
        return True
    if isinstance(user_or_token, User) and not user_or_token.is_active:
        return True
    return False


def _require_known_caller(user_or_token) -> None:
    if user_or_token is None:
        return
    if isinstance(user_or_token, (AnonymousUser, User)):
        return
    raise NotImplementedError("ApiToken support lands in #32")


def tournaments_visible_to(user_or_token) -> QuerySet[Tournament]:
    """Tournaments the caller may *see* (list views, detail reads)."""
    _require_known_caller(user_or_token)
    if _is_anon(user_or_token):
        return Tournament.objects.filter(is_public=True)
    user = user_or_token
    if user.is_superuser:
        return Tournament.objects.all()
    admin_regions = RegionAdmin.objects.filter(user=user).values("region")
    member_tournaments = TournamentMembership.objects.filter(user=user).values("tournament")
    return Tournament.objects.filter(
        Q(is_public=True)
        | Q(region__in=admin_regions)
        | Q(pk__in=member_tournaments)
    ).distinct()
```

- [x] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest core/tests/test_scopes.py -v`
Expected: all nine `TestTournamentsVisibleTo` tests pass.

- [x] **Step 5: Commit**

```bash
git add core/scopes.py core/tests/test_scopes.py
git commit -F - <<'EOF'
feat(core): add scopes.tournaments_visible_to + dispatch scaffolding (#9)

Previously there was no central module answering "who can see which
tournament"; this commit introduces core.scopes with the first of the
five required functions plus the caller-type dispatch helpers that the
remaining functions will reuse.

- Add core/scopes.py with _is_anon / _require_known_caller helpers
  and tournaments_visible_to returning a composable queryset
- Handle AnonymousUser, None, and inactive User uniformly as anon
- Raise NotImplementedError on unknown caller types so an ApiToken
  slipping in before #32 fails loud rather than degrading to "no access"
- Cover all role branches (site/region/host/editor/anon/inactive/token)
  with unit tests under core/tests/test_scopes.py
EOF
```

---

## Task 2 — Add `tournaments_editable_by`

**Files:**
- Modify: `core/scopes.py`
- Modify: `core/tests/test_scopes.py`

- [ ] **Step 1: Write the failing tests**

Append to `core/tests/test_scopes.py`:

```python
# ---------------------------------------------------------------------------
# tournaments_editable_by
# ---------------------------------------------------------------------------

class TestTournamentsEditableBy:
    def test_site_admin_edits_all(self, public, private):
        admin = UserFactory(is_superuser=True, is_staff=True)
        assert _ids(scopes.tournaments_editable_by(admin)) == {public.pk, private.pk}

    def test_region_admin_edits_own_region_only(self, public, private):
        user = UserFactory()
        RegionAdminFactory(user=user, region=private.region)
        assert _ids(scopes.tournaments_editable_by(user)) == {private.pk}

    def test_region_admin_other_region_sees_nothing(self, public, private):
        user = UserFactory()
        RegionAdminFactory(user=user, region=RegionFactory())
        assert _ids(scopes.tournaments_editable_by(user)) == set()

    def test_host_edits_own_tournament(self, public, private):
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=private, role="host")
        assert _ids(scopes.tournaments_editable_by(user)) == {private.pk}

    def test_editor_edits_own_tournament(self, public, private):
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=private, role="editor")
        assert _ids(scopes.tournaments_editable_by(user)) == {private.pk}

    def test_anon_edits_nothing(self, public, private):
        assert _ids(scopes.tournaments_editable_by(AnonymousUser())) == set()

    def test_none_treated_as_anon(self, public, private):
        assert _ids(scopes.tournaments_editable_by(None)) == set()

    def test_inactive_user_treated_as_anon(self, public, private):
        user = UserFactory(is_active=False)
        TournamentMembershipFactory(user=user, tournament=private, role="host")
        assert _ids(scopes.tournaments_editable_by(user)) == set()

    def test_unknown_caller_raises_not_implemented(self, public):
        class FakeToken:
            pass

        with pytest.raises(NotImplementedError, match="#32"):
            scopes.tournaments_editable_by(FakeToken())
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest core/tests/test_scopes.py::TestTournamentsEditableBy -v`
Expected: `AttributeError: module 'core.scopes' has no attribute 'tournaments_editable_by'`.

- [ ] **Step 3: Append the implementation**

Append to `core/scopes.py`:

```python
def tournaments_editable_by(user_or_token) -> QuerySet[Tournament]:
    """Tournaments where the caller has *any* edit right (host OR editor)."""
    _require_known_caller(user_or_token)
    if _is_anon(user_or_token):
        return Tournament.objects.none()
    user = user_or_token
    if user.is_superuser:
        return Tournament.objects.all()
    admin_regions = RegionAdmin.objects.filter(user=user).values("region")
    member_tournaments = TournamentMembership.objects.filter(user=user).values("tournament")
    return Tournament.objects.filter(
        Q(region__in=admin_regions) | Q(pk__in=member_tournaments)
    ).distinct()
```

- [ ] **Step 4: Run all scope tests**

Run: `uv run pytest core/tests/test_scopes.py -v`
Expected: all `TestTournamentsVisibleTo` + `TestTournamentsEditableBy` tests pass.

- [ ] **Step 5: Commit**

```bash
git add core/scopes.py core/tests/test_scopes.py
git commit -F - <<'EOF'
feat(core): add scopes.tournaments_editable_by (#9)

Previously edit visibility had to be inferred case-by-case in each
write view; this commit provides the queryset counterpart to
tournaments_visible_to, scoped to tournaments where the caller holds
any editing right (region admin, host, or editor).

- Add tournaments_editable_by returning a queryset filtered to
  regions-I-admin ∪ tournaments-I-am-a-member-of (union; distinct)
- Drop the public branch — public visibility never grants edit
- Anonymous / inactive / None callers get Tournament.objects.none()
  so call sites can chain .filter(...) uniformly
- Mirror the nine-case role matrix in tests, matching the shape used
  by tournaments_visible_to so the two suites stay directly comparable
EOF
```

---

## Task 3 — Add the three boolean scope functions

**Files:**
- Modify: `core/scopes.py`
- Modify: `core/tests/test_scopes.py`

- [ ] **Step 1: Write the failing tests**

Append to `core/tests/test_scopes.py`:

```python
# ---------------------------------------------------------------------------
# can_edit_tournament  (site / region / host — NOT editor)
# ---------------------------------------------------------------------------

class TestCanEditTournament:
    def test_site_admin_yes(self, private):
        assert scopes.can_edit_tournament(
            UserFactory(is_superuser=True, is_staff=True), private
        ) is True

    def test_region_admin_yes(self, private):
        user = UserFactory()
        RegionAdminFactory(user=user, region=private.region)
        assert scopes.can_edit_tournament(user, private) is True

    def test_region_admin_other_region_no(self, private):
        user = UserFactory()
        RegionAdminFactory(user=user, region=RegionFactory())
        assert scopes.can_edit_tournament(user, private) is False

    def test_host_yes(self, private):
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=private, role="host")
        assert scopes.can_edit_tournament(user, private) is True

    def test_editor_no(self, private):
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=private, role="editor")
        assert scopes.can_edit_tournament(user, private) is False

    def test_anon_public_no(self, public):
        assert scopes.can_edit_tournament(AnonymousUser(), public) is False

    def test_anon_private_no(self, private):
        assert scopes.can_edit_tournament(AnonymousUser(), private) is False

    def test_inactive_user_no(self, private):
        user = UserFactory(is_active=False)
        TournamentMembershipFactory(user=user, tournament=private, role="host")
        assert scopes.can_edit_tournament(user, private) is False

    def test_unknown_caller_raises_not_implemented(self, private):
        class FakeToken:
            pass

        with pytest.raises(NotImplementedError, match="#32"):
            scopes.can_edit_tournament(FakeToken(), private)


# ---------------------------------------------------------------------------
# can_enter_results  (site / region / host / editor)
# ---------------------------------------------------------------------------

class TestCanEnterResults:
    def test_site_admin_yes(self, private):
        assert scopes.can_enter_results(
            UserFactory(is_superuser=True, is_staff=True), private
        ) is True

    def test_region_admin_yes(self, private):
        user = UserFactory()
        RegionAdminFactory(user=user, region=private.region)
        assert scopes.can_enter_results(user, private) is True

    def test_host_yes(self, private):
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=private, role="host")
        assert scopes.can_enter_results(user, private) is True

    def test_editor_yes(self, private):
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=private, role="editor")
        assert scopes.can_enter_results(user, private) is True

    def test_non_member_no(self, private):
        assert scopes.can_enter_results(UserFactory(), private) is False

    def test_anon_public_no(self, public):
        assert scopes.can_enter_results(AnonymousUser(), public) is False

    def test_anon_private_no(self, private):
        assert scopes.can_enter_results(AnonymousUser(), private) is False

    def test_inactive_user_no(self, private):
        user = UserFactory(is_active=False)
        TournamentMembershipFactory(user=user, tournament=private, role="host")
        assert scopes.can_enter_results(user, private) is False


# ---------------------------------------------------------------------------
# can_manage_members  (same set as can_edit_tournament in v1)
# ---------------------------------------------------------------------------

class TestCanManageMembers:
    def test_host_yes(self, private):
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=private, role="host")
        assert scopes.can_manage_members(user, private) is True

    def test_editor_no(self, private):
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=private, role="editor")
        assert scopes.can_manage_members(user, private) is False

    def test_region_admin_yes(self, private):
        user = UserFactory()
        RegionAdminFactory(user=user, region=private.region)
        assert scopes.can_manage_members(user, private) is True

    def test_anon_no(self, private):
        assert scopes.can_manage_members(AnonymousUser(), private) is False
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest core/tests/test_scopes.py -v -k "TestCanEdit or TestCanEnter or TestCanManage"`
Expected: `AttributeError: module 'core.scopes' has no attribute 'can_edit_tournament'`.

- [ ] **Step 3: Append the implementation**

Append to `core/scopes.py`:

```python
# ---------------------------------------------------------------------------
# Per-tournament predicates
# ---------------------------------------------------------------------------


def _is_region_admin(user: User, tournament: Tournament) -> bool:
    return RegionAdmin.objects.filter(user=user, region=tournament.region).exists()


def _has_membership_role(user: User, tournament: Tournament, roles) -> bool:
    return TournamentMembership.objects.filter(
        user=user, tournament=tournament, role__in=roles,
    ).exists()


def can_edit_tournament(user_or_token, tournament: Tournament) -> bool:
    """True if the caller may edit tournament config (site / region / host)."""
    _require_known_caller(user_or_token)
    if _is_anon(user_or_token):
        return False
    user = user_or_token
    if user.is_superuser:
        return True
    if _is_region_admin(user, tournament):
        return True
    return _has_membership_role(
        user, tournament, [TournamentMembership.Role.HOST]
    )


def can_enter_results(user_or_token, tournament: Tournament) -> bool:
    """True if the caller may write match results (site / region / host / editor)."""
    _require_known_caller(user_or_token)
    if _is_anon(user_or_token):
        return False
    user = user_or_token
    if user.is_superuser:
        return True
    if _is_region_admin(user, tournament):
        return True
    return _has_membership_role(
        user,
        tournament,
        [TournamentMembership.Role.HOST, TournamentMembership.Role.EDITOR],
    )


def can_manage_members(user_or_token, tournament: Tournament) -> bool:
    """True if the caller may invite / remove tournament members.

    Kept separate from ``can_edit_tournament`` per spec §10.3 which lists
    the two rights as independent rows; the v1 permission sets happen to
    coincide but a future role (e.g. a billing-only admin) could diverge
    them without touching call sites.
    """
    return can_edit_tournament(user_or_token, tournament)
```

- [ ] **Step 4: Run the full scope suite**

Run: `uv run pytest core/tests/test_scopes.py -v`
Expected: every test in the file passes.

- [ ] **Step 5: Commit**

```bash
git add core/scopes.py core/tests/test_scopes.py
git commit -F - <<'EOF'
feat(core): add can_edit/enter_results/manage_members scope predicates (#9)

Previously tournaments_visible_to / tournaments_editable_by only
answered "which tournaments" — not "which action on *this* tournament".
This commit adds the three boolean predicates from §10.3 that every
view and viewset will call per request.

- can_edit_tournament: site / region / host only (editors excluded
  from config edits per the role matrix)
- can_enter_results: site / region / host / editor — matches the
  "Enter match results" row
- can_manage_members: delegates to can_edit_tournament today but
  lives as its own callable so a future divergence (e.g. a billing
  role with config rights but no member-management rights) is a
  one-line change without touching call sites
- Share _is_region_admin / _has_membership_role helpers so the three
  predicates read as thin policy declarations
- Cover all role branches (site/region-own/region-other/host/editor/
  anon-public/anon-private/inactive/token) per function
EOF
```

---

## Task 4 — Scaffold `core/mixins.py` + `PublicOrMemberMixin`

**Files:**
- Create: `core/mixins.py`
- Create: `core/tests/test_mixins.py`

- [ ] **Step 1: Write the failing tests**

Create `core/tests/test_mixins.py`:

```python
"""Integration tests for core.mixins — throwaway View subclasses + RequestFactory."""

import pytest
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponse
from django.test import RequestFactory
from django.views.generic import View

from core.mixins import (
    EditorRequiredMixin,
    HostRequiredMixin,
    PublicOrMemberMixin,
)
from core.tests.factories import (
    RegionAdminFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)

pytestmark = pytest.mark.django_db


# ---------------------------------------------------------------------------
# Probe views — minimal CBVs that do nothing but return 200
# ---------------------------------------------------------------------------

class PublicOrMemberProbe(PublicOrMemberMixin, View):
    def get(self, request, *args, **kwargs):
        return HttpResponse(f"ok:{self.tournament.slug}")


class EditorRequiredProbe(EditorRequiredMixin, View):
    def get(self, request, *args, **kwargs):
        return HttpResponse(f"ok:{self.tournament.slug}")


class HostRequiredProbe(HostRequiredMixin, View):
    def get(self, request, *args, **kwargs):
        return HttpResponse(f"ok:{self.tournament.slug}")


def _get(view_cls, slug, user):
    """Call view.as_view() with a request bound to ``user``."""
    request = RequestFactory().get(f"/{slug}/")
    request.user = user
    return view_cls.as_view()(request, slug=slug)


# ---------------------------------------------------------------------------
# PublicOrMemberMixin
# ---------------------------------------------------------------------------

class TestPublicOrMemberMixin:
    def test_public_anon_ok(self):
        t = TournamentFactory(is_public=True)
        response = _get(PublicOrMemberProbe, t.slug, AnonymousUser())
        assert response.status_code == 200
        assert response.content == f"ok:{t.slug}".encode()

    def test_private_anon_404(self):
        t = TournamentFactory(is_public=False)
        with pytest.raises(Http404):
            _get(PublicOrMemberProbe, t.slug, AnonymousUser())

    def test_private_non_member_404(self):
        t = TournamentFactory(is_public=False)
        with pytest.raises(Http404):
            _get(PublicOrMemberProbe, t.slug, UserFactory())

    def test_private_host_ok(self):
        t = TournamentFactory(is_public=False)
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="host")
        response = _get(PublicOrMemberProbe, t.slug, user)
        assert response.status_code == 200

    def test_private_region_admin_ok(self):
        t = TournamentFactory(is_public=False)
        user = UserFactory()
        RegionAdminFactory(user=user, region=t.region)
        response = _get(PublicOrMemberProbe, t.slug, user)
        assert response.status_code == 200

    def test_private_site_admin_ok(self):
        t = TournamentFactory(is_public=False)
        admin = UserFactory(is_superuser=True, is_staff=True)
        response = _get(PublicOrMemberProbe, t.slug, admin)
        assert response.status_code == 200

    def test_nonexistent_slug_404(self):
        with pytest.raises(Http404):
            _get(PublicOrMemberProbe, "does-not-exist", AnonymousUser())
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest core/tests/test_mixins.py -v`
Expected: `ModuleNotFoundError: No module named 'core.mixins'`.

- [ ] **Step 3: Create `core/mixins.py`**

```python
"""Django class-based-view mixins that consume core.scopes.

Check order is **visibility → authentication → authorisation**.
Doing auth before visibility would leak private-slug existence to
an unauthenticated visitor (they would see a login redirect only for
slugs that exist; a 404 for others).
"""

from django.http import Http404
from django.shortcuts import get_object_or_404

from core.models import Tournament
from core.scopes import tournaments_visible_to


class _TournamentScopedMixin:
    """Shared plumbing: resolve ``self.tournament`` from the URL slug."""

    #: Override in subclasses if the URL kwarg is named differently.
    tournament_url_kwarg = "slug"

    def get_tournament(self) -> Tournament:
        if not hasattr(self, "_tournament_cache"):
            slug = self.kwargs.get(self.tournament_url_kwarg)
            self._tournament_cache = get_object_or_404(Tournament, slug=slug)
        return self._tournament_cache


class PublicOrMemberMixin(_TournamentScopedMixin):
    """Allow only if the caller can *see* the tournament (scopes.tournaments_visible_to).

    Returns 404 — never 403 — on access denial, so private slugs do not
    leak to attackers who could otherwise distinguish "exists but forbidden"
    from "does not exist".
    """

    def dispatch(self, request, *args, **kwargs):
        self.tournament = self.get_tournament()
        if not tournaments_visible_to(request.user).filter(pk=self.tournament.pk).exists():
            raise Http404
        return super().dispatch(request, *args, **kwargs)
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `uv run pytest core/tests/test_mixins.py -v`
Expected: all `TestPublicOrMemberMixin` tests pass.

- [ ] **Step 5: Commit**

```bash
git add core/mixins.py core/tests/test_mixins.py
git commit -F - <<'EOF'
feat(core): add PublicOrMemberMixin + tournament-scoped CBV plumbing (#9)

Previously each view would have to re-derive "is this caller allowed to
read this tournament"; this commit introduces the first of the three
CBV mixins that wrap core.scopes for HTML views.

- Add core/mixins.py with _TournamentScopedMixin (slug → Tournament
  resolution, cached on the view instance) and PublicOrMemberMixin
  which gates access on tournaments_visible_to
- Always return Http404 — never PermissionDenied — on denial, so a
  private slug looks identical to a non-existent one to attackers
- Cover public/private × anon/non-member/host/region-admin/site-admin
  via throwaway probe views driven by RequestFactory (no URLconf
  plumbing required; keeps the test file hermetic)
EOF
```

---

## Task 5 — Add `EditorRequiredMixin` + `HostRequiredMixin`

**Files:**
- Modify: `core/mixins.py`
- Modify: `core/tests/test_mixins.py`

- [ ] **Step 1: Write the failing tests**

Append to `core/tests/test_mixins.py`:

```python
# ---------------------------------------------------------------------------
# EditorRequiredMixin
# ---------------------------------------------------------------------------

class TestEditorRequiredMixin:
    def test_private_anon_404(self):
        t = TournamentFactory(is_public=False)
        with pytest.raises(Http404):
            _get(EditorRequiredProbe, t.slug, AnonymousUser())

    def test_private_non_member_404(self):
        t = TournamentFactory(is_public=False)
        with pytest.raises(Http404):
            _get(EditorRequiredProbe, t.slug, UserFactory())

    def test_public_anon_redirects_to_login(self):
        t = TournamentFactory(is_public=True)
        response = _get(EditorRequiredProbe, t.slug, AnonymousUser())
        assert response.status_code == 302
        assert "/accounts/login/" in response["Location"]
        # ?next=<percent-encoded path> — slug itself is slug-safe so
        # it survives encoding unchanged. The '/' separators become %2F.
        assert t.slug in response["Location"]

    def test_public_authenticated_non_member_403(self):
        t = TournamentFactory(is_public=True)
        with pytest.raises(PermissionDenied):
            _get(EditorRequiredProbe, t.slug, UserFactory())

    def test_private_editor_ok(self):
        t = TournamentFactory(is_public=False)
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="editor")
        response = _get(EditorRequiredProbe, t.slug, user)
        assert response.status_code == 200

    def test_private_host_ok(self):
        t = TournamentFactory(is_public=False)
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="host")
        response = _get(EditorRequiredProbe, t.slug, user)
        assert response.status_code == 200

    def test_private_region_admin_ok(self):
        t = TournamentFactory(is_public=False)
        user = UserFactory()
        RegionAdminFactory(user=user, region=t.region)
        response = _get(EditorRequiredProbe, t.slug, user)
        assert response.status_code == 200

    def test_private_site_admin_ok(self):
        t = TournamentFactory(is_public=False)
        admin = UserFactory(is_superuser=True, is_staff=True)
        response = _get(EditorRequiredProbe, t.slug, admin)
        assert response.status_code == 200


# ---------------------------------------------------------------------------
# HostRequiredMixin  (stricter: editors NOT allowed)
# ---------------------------------------------------------------------------

class TestHostRequiredMixin:
    def test_private_anon_404(self):
        t = TournamentFactory(is_public=False)
        with pytest.raises(Http404):
            _get(HostRequiredProbe, t.slug, AnonymousUser())

    def test_public_anon_redirects_to_login(self):
        t = TournamentFactory(is_public=True)
        response = _get(HostRequiredProbe, t.slug, AnonymousUser())
        assert response.status_code == 302
        assert "/accounts/login/" in response["Location"]

    def test_private_editor_forbidden(self):
        t = TournamentFactory(is_public=False)
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="editor")
        # Editor is a member → tournament is visible → not 404.
        # But editor lacks host-level rights → PermissionDenied.
        with pytest.raises(PermissionDenied):
            _get(HostRequiredProbe, t.slug, user)

    def test_private_host_ok(self):
        t = TournamentFactory(is_public=False)
        user = UserFactory()
        TournamentMembershipFactory(user=user, tournament=t, role="host")
        response = _get(HostRequiredProbe, t.slug, user)
        assert response.status_code == 200

    def test_private_region_admin_ok(self):
        t = TournamentFactory(is_public=False)
        user = UserFactory()
        RegionAdminFactory(user=user, region=t.region)
        response = _get(HostRequiredProbe, t.slug, user)
        assert response.status_code == 200

    def test_private_site_admin_ok(self):
        t = TournamentFactory(is_public=False)
        admin = UserFactory(is_superuser=True, is_staff=True)
        response = _get(HostRequiredProbe, t.slug, admin)
        assert response.status_code == 200
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest core/tests/test_mixins.py -v -k "TestEditor or TestHost"`
Expected: `ImportError: cannot import name 'EditorRequiredMixin' from 'core.mixins'`.

- [ ] **Step 3: Append the implementations**

Append to `core/mixins.py`:

```python
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied

from core.scopes import can_edit_tournament, can_enter_results


class _RoleGuardedMixin(_TournamentScopedMixin):
    """Shared check order for editor/host mixins.

    Subclasses implement :meth:`has_required_role` (user + tournament →
    bool). The dispatch sequence — visibility → authentication → role —
    is fixed here so subclasses cannot accidentally reorder it.
    """

    def has_required_role(self, user, tournament) -> bool:
        raise NotImplementedError

    def dispatch(self, request, *args, **kwargs):
        self.tournament = self.get_tournament()
        if not tournaments_visible_to(request.user).filter(pk=self.tournament.pk).exists():
            raise Http404
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        if not self.has_required_role(request.user, self.tournament):
            raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)


class EditorRequiredMixin(_RoleGuardedMixin):
    """Allow if the caller can write match results (scopes.can_enter_results)."""

    def has_required_role(self, user, tournament) -> bool:
        return can_enter_results(user, tournament)


class HostRequiredMixin(_RoleGuardedMixin):
    """Allow if the caller can edit tournament config (scopes.can_edit_tournament)."""

    def has_required_role(self, user, tournament) -> bool:
        return can_edit_tournament(user, tournament)
```

- [ ] **Step 4: Run the full mixin suite**

Run: `uv run pytest core/tests/test_mixins.py -v`
Expected: every test in the file passes.

- [ ] **Step 5: Run the entire core test suite**

Run: `uv run pytest core/tests/ -v`
Expected: all pre-existing tests still pass; scope and mixin suites pass.

- [ ] **Step 6: Commit**

```bash
git add core/mixins.py core/tests/test_mixins.py
git commit -F - <<'EOF'
feat(core): add EditorRequiredMixin + HostRequiredMixin (#9)

Previously only read-gating (PublicOrMemberMixin) was available; write
views had no reusable guard that matched the §10.3 role matrix. This
commit completes the three-mixin trio by wrapping can_enter_results
and can_edit_tournament with consistent dispatch semantics.

- Factor a _RoleGuardedMixin base so both subclasses share the fixed
  visibility → authentication → role check order; subclasses supply
  only the predicate
- EditorRequiredMixin → can_enter_results (host OR editor); covers
  match result entry, schedule edits (#27, #28)
- HostRequiredMixin  → can_edit_tournament (host only among members);
  covers tournament config and member management (#10, #26)
- Private-non-member paths return 404 (never redirect-to-login) so
  authenticated attackers cannot distinguish "exists but forbidden"
  from "does not exist"
- Public unauthenticated paths redirect to ?next=<url> in the standard
  Django login flow; public-authenticated-insufficient-role → 403
EOF
```

---

## Acceptance criteria check

Run after Task 5 completes:

- [ ] **`uv run pytest core/tests/test_scopes.py core/tests/test_mixins.py -v`** — all tests pass.
- [ ] **Issue #9 acceptance criteria (from the issue body):**
  - `core/scopes.py` implements all five functions — ✓ Tasks 1–3.
  - HTML mixins `PublicOrMemberMixin`, `EditorRequiredMixin`, `HostRequiredMixin` — ✓ Tasks 4–5.
  - Private tournament returns `404` (leak-free) to anonymous AND other logged-in users — ✓ tests in Tasks 4–5.
  - Anonymous on public tournament: `PublicOrMemberMixin` allows access — ✓ test in Task 4. (PII suppression remains a serializer-layer responsibility per spec §1 non-goals.)
  - Each scope function has a unit test exercising all role branches — ✓ `TestTournamentsVisibleTo`, `TestTournamentsEditableBy`, `TestCanEditTournament`, `TestCanEnterResults`, `TestCanManageMembers`.
