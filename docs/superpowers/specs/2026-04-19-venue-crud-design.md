# Venue + VenueAvailability CRUD — Design Spec

**Issue:** [#13 — Venue + VenueAvailability CRUD views](https://github.com/robocup-junior/rcj-scoreboard/issues/13)
**Parent spec:** [`2026-04-15-rcj-scoreboard-design.md`](2026-04-15-rcj-scoreboard-design.md) §5.1, §9, §16
**Depends on:** #7 (`core.Venue` already exists), #10 (tournament + league CRUD)
**Blocks:** #26 (auto-placement algorithm)
**Status:** ready for user review

---

## 1. Scope

Per-league CRUD for Venues and per-venue availability windows, gated by
`HostRequiredMixin` (editors cannot manage venues). Mirrors the existing
Team CRUD pattern (`/t/<slug>/leagues/<abbrev>/teams/`).

**In scope**
- `soccer.VenueAvailability` model + migration
  `soccer/migrations/0004_venueavailability.py`
- Per-league venue CRUD under `/t/<slug>/leagues/<abbrev>/venues/`:
  list / create / detail / edit / delete
- Per-venue availability CRUD (sub-resource of venue): create / edit /
  delete one window at a time
- `VenueForm` hides the `leagues` M2M and pins
  `venue.leagues = [url_league]` on create
- `VenueAvailabilityForm` validates `ends_at > starts_at`; emits a
  non-blocking warning when `date` falls outside
  `tournament.start_date..end_date`
- Host-only mutations (`HostRequiredMixin`); reads follow Team's
  `PublicOrMemberMixin` pattern
- Remove tournament-level "Venues" nav entry; surface venues from
  League detail page (mirrors Teams)
- Tests: VenueAvailability model, forms, views (CRUD + permission +
  scope + warnings), admin smoke

**Out of scope (explicit non-goals)**
- Auto-placement algorithm — #26
- Drag-drop window editing or bulk-paste UX — v1.5
- CSV import for venues or availability — not in issue AC
- "Universal" venues (empty `leagues` M2M) and multi-league venues —
  admin-only escape hatch (§6 Decisions)
- Overlap detection between windows on the same `(venue, date)` — the
  scheduler treats availability as a union, overlap is harmless
- Cross-midnight windows — rejected by `ends_at > starts_at`; a
  cross-midnight case splits into two date rows
- `Match.venue` wiring / scheduler integration — #16 / #26
- Rate-limiting or per-tournament quota on window counts

---

## 2. `VenueAvailability` model

Lives in `soccer/models.py`.

```python
class VenueAvailability(models.Model):
    """One availability window for a venue on a specific date.

    Multiple windows per (venue, date) are allowed (e.g. a
    morning/afternoon split around a lunch break). Start/end are
    naive times; they are interpreted in ``venue.tournament.timezone``
    on the associated ``date`` (parent spec §11).
    """

    venue = models.ForeignKey(
        "core.Venue",
        on_delete=models.CASCADE,
        related_name="availability",
    )
    date = models.DateField()
    starts_at = models.TimeField()
    ends_at = models.TimeField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["venue", "date", "starts_at", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(ends_at__gt=models.F("starts_at")),
                name="soccer_venueavailability_ends_after_start",
            ),
        ]
        indexes = [
            models.Index(
                fields=["venue", "date"],
                name="soccer_venueavail_venue_date_idx",
            ),
        ]

    def __str__(self):
        return f"{self.venue} {self.date} {self.starts_at}-{self.ends_at}"
```

### Decisions

- **Lives in `soccer/`, not `core/`.** Each league app will own its
  own physical venues in practice (leagues do not share fields), so
  availability windows are an app-owned concern. Matches the prior
  #7 spec's deferral note ("`VenueAvailability` lives in `soccer/`").
  The cross-app FK to `core.Venue` is resolved via the string form
  `"core.Venue"`.
- **`on_delete=CASCADE` to Venue.** Availability rows are meaningless
  without the venue; deleting a venue sweeps them.
- **`ends_at > starts_at` CheckConstraint.** Cheap DB guardrail that
  catches bulk `.update()` / shell callers bypassing form validation.
  Form also enforces it with a friendlier message (§4).
- **No unique constraint on `(venue, date, starts_at, ends_at)`.**
  Parent spec permits multiple windows per day; exact duplicates are
  user error but not corrupting. Not worth the constraint noise.
- **No midnight-crossing support.** The `starts_at < ends_at` rule
  rejects it; any real cross-midnight window splits into two rows on
  adjacent dates, which is how schedulers reason about days anyway.
- **Index `(venue, date)`.** Auto-placement's hot access pattern per
  parent spec §9 ("fits inside a VenueAvailability window for that
  `(venue, date)`"). Matches the spec literally.
- **No `updated_at`.** Symmetric with Venue / Team / Stage.
- **Date-inside-tournament check is form-level only, not a DB
  constraint.** AC says "warning" — a DB constraint would hard-block,
  but a prep-day window the day before the official `start_date` is a
  legitimate use case.

---

## 3. URL routing

Extends `core/tournament_urls.py` under `/t/<slug>/leagues/<abbrev>/`:

```python
# Venues (per-league)
path("leagues/<str:abbrev>/venues/",
     venue_views.VenueListView.as_view(), name="venue_list"),
path("leagues/<str:abbrev>/venues/new/",
     venue_views.VenueCreateView.as_view(), name="venue_create"),
path("leagues/<str:abbrev>/venues/<int:pk>/",
     venue_views.VenueDetailView.as_view(), name="venue_detail"),
path("leagues/<str:abbrev>/venues/<int:pk>/edit/",
     venue_views.VenueUpdateView.as_view(), name="venue_edit"),
path("leagues/<str:abbrev>/venues/<int:pk>/delete/",
     venue_views.VenueDeleteView.as_view(), name="venue_delete"),

# Availability (per-venue sub-resource)
path("leagues/<str:abbrev>/venues/<int:pk>/availability/new/",
     venue_views.AvailabilityCreateView.as_view(),
     name="availability_create"),
path("leagues/<str:abbrev>/venues/<int:pk>/availability/<int:aid>/edit/",
     venue_views.AvailabilityUpdateView.as_view(),
     name="availability_edit"),
path("leagues/<str:abbrev>/venues/<int:pk>/availability/<int:aid>/delete/",
     venue_views.AvailabilityDeleteView.as_view(),
     name="availability_delete"),
```

### Decisions

- **Views live in `core/venue_views.py`** (one module per resource, same
  pattern as `team_views.py` / `league_views.py`). Cross-app import of
  `VenueAvailability` from `soccer.models` is bounded to this module —
  same shape as `core/forms.py` importing soccer stage-type constants.
- **Availability has no list URL.** The venue detail page is the
  availability list.
- **Second URL kwarg is `aid`, not `pk`.** Django CBVs key off
  `pk_url_kwarg` for the edited object; keeping `pk` for the venue
  scoping mixin avoids a name collision.
- **Nav:** `NavItem("Venues", None, False, tracking_issue=13)` in
  `_BASE_NAV_ITEMS` is removed. Venues surface from League detail
  alongside Teams.

---

## 4. Forms

Two new classes in `core/forms.py`.

### `VenueForm`

```python
class VenueForm(forms.ModelForm):
    """Create or edit a venue.

    ``leagues`` M2M is pinned to the URL league by the view; the form
    does not expose it. ``tournament`` is set via ``league.tournament``
    at ``__init__`` so ``validate_unique`` runs with ``(tournament,
    name)`` in scope and collisions surface as field-level form errors
    instead of IntegrityError at save. Mirrors ``TeamForm``.
    """

    class Meta:
        model = Venue
        fields = ["name", "short_name"]

    def __init__(self, *args, league=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._league = league
        if league is not None:
            self.instance.tournament = league.tournament

    def validate_unique(self):
        exclude = self._get_validation_exclusions()
        exclude.discard("tournament")
        try:
            self.instance.validate_unique(exclude=exclude)
        except forms.ValidationError as e:
            self._update_errors(e)
```

### `VenueAvailabilityForm`

```python
class VenueAvailabilityForm(forms.ModelForm):
    """Create or edit one availability window.

    Emits a non-blocking warning (not ValidationError) when ``date``
    falls outside the tournament's ``start_date..end_date`` window.
    The view surfaces warnings via Django's messages framework; the
    save still succeeds.
    """

    class Meta:
        model = VenueAvailability
        fields = ["date", "starts_at", "ends_at"]
        widgets = {
            "date": forms.DateInput(attrs={"type": "date"}),
            "starts_at": forms.TimeInput(attrs={"type": "time"}),
            "ends_at": forms.TimeInput(attrs={"type": "time"}),
        }

    def __init__(self, *args, venue=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.warnings: list[str] = []
        if venue is not None:
            self.instance.venue = venue
            self._tournament = venue.tournament
        else:
            self._tournament = None

    def clean(self):
        cleaned = super().clean()
        starts_at = cleaned.get("starts_at")
        ends_at = cleaned.get("ends_at")
        if starts_at and ends_at and ends_at <= starts_at:
            raise forms.ValidationError(
                {"ends_at": "End time must be after start time."}
            )
        date = cleaned.get("date")
        if date and self._tournament is not None:
            t = self._tournament
            if date < t.start_date or date > t.end_date:
                self.warnings.append(
                    f"Date {date.isoformat()} is outside the tournament "
                    f"window ({t.start_date.isoformat()} – "
                    f"{t.end_date.isoformat()}). The window will still "
                    "be saved."
                )
        return cleaned
```

### Decisions

- **`VenueForm` surfaces only `name` + `short_name`.** `tournament` is
  view-pinned; `leagues` M2M is hidden and view-assigned on create.
- **`form.warnings` is a plain list, not a Django abstraction.** Django
  forms have no native warning concept (errors block, everything else
  passes). Storing warnings on the form and surfacing them via
  `messages.WARNING` on the view is the cheapest way to meet the AC
  without inventing framework machinery.
- **`ends_at <= starts_at` enforced in both form and DB.** Belt-and-
  braces identical to the existing `SoccerStageConfig` pattern.
- **Date widget `type="date"`, time widgets `type="time"`.** Consistent
  with `TournamentCreateForm`'s native HTML5 widget choice.

---

## 5. Views

Eight views in a new `core/venue_views.py`. Venue views shape-match
Team views; availability views scope one level deeper.

### Shared scoping mixin

```python
class _VenueScopedMixin(_LeagueScopedMixin):
    """Adds ``self.get_venue()`` resolving the venue from ``pk``.

    Scopes to ``self.get_league().venues`` (via the M2M reverse
    accessor ``League.venues``) so cross-league URL tampering 404s —
    a venue whose ``leagues`` M2M does not include the URL league is
    invisible to this tree. Universal (empty-M2M) venues are likewise
    not visible here; they live in admin.
    """
    venue_url_kwarg = "pk"

    def get_venue(self):
        if not hasattr(self, "_venue_cache"):
            self._venue_cache = get_object_or_404(
                self.get_league().venues,
                pk=self.kwargs[self.venue_url_kwarg],
            )
        return self._venue_cache
```

### Venue CRUD (5 views)

- **`VenueListView`** — `PublicOrMemberMixin + _LeagueScopedMixin +
  ListView`. Queryset:
  `self.get_league().venues.prefetch_related("availability")`. Host-
  only chrome gated on `can_edit`.
- **`VenueCreateView`** — `HostRequiredMixin + _LeagueScopedMixin +
  CreateView`. Passes `league=self.get_league()` to the form; inside
  `transaction.atomic()`: `form.save()` then `self.object.leagues
  .set([self.get_league()])`. Catches `IntegrityError` → field-level
  form error on `name` (`(tournament, name)` uniqueness race — same
  as Team / League create).
- **`VenueDetailView`** — `PublicOrMemberMixin + _VenueScopedMixin +
  TemplateView`. Context: venue metadata + `venue.availability
  .order_by("date", "starts_at")`. Host-only action buttons gated on
  `can_edit`.
- **`VenueUpdateView`** — `HostRequiredMixin + _VenueScopedMixin +
  UpdateView`. Does **not** re-assign `venue.leagues` — admin-created
  multi-league or universal venues survive edits from the per-league
  UI unchanged.
- **`VenueDeleteView`** — `HostRequiredMixin + _VenueScopedMixin +
  DeleteView`. Single-button confirm (no typed name). `http_method
  _names = ["get", "post", "head", "options"]` — strip `DELETE` the
  same way Team / League / Stage delete does. No `ProtectedError`
  branch today (no PROTECTed FKs), added proactively with a
  docstring note for when `Match.venue` lands in #16.

### Availability CRUD (3 views)

- **`AvailabilityCreateView`** — `HostRequiredMixin + _VenueScoped
  Mixin + CreateView`. Passes `venue=self.get_venue()` to the form.
  On successful save: iterate `form.warnings` and call
  `messages.warning(request, w)` for each, then redirect to
  `venue_detail`.
- **`AvailabilityUpdateView`** — `HostRequiredMixin + _VenueScoped
  Mixin + UpdateView`. `pk_url_kwarg = "aid"`; `get_queryset()`
  returns `self.get_venue().availability.all()`. Same `form.warnings
  → messages.warning` flow.
- **`AvailabilityDeleteView`** — `HostRequiredMixin + _VenueScoped
  Mixin + DeleteView`. Single-button confirm, strips `DELETE`.
  Scoped queryset matches Update.

### Decisions

- **Create assigns `venue.leagues = [url_league]` on save** (not a
  form field). Per Q4 decision: per-league UI only creates per-league
  venues. Runs after `form.save()` because M2M needs a saved PK.
- **Edit does NOT re-assign `leagues`.** The admin escape hatch for
  multi-league / universal venues must survive edits.
- **`_VenueScopedMixin.get_venue()` scopes through `league.venues`,
  not `tournament.venues`.** A universal (empty-M2M) venue is not
  visible in a per-league URL — the M2M join does not match. This is
  intentional: universal venues are admin-only.
- **Warnings via `messages.WARNING`**, not `form.warnings` threaded
  into the redirect target. Simpler plumbing; the existing
  `tournament/_base_tournament.html` already renders the messages
  region.
- **Availability is `HostRequiredMixin`.** Per AC #5 (editors cannot
  manage venues); availability is part of venue config, so editors
  are blocked on mutation. Reading availability is via
  `VenueDetailView`'s `PublicOrMemberMixin` — public / editors can
  see windows, they just cannot edit them.
- **Pattern uniformity.** Forms always receive `league=` / `venue=`
  via `get_form_kwargs()` — same shape as `TeamForm` / `StageForm`.

---

## 6. Templates

Six new templates under `templates/venue/`:

```
templates/venue/
  list.html                   # per-league venue list
  form.html                   # shared create/edit (VenueForm)
  detail.html                 # metadata + availability list
  delete.html                 # single-button confirm
  availability_form.html      # shared create/edit (VenueAvailabilityForm)
  availability_delete.html    # single-button confirm
```

All extend `tournament/_base_tournament.html`. Host-only chrome
(Edit / Delete / Add availability) is template-gated on `can_edit`.

One change to an existing template:

- **`templates/league/detail.html`** — add a "Venues" link next to
  the existing Teams section. Replaces the removed tournament-level
  nav entry.

### Decisions

- **No `import_*` templates.** CSV import is out of scope.
- **`list.html` shows a `{{ venue.availability.all|length }}`
  Windows-count column.** Scannable; a venue with zero windows is
  useless for scheduling and the count makes that visible.
- **`detail.html` lists windows sorted by `(date, starts_at)`** with
  a top-level "+ Add window" button. Empty state: "No availability
  yet. Add at least one window before the schedule runs."
- **Delete templates are single-button confirms.** No typed-name
  gate — venue has no PROTECTed children in Phase 1; misclick is
  recoverable (re-create the row).
- **`form.html` / `availability_form.html` shared between create/
  edit.** Context vars `form_title`, `submit_label` — identical
  pattern to `team/form.html`, `league/form.html`, `stage/form.html`.
- **Warning rendering** uses the messages framework's existing
  Bootstrap alert include in the base template. If the include does
  not yet exist, it is added as a small one-time chore (template is
  currently used by `TournamentDeleteView`'s ProtectedError path, so
  the include likely already lives there — verified during
  implementation).

---

## 7. Tests

### `soccer/tests/test_venue_availability_models.py` — 4 tests

1. **Factory creates cleanly.** `id` autoincrements, `created_at`
   set, defaults as designed.
2. **`ends_at <= starts_at` raises `IntegrityError`** via
   `VenueAvailability.objects.filter(pk=x).update(ends_at=…)`
   bypassing the form (DB CheckConstraint fires).
3. **Multiple windows per `(venue, date)` coexist.** Two windows on
   the same day save without uniqueness error.
4. **`venue.delete()` CASCADEs availability.** Deleting a venue
   removes its availability rows; `VenueAvailability.objects
   .filter(venue=v).count() == 0` afterwards.

### `core/tests/test_venue_forms.py` — 3 tests

5. **Inside-range date → no warnings.** `form.is_valid()` True,
   `form.warnings == []`.
6. **Outside-range date → one warning.** `form.is_valid()` still
   True; `form.warnings` contains exactly one entry naming the date
   and the tournament window.
7. **`ends_at <= starts_at` → form invalid.** Error on `ends_at`
   field; also covers the equal-time edge case.

### `core/tests/test_venue_views.py` — 10 tests

8. **Read visibility mirrors Teams.** Host sees venue list; editor
   sees venue list; anonymous user 404s on a private tournament's
   list; anonymous sees a public tournament's list.
9. **Host create happy path.** `POST venue_create` → 302, row
   saved, `venue.leagues == {url_league}`.
10. **Editor blocked on create.** `POST venue_create` as editor →
    403 (per AC #5).
11. **Duplicate name surfaces as form error.** Pre-existing venue
    with same `(tournament, name)`; `POST venue_create` → 200 with
    `name` field error; no 500.
12. **Edit preserves admin-set `leagues`.** Set up a venue with two
    leagues (direct ORM), POST `venue_edit` from one league's URL,
    assert `venue.leagues` is still exactly those two.
13. **Cross-league tampering.** URL
    `/t/.../leagues/IR/venues/<pk>/` where `pk` belongs to league
    VIS → 404.
14. **Delete.** Host POST → 302 + row gone. Editor POST → 403.
15. **Availability create, inside range.** Host POST with date
    inside tournament window → 302, row saved, `get_messages
    (response.wsgi_request)` contains no WARNING entries.
16. **Availability create, outside range.** Host POST with date
    outside window → 302, row saved, exactly one messages.WARNING
    present with the expected text.
17. **Cross-venue availability tampering.** URL
    `/…/venues/<pkA>/availability/<aidB>/edit/` where `aidB` belongs
    to venue B → 404.

### `soccer/tests/test_admin.py` — 1 added test

18. Superuser GET on `VenueAvailability` changelist / add / change
    views each return 200.

### Decisions

- **No drag-drop reorder tests** — no reorder view ships.
- **No CSV import tests** — CSV import is out of scope.
- **Warning assertion via `django.contrib.messages.get_messages`.**
  Standard Django pattern; no custom plumbing.
- **`VenueAvailabilityFactory` added to `soccer/tests/factories.py`**
  (mirrors `SoccerStageConfigFactory`'s shape). Default values:
  `date = factory.LazyAttribute(lambda o: o.venue.tournament.start_date)`
  (always inside the tournament window so tests that do not care
  about dates never accidentally trip the outside-range warning),
  `starts_at=09:00`, `ends_at=12:00`.

---

## 8. Migration

One new migration: `soccer/migrations/0004_venueavailability.py`.

- Generated via `uv run manage.py makemigrations soccer`, reviewed by
  hand.
- Expected contents: `CreateModel("VenueAvailability", …)` with the
  `ends_at > starts_at` CheckConstraint and the `(venue, date)` index.
  Django's migration graph auto-adds a dependency on
  `core.0009_team_venue_stageentry` for the cross-app FK to
  `core.Venue`.
- No data migration.
- Rollback: `uv run manage.py migrate soccer 0003` drops the table
  cleanly. No external FKs to this table yet (the scheduler in #26
  will read rows but holds no FK).

---

## 9. File changes summary

| File | Change |
|---|---|
| `soccer/models.py` | Add `VenueAvailability` class |
| `soccer/admin.py` | Register `VenueAvailability` |
| `soccer/migrations/0004_venueavailability.py` | New — auto-generated |
| `core/venue_views.py` | New — 8 views + `_VenueScopedMixin` |
| `core/forms.py` | Add `VenueForm`, `VenueAvailabilityForm` |
| `core/tournament_urls.py` | Add 8 URL patterns |
| `core/tournament_views.py` | Remove `NavItem("Venues", …)` from `_BASE_NAV_ITEMS` |
| `templates/venue/list.html` | New |
| `templates/venue/form.html` | New |
| `templates/venue/detail.html` | New |
| `templates/venue/delete.html` | New |
| `templates/venue/availability_form.html` | New |
| `templates/venue/availability_delete.html` | New |
| `templates/league/detail.html` | Add "Venues" link alongside Teams |
| `soccer/tests/factories.py` | Add `VenueAvailabilityFactory` |
| `soccer/tests/test_venue_availability_models.py` | New — 4 model tests |
| `soccer/tests/test_admin.py` | Extend with 1 admin smoke test |
| `core/tests/test_venue_forms.py` | New — 3 form tests |
| `core/tests/test_venue_views.py` | New — 10 view + permission tests |

Nothing else touched. The `core.Venue` model, `core.League` / `core
.Tournament`, and existing Team / League / Stage CRUD stay as-is.

---

## 10. Parent-spec deviations

- **Tournament-level "Venues" nav entry removed.** Parent spec §16's
  left-nav listing includes "Venues" at the tournament level; this
  design surfaces venue management per-league (alongside Teams)
  instead. Rationale (Q3a): in practice each league owns a
  non-overlapping set of venues, so a flat tournament-wide list is
  lower-value than per-league scoping. Universal and multi-league
  venues remain possible via admin.
- **Per-league UI hides `venue.leagues` M2M.** Parent spec keeps the
  M2M open-ended and allows empty = any league. The per-league form
  pins `venue.leagues = [url_league]` on create and does not expose
  the picker. Admin remains the escape hatch for multi-league or
  universal venues. Rationale (Q4): same as above — the common case
  is one league per venue.
- **`VenueAvailability` lives in `soccer/`.** Matches the #7 spec's
  deferral note. Rationale: league apps own their physical venues
  in practice; a cross-app availability model would be speculative
  generalisation. The cross-app FK to `core.Venue` is resolved via
  the string form `"core.Venue"`; related_name `availability` is
  reachable as `venue.availability` from core callers.
- **Single-button venue delete.** Parent spec does not specify a
  confirmation style; this design uses a single-button confirm
  (matching Stage delete) rather than Team / League's typed-name
  gate. Rationale: no PROTECTed children exist in Phase 1 (the
  eventual `Match.venue` is `SET_NULL` per spec §5.1), so blast
  radius is bounded to the venue itself and its availability rows.
  Gating can be raised when scheduler FKs land.

No other deviations. Model field names, constraint name
(`soccer_venueavailability_ends_after_start`), and index name
(`soccer_venueavail_venue_date_idx`) match the project's existing
naming conventions.
