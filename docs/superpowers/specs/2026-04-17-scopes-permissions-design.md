# Scope Functions + Permission Mixins — Design Spec

**Issue:** [#9 — Scope functions + permission mixins/decorators](https://github.com/robocup-junior/rcj-scoreboard/issues/9)
**Parent spec:** [`2026-04-15-rcj-scoreboard-design.md`](2026-04-15-rcj-scoreboard-design.md) §10.3, §10.4, §11
**Status:** approved, ready to plan

---

## 1. Scope

Add a single source of truth for tournament-scoped permissions:

- `core/scopes.py` — five pure functions used by every downstream view and
  viewset to decide "who can do what".
- `core/mixins.py` — three Django class-based-view mixins that consume those
  scope functions (`PublicOrMemberMixin`, `EditorRequiredMixin`,
  `HostRequiredMixin`).
- Tests covering each scope function against every role branch and each
  mixin against the private/public × member/non-member matrix.

Nothing else ships in this issue. No view changes downstream consume the
mixins yet; that lands in #10/#27/#28/#30.

**In scope**

- `core/scopes.py` module with the five functions listed in §10.4.
- `core/mixins.py` module with the three HTML view mixins.
- Unit tests for `core/scopes.py` (`core/tests/test_scopes.py`).
- Integration tests for `core/mixins.py` (`core/tests/test_mixins.py`) using
  throwaway `django.views.generic.View` subclasses.

**Out of scope (explicit non-goals)**

- DRF permission classes (`TournamentMemberOrPublic`, `TournamentEditor`,
  `TournamentHost`). Per the parent spec, DRF plumbing belongs in #31 to
  keep `core/` DRF-free.
- `ApiToken` model and token-aware branches of the scope functions. The
  signature accepts `user_or_token`; the token path is stubbed with
  `NotImplementedError("ApiToken support lands in #32")`.
- `423 Locked` archive enforcement (§15.4). `is_archived` is a read-only
  marker at the action layer, not a visibility filter, so scopes ignore it.
- Session-invalidation UX on membership revoke. §10.4 defines the policy
  as "scope checks re-run per request"; no explicit session kill is
  required in this issue.
- Serializer-level PII suppression for anonymous viewers (mentor email,
  referee availability). That lives with each serializer (#12/#13/#14).
  Mixins here gate **access** to views; PII masking is a separate layer.

---

## 2. `core/scopes.py`

### 2.1 Signatures

```python
from django.db.models import QuerySet
from core.models import Tournament


def tournaments_visible_to(user_or_token) -> QuerySet[Tournament]: ...
def tournaments_editable_by(user_or_token) -> QuerySet[Tournament]: ...
def can_edit_tournament(user_or_token, tournament: Tournament) -> bool: ...
def can_enter_results(user_or_token, tournament: Tournament) -> bool: ...
def can_manage_members(user_or_token, tournament: Tournament) -> bool: ...
```

### 2.2 Semantics (from §10.3 role matrix)

| Function | Site admin | Region admin (own region) | Host | Editor | Anon, public | Anon, private |
|---|:-:|:-:|:-:|:-:|:-:|:-:|
| `tournaments_visible_to` | all | all in region ∪ public | memberships ∪ public | memberships ∪ public | `is_public=True` | — |
| `tournaments_editable_by` | all | all in region | memberships | memberships | — | — |
| `can_edit_tournament` | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |
| `can_enter_results` | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ |
| `can_manage_members` | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ |

Where:

- **Site admin** = `user.is_superuser is True`.
- **Region admin** = `RegionAdmin.objects.filter(user=user, region=tournament.region).exists()`.
- **Host / Editor** = `TournamentMembership` row with `role="host"` / `role="editor"`.

The two queryset functions filter on a single `Tournament` queryset and
return the union of eligible tournaments for the caller. Both return
`Tournament.objects.none()` for inactive / unauthenticated / token callers
where appropriate (see §2.3).

### 2.3 Dispatch on caller type

Exactly one of three branches handles every call:

```python
if isinstance(user_or_token, AnonymousUser) or user_or_token is None:
    # anon path
elif isinstance(user_or_token, User):
    # authenticated-user path
else:
    # ApiToken (not yet implemented)
    raise NotImplementedError("ApiToken support lands in #32")
```

- `AnonymousUser` is what Django attaches to unauthenticated requests, so
  `request.user` always resolves to one of the two known branches in v1.
- `None` is normalised to the anonymous branch so test/service callers
  don't have to instantiate an `AnonymousUser`.
- Any other type → `NotImplementedError`. Making the stub loud is
  intentional: a token slipping in before #32 is wired up must fail, not
  silently return "no permission".

Inactive users (`is_active=False`) are treated as anonymous: they lose
visibility of private tournaments immediately on deactivation, matching
the "scope checks re-run per request" policy.

### 2.4 Queryset shape

The two QuerySet-returning functions stay queryset-composable (i.e. they
support further `.filter(...)` / `.values_list(...)` downstream). They do
not slice, order, or `.distinct()` unnecessarily; callers order and
paginate as needed.

`tournaments_visible_to(anon)` returns `Tournament.objects.filter(is_public=True)`.

`tournaments_visible_to(user)` (authenticated, non-superuser):

```
is_public=True
  ∪ memberships.filter(user=user).values("tournament")
  ∪ region__in=regions-where-user-is-admin
```

`tournaments_visible_to(superuser)` returns `Tournament.objects.all()`.

`tournaments_editable_by` is the same shape **minus** the `is_public`
branch (public visibility never grants edit).

### 2.5 Site-admin shortcut

Every function short-circuits on `is_superuser` before consulting memberships
or region admin rows. This keeps the site-admin path O(1) and avoids
touching `TournamentMembership` for the one caller who never needs it.

---

## 3. `core/mixins.py`

### 3.1 `PublicOrMemberMixin`

Guards tournament-scoped read views.

- Resolves `self.tournament` via `get_tournament()` (default:
  `get_object_or_404(Tournament, slug=self.kwargs["slug"])`). Missing slug →
  `Http404`.
- If `self.tournament in tournaments_visible_to(request.user)` → allow.
- Else → `Http404`. Never returns 403 on this mixin — a 403 would leak the
  existence of a private slug.
- `self.tournament` is cached on the view instance so `get_context_data` /
  view logic can reuse it without a second query.

### 3.2 `EditorRequiredMixin`

Guards write views that editors are permitted to hit (match result entry,
schedule edits).

- Resolves `self.tournament` same as above.
- If private AND caller is not visible → `Http404` (leak-free, same as
  `PublicOrMemberMixin`).
- Else if `request.user.is_authenticated is False` → redirect to login
  with `?next=<current>`. (Standard Django `LoginRequiredMixin` semantics.)
- Else if `can_enter_results(user, tournament)` is False → `PermissionDenied`
  (`403`).
- Else → allow.

### 3.3 `HostRequiredMixin`

Guards tournament-config / membership-management views. Same policy as
`EditorRequiredMixin` but calls `can_edit_tournament` (not
`can_enter_results`).

Note: `can_edit_tournament` and `can_manage_members` return the same set
in v1 (site / region / host). We still expose them as separate functions
because spec §10.3 lists them as separate rows — the matrix may diverge
later (e.g., adding a "billing admin" role could edit config but not
invite members). Giving each row its own function today means the
divergence is a one-line change tomorrow.

### 3.4 Order of checks

For private tournaments the order matters: **visibility check first**, then
authentication, then authorisation. Otherwise the login redirect would
leak slug existence to an unauthenticated attacker who could otherwise
get a 404.

---

## 4. Tests

### 4.1 `core/tests/test_scopes.py`

For each of the five functions, a parametrised pytest (or factory-produced
fixture set) exercises all role branches from §10.3:

1. `site_admin` — `User(is_superuser=True)`.
2. `region_admin` — `User` + `RegionAdmin` row for the tournament's region.
3. `region_admin_other_region` — same user, different tournament's region
   (to verify region scoping).
4. `host` — `TournamentMembership(role="host")`.
5. `editor` — `TournamentMembership(role="editor")`.
6. `anon_public` — `AnonymousUser` on a `is_public=True` tournament.
7. `anon_private` — `AnonymousUser` on a `is_public=False` tournament.
8. `inactive_user` — `User(is_active=False)` with membership (should be
   treated as anonymous).
9. `token_stub` — any non-User, non-Anon argument raises
   `NotImplementedError`.

Queryset functions assert on `set(ids)` (not raw querysets) so
ordering-independence is explicit. `bool`-returning functions assert
`True` / `False` directly.

### 4.2 `core/tests/test_mixins.py`

Uses throwaway `View` subclasses applying each mixin, wired through a
test-only URLconf (or `RequestFactory` + direct `.as_view()` dispatch,
whichever is cleaner given how `core.tests` already tests views).

Scenarios per mixin:

- Private tournament, anonymous → 404.
- Private tournament, authenticated non-member → 404.
- Private tournament, member with correct role → 200.
- Public tournament, anonymous → 200 (PublicOrMemberMixin) OR login-redirect (Editor/Host mixins).
- Public tournament, authenticated insufficient role → 200 (PublicOrMember) OR 403 (Editor/Host).
- Public tournament, authenticated sufficient role → 200.
- Nonexistent slug → 404 for all three mixins.

---

## 5. Files touched

New:

- `core/scopes.py`
- `core/mixins.py`
- `core/tests/test_scopes.py`
- `core/tests/test_mixins.py`

No migrations, no settings changes, no template changes. `core/models.py`
is untouched — scopes consume existing `User`, `RegionAdmin`,
`TournamentMembership`, `Tournament` models.

---

## 6. Open questions

None. All five functions, all three mixins, and the 404/login/403 policy
match the parent spec §10.3–§11 verbatim; the token stub policy is the
only discretionary decision, and it errs on the side of loud failure.
