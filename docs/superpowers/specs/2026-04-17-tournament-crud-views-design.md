# Tournament CRUD Views — Design Spec

**Issue:** [#10 — Tournament CRUD views (create/edit/delete/dashboard)](https://github.com/robocup-junior/rcj-scoreboard/issues/10)
**Parent spec:** [`2026-04-15-rcj-scoreboard-design.md`](2026-04-15-rcj-scoreboard-design.md) §6, §13
**Prior spec (permission layer):** [`2026-04-17-scopes-permissions-design.md`](2026-04-17-scopes-permissions-design.md)
**Status:** approved, ready to plan

---

## 1. Scope

Ship the four HTML views that make a tournament a usable entity end-to-end
for a logged-in host, plus the minimum frontend scaffolding downstream
views (`/t/<slug>/` sub-pages) will inherit.

- Create (`/tournaments/new/`) — region admin creates a tournament in their region.
- Dashboard (`/t/<slug>/`) — shared landing page; public-or-member gate.
- Edit (`/t/<slug>/edit/`) — host-only form for tournament config.
- Delete (`/t/<slug>/delete/`) — host-only POST-only confirmation.
- `django-auditlog` wired for `Tournament` so the delete/edit actions
  produce a real audit trail the §15.2 spec requires.
- Bootstrap 5 + minimal base template, introduced here because this is
  the first HTML surface beyond `/accounts/`. Future views inherit the
  `base.html` / `base_tournament.html` pair added here.

**In scope**

- `core/tournament_views.py` — four CBVs, all using the permission
  mixins from [#9](../../issues/9).
- `core/tournament_urls.py` — mounted at `/t/<slug>/`, owns dashboard /
  edit / delete routes.
- `core/urls.py` — gains the create route at `/tournaments/new/`.
- `core/forms.py` — two ModelForms (create, edit). Region picker in the
  create form is scoped to the caller's admin regions.
- `core/scopes.py` — one new function, `can_create_tournament_in_region`.
- `templates/base.html` — minimal Bootstrap 5 base (CDN; no node build).
- `templates/tournament/{dashboard,edit,create,delete}.html` — four page
  templates + a shared `templates/tournament/_base_tournament.html`
  partial containing the left-nav skeleton from §6.
- `rcj_scoreboard/settings.py` — adds `auditlog` to `INSTALLED_APPS` and
  `AuditlogMiddleware` to `MIDDLEWARE`.
- `rcj_scoreboard/urls.py` — swaps `public.urls` for `core.tournament_urls`
  at `/t/<slug>/`. `public.urls` is re-introduced by [#30](../../issues/30)
  under a revised mounting strategy.
- `core/models.py` — `auditlog.register(Tournament)` call.
- One migration from `django-auditlog`'s own migrations (automatic).
- `pyproject.toml` — adds `django-auditlog` to dependencies.

**Out of scope (explicit non-goals)**

- League / Stage / Team / Venue / Referee CRUD — [#11–#14](../../issues/11).
- Public standings / schedule / matches pages — [#30](../../issues/30).
- Tournament list view ("my tournaments"). The issue does not require one
  and the dashboard is the entry point after create; a list is added when
  there is an explicit issue for it.
- Registering any model other than `Tournament` with `django-auditlog`.
  [#38](../../issues/38) covers Match / Stage / StageEntry / Team /
  Referee / ApiToken.
- Host-visible audit-log UI at `/t/<slug>/audit/` — [#40](../../issues/40).
- `is_archived` enforcement (423 Locked) on edit / delete — spec §15.4;
  [#45](../../issues/45) owns that.
- HTMX polling, print CSS, mobile-first design polish — [#30](../../issues/30)
  and later refinement passes.
- Any i18n plumbing — parent spec §13 defers.

---

## 2. URL layout

### 2.1 Root changes

`rcj_scoreboard/urls.py` currently mounts:

```python
path("t/<slug:slug>/", include("public.urls")),  # empty module today
path("", include("core.urls")),
```

Replace the first line with:

```python
path("t/<slug:slug>/", include("core.tournament_urls")),
```

`public.urls` is vestigial today (the module is an empty stub with
`urlpatterns: list = []`). [#30](../../issues/30) will re-introduce the
public read pages; its design will decide whether to merge into
`core.tournament_urls`, to re-mount `public.urls` at a non-conflicting
sub-path, or to rename the app entirely. Deferring the choice to the
issue that actually ships public pages is the honest move.

### 2.2 `core/urls.py` additions

Add a single route:

```python
path("tournaments/new/", TournamentCreateView.as_view(), name="tournament_create"),
```

The existing `core.urls.app_name = "core"` stays; the view is reached as
`{% url "core:tournament_create" %}`.

### 2.3 `core/tournament_urls.py` (new)

```python
app_name = "tournament"

urlpatterns = [
    path("",        TournamentDashboardView.as_view(), name="dashboard"),
    path("edit/",   TournamentUpdateView.as_view(),    name="edit"),
    path("delete/", TournamentDeleteView.as_view(),    name="delete"),
]
```

Reverse URLs read as `{% url "tournament:dashboard" slug=t.slug %}`, etc.
The `slug` kwarg is captured by the parent `include()` in
`rcj_scoreboard/urls.py`, so none of these `path()` entries repeat it.

---

## 3. Views

### 3.1 `TournamentCreateView(LoginRequiredMixin, FormView)`

- `form_class = TournamentCreateForm` (§4.1).
- `template_name = "tournament/create.html"`.
- Authorization: `dispatch()` rejects with `PermissionDenied` if the
  caller is not a region admin of any region (site admins always pass).
  The form's region picker enforces per-region scope on submit.
- On `form_valid(form)`: inside a single transaction, create the
  `Tournament`, then create a `TournamentMembership(user=request.user,
  tournament=tournament, role=TournamentMembership.Role.HOST)`. Redirect
  to `{% url "tournament:dashboard" slug=tournament.slug %}`. Site
  admins do NOT auto-get a host membership on creation — they already
  have `can_edit_tournament` via `is_superuser`, so doubling that with
  a membership row would be noise in the audit trail.
- Form errors render the same template with the form's errors surfaced
  in Bootstrap 5 validation classes.

### 3.2 `TournamentDashboardView(PublicOrMemberMixin, TemplateView)`

- `template_name = "tournament/dashboard.html"`.
- `PublicOrMemberMixin` handles the 404-or-render decision (§3.1 of the
  prior spec): anonymous on private → 404; authenticated non-member on
  private → 404; anonymous on public → renders with public-only nav.
- Context:
  - `tournament` — resolved by the mixin.
  - `leagues` — `tournament.leagues.all()` ordered by `order, name`.
  - `can_edit` — `core.scopes.can_edit_tournament(request.user, tournament)`,
    used in the template to show / hide Edit and Delete buttons.
  - `nav_items` — a list of `(label, url_name or None, enabled: bool)`
    tuples for the left nav. Items whose downstream views do not yet
    exist render as disabled links with `aria-disabled="true"`. See
    §5.3 for the authoritative nav list.

### 3.3 `TournamentUpdateView(HostRequiredMixin, UpdateView)`

- `model = Tournament`, `form_class = TournamentUpdateForm`,
  `template_name = "tournament/edit.html"`.
- Editable fields: `name`, `slug`, `start_date`, `end_date`, `timezone`,
  `points_win`, `points_draw`, `points_loss`, `has_third_place_match`,
  `is_public`, `description`. `region` is NOT editable here; reassigning
  a tournament to a different region is a site-admin operation via
  Django admin (acceptable scope reduction for v1).
- On success: redirect to dashboard. Django-auditlog captures the diff.
- `slug` validation: Django's `SlugField` handles format; the model's
  existing `unique=True` enforces uniqueness at the DB. `UpdateView`
  surfaces the `IntegrityError` as a form error via `unique` constraint
  already surfaced in the ModelForm.

### 3.4 `TournamentDeleteView(HostRequiredMixin, DeleteView)`

- `model = Tournament`, `template_name = "tournament/delete.html"`.
- GET renders a confirmation page; POST performs the delete and
  redirects to `/` (landing page — which is currently the empty
  `core.urls` root; fine, users know they'll configure a home view
  later).
- `django-auditlog`'s `DELETE` entry is produced automatically by the
  signal handlers the package installs.

### 3.5 Authorization summary

| View | Mixin / check | Denial for anon (public tournament) | Denial for authenticated non-host |
|---|---|---|---|
| Dashboard | `PublicOrMemberMixin` | 200 on public, 404 on private | 404 on private |
| Create | `LoginRequiredMixin` + inline check | 302 → login | 403 if not a region admin of any region |
| Edit | `HostRequiredMixin` | 302 → login (public) / 404 (private) | 404 (private) or 403 (public non-host) |
| Delete | `HostRequiredMixin` | 302 → login (public) / 404 (private) | 404 (private) or 403 (public non-host) |

---

## 4. Forms

### 4.1 `TournamentCreateForm` (ModelForm)

- `Meta.model = Tournament`.
- `Meta.fields = ["name", "slug", "region", "start_date", "end_date",
  "timezone", "description"]`.
- `is_public`, `points_*`, `has_third_place_match` default at the model
  layer and are not exposed at creation — v1 workflow is "create first,
  configure second."
- `__init__(self, user, *args, **kwargs)`: the view passes `user=request.user`
  so the `region` queryset can be narrowed. Site admins see all
  regions; region admins see only regions in `Region.objects.filter(
  admins__user=user).distinct()`. On submit, `clean_region` re-verifies
  against the scope helper (§5) — so a tampered form field cannot
  create a tournament in an unauthorised region.
- `timezone` widget: a `ChoiceField` whose choices are built once at
  import time from `zoneinfo.available_timezones()` (sorted
  alphabetically, ~600 entries). No Alpine/HTMX dropdown search in v1.

### 4.2 `TournamentUpdateForm` (ModelForm)

- `Meta.model = Tournament`.
- `Meta.fields = ["name", "slug", "start_date", "end_date", "timezone",
  "points_win", "points_draw", "points_loss", "has_third_place_match",
  "is_public", "description"]`. Note: `region` is intentionally absent.
- Same `timezone` choices as the create form (module-level constant).

---

## 5. Scope helper addition

### 5.1 `can_create_tournament_in_region(user_or_token, region) -> bool`

Added to `core/scopes.py`. Returns True if:

- `_resolve_principal(user_or_token)` is an active `User` AND
- `user.is_superuser` OR
  `RegionAdmin.objects.filter(user=user, region=region).exists()`.

Returns False otherwise. Raises `NotImplementedError` for unknown
principal types, same as the existing helpers.

Adds four tests in `core/tests/test_scopes.py` under a new
`TestCanCreateTournamentInRegion` class: `test_site_admin_yes`,
`test_region_admin_of_that_region_yes`,
`test_region_admin_of_other_region_no`, `test_anon_no`.

### 5.2 Per-region "any region I admin" helper (inline)

The create-view dispatch and the form's region queryset both need
"regions where this user can create a tournament". This is a one-line
ORM query (`Region.objects.filter(admins__user=user).distinct()` for
region admins, `Region.objects.all()` for site admins) — inlined into
both places rather than adding a second scope function that wraps a
single query. The predicate (`can_create_tournament_in_region`) is the
canonical policy; the queryset is a local helper.

---

## 6. Templates

### 6.1 `templates/base.html`

Minimal Bootstrap 5 scaffolding:

Shape (excerpt):

```html
{% load static %}
<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>{% block title %}RCJ Scoreboard{% endblock %}</title>
    <link rel="stylesheet"
          href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/css/bootstrap.min.css"
          integrity="{CSS_SRI}" crossorigin="anonymous">
  </head>
  <body>
    <nav class="navbar navbar-dark bg-dark">…</nav>
    <main class="container-fluid py-3">
      {% block content %}{% endblock %}
    </main>
    <script src="https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/js/bootstrap.bundle.min.js"
            integrity="{JS_SRI}" crossorigin="anonymous"></script>
  </body>
</html>
```

The `{CSS_SRI}` / `{JS_SRI}` placeholders are filled during
implementation from the [official Bootstrap 5.3 release
notes](https://github.com/twbs/bootstrap/releases) (which publish
`sha384` hashes per file). A short in-file comment directs future
bumpers to the same source. No `django-htmx` / Alpine.js are wired in
this issue — they come when a view actually needs them (first consumer
is likely [#27](../../issues/27) match-result entry).

### 6.2 `templates/tournament/_base_tournament.html`

Extends `base.html`, adds the left-nav skeleton per §6 of the parent
spec (Config · Venues · Leagues · Stages · Teams · Referees · Schedule
· Matches · Standings · Publish). Nav items whose views don't exist yet
render as disabled links; the dashboard view passes the `nav_items`
context variable (§3.2) that the template iterates.

Defines two blocks: `{% block tournament_content %}` (page body) and
`{% block tournament_actions %}` (top-right action buttons like "Edit"
and "Delete" on the dashboard).

### 6.3 `tournament/dashboard.html`

Extends `_base_tournament.html`. Shows:

- Tournament name, date range, region, `is_public` badge.
- Short description (if present).
- "Edit" and "Delete" buttons in `tournament_actions` block — wrapped in
  `{% if can_edit %}` so public visitors don't see them.
- Leagues list — a simple `<ul>` with each league's name and abbrev;
  links are disabled placeholders until #11 lands.

### 6.4 `tournament/create.html`

Extends `base.html` (not `_base_tournament.html` — no tournament exists
yet). Shows the create form with Bootstrap validation classes and a
submit button labelled "Create tournament".

### 6.5 `tournament/edit.html`

Extends `_base_tournament.html`. Shows the update form, a "Save
changes" submit, and a "Cancel" link back to the dashboard. Form errors
render inline per field.

### 6.6 `tournament/delete.html`

Extends `_base_tournament.html`. A single warning block with the
tournament name, a paragraph explaining the consequences ("This will
also delete all leagues, stages, teams, and matches attached to this
tournament."), a POST-only form with a "Confirm delete" submit and a
"Cancel" link back to the dashboard. CSRF token included.

---

## 7. `django-auditlog` integration

### 7.1 Dependency

Add to `pyproject.toml` in `[project].dependencies`:

```toml
"django-auditlog~=3.0",
```

`~=3.0` pins the minor version while letting bug fixes flow.

### 7.2 Settings

In `rcj_scoreboard/settings.py`:

- Append `"auditlog"` to `INSTALLED_APPS`.
- Append `"auditlog.middleware.AuditlogMiddleware"` to `MIDDLEWARE`
  (must be AFTER `AuthenticationMiddleware` so `request.user` is
  populated).

### 7.3 Registration

In `core/models.py`, at the bottom of the module:

```python
from auditlog.registry import auditlog  # noqa: E402

auditlog.register(Tournament)
```

The `# noqa: E402` is needed because the import is after model classes
are defined; `auditlog.register()` must be called with the concrete
model class. This is the idiomatic pattern from the package's own docs.

No fields are excluded from the audit trail; `updated_at` will produce
a tiny amount of noise on every save but that's preferable to a
hand-maintained exclude list.

### 7.4 Migrations

Running `manage.py migrate` applies `auditlog`'s own migrations (which
ship with the package). No tournament-side migration is needed.

---

## 8. Tests

### 8.1 `core/tests/test_tournament_views.py` (new)

One `TestClass` per view, each with a minimal matrix:

- **TestTournamentCreateView** — site admin creates (happy path);
  region admin creates in their region (happy path, asserts host
  membership auto-created); region admin tries to create in a foreign
  region (403 / form error); non-region-admin user (403); anonymous
  (302 → login); invalid slug (form error, no row created); duplicate
  slug (form error).
- **TestTournamentDashboardView** — public anon sees standings-free
  dashboard; private anon gets 404; private non-member gets 404;
  private host sees admin action buttons in rendered HTML; public
  authenticated non-member sees dashboard *without* Edit / Delete
  buttons.
- **TestTournamentUpdateView** — host can rename; editor gets 403;
  region admin of foreign region gets 404 (private); form-validation
  errors (e.g., `end_date < start_date` via the model's existing
  `clean()`) render the form again.
- **TestTournamentDeleteView** — host can delete; non-host cannot;
  GET renders confirmation page; POST deletes and redirects; after
  delete, the tournament slug 404s on dashboard; audit log has one
  `DELETE` entry with the acting user.

Tests drive the client with `django.test.Client` + `client.force_login`
so the full middleware stack (including `AuditlogMiddleware`) runs.
This is the same pattern introduced in [#9](../../issues/9)'s final
hardening commit.

### 8.2 `core/tests/test_scopes.py` additions

`TestCanCreateTournamentInRegion` class with four tests as specified
in §5.1.

### 8.3 Template-rendering sanity

Covered implicitly by the view tests above. Per parent spec §14, we
don't do HTML snapshot tests.

### 8.4 Query counts

Dashboard view should emit ≤ 3 queries (tournament lookup, visibility
`.exists()`, leagues fetch). Pinned with `django_assert_num_queries`,
matching the pattern established in [#9](../../issues/9).

---

## 9. Migration notes

- One `django-auditlog` migration (from the package itself) is applied
  on first `manage.py migrate` after the dependency lands. No
  project-owned migration files are added.
- No model-field changes in `core.models`.

---

## 10. Non-obvious decisions

- **`public.urls` stays empty during #10.** The cleanest move would be
  to delete the `public/` app now, but the app has a migration chain of
  its own (currently empty) and wider housekeeping belongs to #30. The
  one-line comment in `public/urls.py` is updated to point at the new
  reality: "vacated by #10; #30 re-introduces public views."
- **Site admins do NOT get an auto-membership on create.** Superusers
  already have `can_edit_tournament(site_admin, t) == True` via the
  `is_superuser` short-circuit; adding a membership row for them adds
  only noise to the audit trail (which they then can't delete).
- **Region FK is not editable in the update form.** Moving a tournament
  between regions is a site-admin operation via Django admin. This is
  a deliberate v1 scope cut — the role matrix doesn't describe an
  inter-region transfer workflow.
- **Timezone choices are static at module load.** Building them lazily
  per request would waste work; `zoneinfo.available_timezones()`
  returns the same set for the process's lifetime.
- **Audit-log middleware ordering matters.** `AuditlogMiddleware` must
  come after `AuthenticationMiddleware` so `request.user` is populated
  when the signal fires. The settings file gets a comment next to
  the insertion point explaining this.
- **No "My tournaments" landing view.** After create, the user lands
  on `/t/<slug>/`. On next login they're sent to `LOGIN_REDIRECT_URL`
  (default `/`), which is still the empty root. A follow-up issue will
  add a proper home view once there are more user-facing surfaces; it
  is explicitly out of scope here.
- **Delete does NOT soft-delete.** The data model has no `deleted_at`
  field; cascade deletes are permitted by the existing FKs
  (`CASCADE` on `TournamentMembership.tournament`, `League.tournament`,
  etc.). Hosts requesting undelete are a runbook matter (restore from
  backup per §15.1), not a product feature for v1.
