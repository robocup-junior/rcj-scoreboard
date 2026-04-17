# Team + Venue + StageEntry Models — Design Spec

**Issue:** [#7 — Team + Venue + StageEntry models](https://github.com/robocup-junior/rcj-scoreboard/issues/7)
**Parent spec:** [`2026-04-15-rcj-scoreboard-design.md`](2026-04-15-rcj-scoreboard-design.md) §5.1
**Status:** approved, ready to plan

---

## 1. Scope

Add three new `core/` models — `Team`, `Venue`, `StageEntry` — plus admin
registrations, factories, tests, and one migration. Nothing else.

**In scope**
- `core.Team` model (league-scoped, with `external_ref` JSON bag)
- `core.Venue` model (tournament-scoped, M2M to `League`)
- `core.StageEntry` model (stage-participation SSOT, team PROTECTed)
- Admin registrations for all three
- factory-boy factories for all three
- Model-level tests (fields, defaults, uniqueness, PROTECT, status flow)
- Admin smoke tests (changelist / add / change views)
- One migration file: `core/migrations/0009_team_venue_stageentry.py`

**Out of scope (explicit non-goals)**
- Team CRUD views, CSV import, public/member-only serializer split — issue #12
- Venue CRUD views + `VenueAvailability` model (lives in `soccer/`) — issue #13
- `StageEntry` management UI, "populate from source stage" button,
  `frozen_at`-based edit restrictions, unfreeze action — issue #14
- Cross-tournament validation of `Venue.leagues` (all leagues must belong
  to the venue's tournament) — deferred to the CRUD view / serializer in #13
- Automatic transitions of `StageEntry.status` (e.g. stage completion
  flipping entries to `advanced` / `eliminated`) — emerges with fixture
  generation and standings in #20+
- `Match` model and its PROTECT reference back to `Team` — issue #16.
  Until #16 lands, the "delete Team is PROTECTed while a Match references
  it" half of the parent-spec rule is not enforceable; the `StageEntry`
  half is enforced here.
- Withdrawal-forfeit propagation to scheduled matches — issue #16+
- Any DRF serializers / API endpoints — issues #31/#34
- Any soft-delete / archive flag on these models — not in parent spec

---

## 2. `Team` model

```python
class Team(models.Model):
    league = models.ForeignKey(
        League, on_delete=models.CASCADE, related_name="teams"
    )
    name = models.CharField(max_length=120)
    country = CountryField(help_text="ISO-3166-1 alpha-2 country code.")
    seed = models.PositiveIntegerField(null=True, blank=True)
    start_number = models.PositiveIntegerField(null=True, blank=True)
    mentor_name = models.CharField(max_length=200, blank=True, default="")
    mentor_email = models.EmailField(blank=True, default="")
    members = models.TextField(blank=True, default="")
    external_ref = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["league", "name", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["league", "name"],
                name="core_team_league_name_uniq",
            ),
            models.UniqueConstraint(
                fields=["league", "start_number"],
                condition=models.Q(start_number__isnull=False),
                name="core_team_league_start_number_uniq",
            ),
        ]

    def __str__(self):
        return self.name
```

### Design decisions

- **`name` — `max_length=120`.** Team names in RCJ practice are free-form
  and occasionally long ("Robonauts of Lincoln High School"). 120 keeps
  headroom without silliness; consistent with `Tournament.name` style.
- **`country` — `CountryField` from `django-countries`.** Parent spec
  says `CharField(2)` ISO-3166-1 alpha-2; the project already depends on
  `django-countries` (see `Region.country_codes`) and `CountryField` is a
  `CharField(max_length=2)` under the hood with a validated vocabulary
  and a nice admin widget. Using the ecosystem dep is a strict upgrade.
- **`seed` and `start_number` — `PositiveIntegerField(null=True)`.** Both
  are optional at creation; `seed` is filled in at fixture generation
  (parent spec §7.3), `start_number` is the host-assigned bib number and
  doubles as the final deterministic-fallback tiebreaker (§8).
- **`unique(league, name)` — unconditional.** Per issue AC.
- **`unique(league, start_number)` — partial, `WHERE start_number IS NOT
  NULL`.** Per issue AC: "unique when non-null." Implemented as a
  functional `UniqueConstraint` with `condition=Q(start_number__isnull
  =False)`. This sidesteps the ambiguous SQL-null-vs-null semantics and
  lets multiple teams coexist without a start number. Postgres handles
  this natively; SQLite ≥ 3.8.0 also supports partial indexes so the
  constraint works in the dev SQLite too.
- **Mentor + members fields — `blank=True, default=""`** (not `null=True`).
  Django convention for string fields: use empty string, not NULL. These
  are member-only fields per parent spec §5.1; the public/member split is
  a serializer/template concern and is not in this issue.
- **`external_ref` — `JSONField(default=dict, blank=True)`.** Matches
  `User.external_ref` and `Tournament.external_ref`. `default=dict`
  (callable) so each instance gets a fresh dict.
- **No `updated_at`.** Symmetric with `League` / `Stage`. Parent spec
  doesn't require one.
- **`on_delete=CASCADE` to League.** Deleting a league drops its teams —
  but only via the "delete league" path, which itself is gated by
  `Tournament.is_archived` in practice (archiving is the recommended
  safe path). Deletion of a `Team` is additionally blocked when any
  `StageEntry` references it (PROTECT on `StageEntry.team`, below).
- **Ordering `["league", "name"]`.** Stable, human-useful default for
  admin lists; `(league, name)` is already unique, so ordering is total.

---

## 3. `Venue` model

```python
class Venue(models.Model):
    tournament = models.ForeignKey(
        Tournament, on_delete=models.CASCADE, related_name="venues"
    )
    name = models.CharField(max_length=120)
    short_name = models.CharField(max_length=20)
    leagues = models.ManyToManyField(
        League,
        blank=True,
        related_name="venues",
        help_text="Leagues this venue may host. Empty means any league.",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["tournament", "name", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["tournament", "name"],
                name="core_venue_tournament_name_uniq",
            ),
        ]

    def __str__(self):
        return self.name
```

### Design decisions

- **`name` / `short_name`.** Parent spec examples: `"Field 01"` / `"F1"`.
  `short_name` is used in dense schedule grids and print layouts
  (max 20 chars is plenty — real-world values are 1–4 chars). No
  uniqueness on `short_name` because two venues may legitimately share
  an abbreviation across pitch layouts; ambiguity shows up in the UI,
  not in the schema.
- **`leagues` — plain M2M, no `through=`.** No through-model payload is
  required; an empty M2M means "any league is allowed here". Parent
  spec §5.1 comment: "empty = any league; otherwise restrict."
- **Cross-tournament validation deferred.** The parent spec implies that
  every league linked via `Venue.leagues` must belong to the venue's
  `tournament`. Enforcing this at the DB is awkward (M2M-through with a
  CheckConstraint referencing the tournament FK from both sides). The
  pragmatic place is the venue's `ModelForm` / DRF serializer, which
  ship with issue #13. For this issue, we document the invariant but do
  not enforce it; existing leagues live under tournaments already, so
  the admin's `autocomplete_fields` already narrows the UI surface.
- **`unique(tournament, name)`.** Per issue AC.
- **`on_delete=CASCADE` to Tournament.** Deleting a tournament drops its
  venues. Consistent with the project's "archive, don't delete"
  tournament UX.
- **No `updated_at`.** Symmetric with League / Stage / Team.

---

## 4. `StageEntry` model

```python
class StageEntry(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        WITHDRAWN = "withdrawn", "Withdrawn"
        ADVANCED = "advanced", "Advanced"
        ELIMINATED = "eliminated", "Eliminated"

    stage = models.ForeignKey(
        Stage, on_delete=models.CASCADE, related_name="entries"
    )
    team = models.ForeignKey(
        Team, on_delete=models.PROTECT, related_name="stage_entries"
    )
    group = models.PositiveIntegerField(null=True, blank=True)
    seed = models.PositiveIntegerField(null=True, blank=True)
    status = models.CharField(
        max_length=12, choices=Status.choices, default=Status.ACTIVE
    )
    entered_at = models.DateTimeField(auto_now_add=True)
    frozen_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["stage", "group", "seed", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["stage", "team"],
                name="core_stageentry_stage_team_uniq",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    status__in=["active", "withdrawn", "advanced", "eliminated"]
                ),
                name="core_stageentry_status_valid",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(frozen_at__isnull=True)
                    | models.Q(frozen_at__gte=models.F("entered_at"))
                ),
                name="core_stageentry_frozen_gte_entered",
            ),
        ]
        indexes = [
            models.Index(
                fields=["stage", "group"],
                name="core_stageentry_group_idx",
            ),
        ]

    def __str__(self):
        return f"{self.team} @ {self.stage} ({self.get_status_display()})"

    def clean(self):
        """Reject team/stage pairs from different leagues. Uses the FK
        descriptors (not ``_id``) so unsaved related objects are caught
        too. Full form/serializer enforcement lands with #13/#14; this
        hook covers the admin-form + any ``full_clean()`` caller today.
        """
        super().clean()
        errors = {}
        try:
            stage = self.stage
            team = self.team
        except (Stage.DoesNotExist, Team.DoesNotExist):
            stage = team = None
        if stage is not None and team is not None and stage.league_id != team.league_id:
            errors["team"] = "Team's league must match the stage's league."
        if errors:
            raise ValidationError(errors)
```

### Design decisions

- **`on_delete=PROTECT` for `team`.** Per parent spec §5.1: "Deleting a
  `Team` is blocked while any `StageEntry` or `Match` references it."
  This half of the rule (StageEntry) ships with this issue; the `Match`
  half lands with #16. PROTECT raises `ProtectedError`, which Django's
  admin surfaces cleanly as a red banner.
- **`on_delete=CASCADE` for `stage`.** Deleting a stage removes its
  entries. This is destructive but deliberate — a stage carries
  fixtures and results, so in practice hosts archive the *tournament*
  rather than deleting a stage. We follow the parent spec's "archive,
  don't delete" philosophy without adding a separate soft-delete field
  at this layer.
- **`status` — `TextChoices` AND DB `CheckConstraint`.** Exactly the
  same belt-and-braces pattern as `Stage.status` and
  `TournamentMembership.role`. Python enum for app code; DB constraint
  defends `.update()` / hand-written SQL that bypasses form validation.
  `max_length=12` fits the longest value (`"eliminated"`) with headroom.
- **`group`, `seed` — `PositiveIntegerField(null=True, blank=True)`.**
  Parent spec: `group` is for multi-group round-robin (null otherwise);
  `seed` is "assigned at fixture generation or manually." Both nullable
  at create-time; validation that a group-ful RR stage's entries all
  have a group is a fixture-generator concern (#20).
- **`entered_at` — `auto_now_add=True`.** Set once at create; fits the
  parent spec's "entered_at datetime" description.
- **`frozen_at` — nullable, no auto-set here.** The rule "set when
  fixtures first generate" is a fixture-pipeline concern (#20). For
  this issue the field exists and defaults to null; test #6 below
  asserts exactly that on creation.
- **Index `(stage, group)`.** Per parent spec. Supports the hot path
  "find active entries for this stage's group X" in the RR generator.
- **No unique on `(stage, seed)`.** Parent spec doesn't require it and
  the standings spec (§8) explicitly relies on `id` as the final
  tiebreaker — so `seed` collisions are permitted and broken further
  downstream. Keeping the option open avoids gratuitous friction in
  admin editing.
- **No `(stage, group, seed)` index.** `(stage, group)` already narrows
  to a small set in practice (8–16 entries per group).
- **Ordering `["stage", "group", "seed", "id"]`.** Matches the sort that
  fixture generation and standings use conceptually; `id` breaks final
  ties so the ordering is total and the admin changelist is
  deterministic. Team.Meta.ordering and Venue.Meta.ordering follow the
  same principle (append `id` for total ordering).
- **`CheckConstraint core_stageentry_frozen_gte_entered`.** Added
  after review feedback — enforces `frozen_at IS NULL OR frozen_at >=
  entered_at`. The field is written by fixture generation (#20) but
  admin and bulk-import callers can currently hit the column, so the
  DB is the safety net.
- **Model-level `clean()` cross-league guard.** Added after review
  feedback — the DB can't express `team.league == stage.league` as a
  CheckConstraint, and the spec's deferral to #13/#14 left the admin
  and any `full_clean()` caller unprotected in the meantime. Model
  clean is the cheap middle ground; raw `.save()`/`.update()` still
  bypass (operator-owned paths).

---

## 5. Admin

Three new registrations in `core/admin.py`, following the existing
`TournamentMembership` / `Stage` style:

```python
@admin.register(Team)
class TeamModelAdmin(admin.ModelAdmin):
    list_display = ("name", "league", "country", "seed", "start_number")
    list_filter = ("league__tournament", "league", "country")
    list_select_related = ("league", "league__tournament")
    search_fields = ("name", "league__name", "league__tournament__name")
    autocomplete_fields = ("league",)
    readonly_fields = ("created_at",)
    fieldsets = (
        (None, {"fields": ("league", "name", "country", "created_at")}),
        ("Seeding", {"fields": ("seed", "start_number")}),
        (
            "Mentor / members (member-only)",
            {"fields": ("mentor_name", "mentor_email", "members")},
        ),
        ("Advanced", {"fields": ("external_ref",), "classes": ("collapse",)}),
    )


@admin.register(Venue)
class VenueModelAdmin(admin.ModelAdmin):
    list_display = ("name", "short_name", "tournament")
    list_filter = ("tournament",)
    list_select_related = ("tournament",)
    search_fields = ("name", "short_name", "tournament__name")
    autocomplete_fields = ("tournament",)
    filter_horizontal = ("leagues",)
    readonly_fields = ("created_at",)

    def formfield_for_manytomany(self, db_field, request, **kwargs):
        # Scope the leagues picker to the venue's own tournament —
        # without this, admin users can attach cross-tournament leagues
        # (parent spec invariant that #13's serializer will also
        # enforce).
        if db_field.name == "leagues":
            venue_id = request.resolver_match.kwargs.get("object_id")
            if venue_id:
                venue = Venue.objects.filter(pk=venue_id).first()
                if venue is not None:
                    kwargs["queryset"] = League.objects.filter(
                        tournament_id=venue.tournament_id
                    )
        return super().formfield_for_manytomany(db_field, request, **kwargs)


@admin.register(StageEntry)
class StageEntryModelAdmin(admin.ModelAdmin):
    list_display = ("team", "stage", "group", "seed", "status", "frozen_at")
    list_filter = (
        "status",
        "stage__league__tournament",
        "stage__league",
    )
    list_select_related = ("team", "stage", "stage__league")
    search_fields = (
        "team__name",
        "stage__name",
        "stage__league__name",
    )
    autocomplete_fields = ("stage", "team")
    readonly_fields = ("entered_at",)
```

- **No `ModelAdmin.ordering = (...)` overrides.** Each of the three
  admins inherits ordering from the model's `Meta.ordering`, which is
  total (`id` as final tie-breaker). An admin-level override would
  duplicate the declaration and risks drift (as happened mid-review —
  the Team/Venue admin overrides were missing the `id` tie-breaker and
  silently overrode the model).

- `list_select_related` reaches two levels deep
  (`league__tournament`, `stage__league`) to avoid N+1 in the
  changelist display and filter rendering.
- `filter_horizontal = ("leagues",)` on `Venue` for a usable M2M picker.
- `autocomplete_fields` for every FK — consistent with the existing
  admin classes and ensures the `TeamAdmin` + `StageEntryAdmin`
  autocomplete requests hit `LeagueAdmin` and `StageAdmin` /
  `TeamAdmin`, which already have `search_fields`.
- `Team` uses fieldsets to group mentor/member fields under a clearly
  labelled "member-only" section — a small UX nudge that previews the
  public/member split that lands in #12.
- Coverage omits `admin.py` per `pyproject.toml` — so admin stays
  relatively light-touch but the smoke tests below still exercise the
  code paths.

---

## 6. Factories

Append to `core/tests/factories.py`:

```python
class TeamFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "core.Team"

    league = factory.SubFactory(LeagueFactory)
    name = factory.Sequence(lambda n: f"Team {n}")
    country = "SK"


class VenueFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "core.Venue"

    tournament = factory.SubFactory(TournamentFactory)
    name = factory.Sequence(lambda n: f"Field {n:02d}")
    short_name = factory.Sequence(lambda n: f"F{n:02d}")


class StageEntryFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "core.StageEntry"

    stage = factory.SubFactory(StageFactory)
    # LazyAttribute so the team is pinned to the stage's league, keeping
    # the factory internally consistent with the cross-league invariant
    # even though we don't DB-enforce it in this issue.
    team = factory.LazyAttribute(
        lambda o: TeamFactory(league=o.stage.league)
    )
```

- `TeamFactory.country = "SK"`. A fixed valid ISO-2 is deterministic and
  matches the host team's country of the #7 spec example. Tests that
  care about country diversity can override.
- `VenueFactory.short_name` uses the same numeric sequence as `name` —
  keeps them aligned without a second Sequence counter.
- `StageEntryFactory.team` is a `LazyAttribute` that pins the team to
  the stage's league. This avoids accidentally producing entries with a
  cross-league team (which would look correct to the DB but is
  semantically broken). Explicit overrides still work:
  `StageEntryFactory(stage=s, team=t)`.
- Model strings (`"core.Team"`, …) over class imports — same pattern as
  existing factories.

---

## 7. Tests

### Model tests — new file `core/tests/test_team_venue_stageentry_models.py`

1. **Team creation defaults.** Factory-created `Team` saves.
   `external_ref == {}`. `created_at` set. `mentor_name` / `mentor_email`
   / `members` default to empty strings (not null).
2. **Team `unique(league, name)`.** Duplicate `(league, name)` raises
   `IntegrityError`. Same name across different leagues is allowed.
3. **Team `unique(league, start_number)` — partial.** Duplicate non-null
   `(league, start_number)` raises `IntegrityError`. Two teams in the
   same league with `start_number=None` coexist. Same `start_number`
   across different leagues is allowed.
4. **Venue creation defaults.** Factory-created `Venue` saves. Empty
   `leagues` M2M means "any league" — no validation error, `.leagues
   .count() == 0`.
5. **Venue `unique(tournament, name)`.** Duplicate `(tournament, name)`
   raises `IntegrityError`. Same name across different tournaments is
   allowed.
6. **StageEntry creation defaults.** Factory-created `StageEntry` saves.
   `status == "active"`. `entered_at` set. `frozen_at` is None.
7. **StageEntry `unique(stage, team)`.** A second `StageEntry` for the
   same `(stage, team)` raises `IntegrityError`. (Issue AC: "cannot add
   same team to a stage twice.")
8. **StageEntry status check constraint.** `StageEntry.objects.filter(
   pk=e.pk).update(status="garbage")` raises `IntegrityError` — the DB
   constraint fires even when the Python `TextChoices` layer is
   bypassed.
9. **StageEntry withdrawn flow.** Flip `status` to `"withdrawn"`, save,
   reload — the value persists, entry still exists (withdrawal is a
   state, not a delete). The related match-forfeit behavior is #16.
10. **Team delete PROTECT via StageEntry.** `team.delete()` raises
    `ProtectedError` while a `StageEntry` references it. After deleting
    the `StageEntry`, the team deletes cleanly.
11. **Stage delete CASCADE.** Deleting a `Stage` removes its
    `StageEntry` rows but leaves the referenced teams intact.
12. **Tournament delete cascades to Venues.** Deleting a `Tournament`
    removes its `Venues` (and the M2M link rows to leagues).

### Admin smoke tests — extend `core/tests/test_admin.py`

13. Superuser GET on `Team` changelist, add, and change views each
    return 200.
14. Superuser GET on `Venue` changelist, add, and change views each
    return 200.
15. Superuser GET on `StageEntry` changelist, add, and change views each
    return 200.
16. `StageEntryAdmin`'s autocomplete for `stage` and `team` returns the
    linked records (exercises the `search_fields` wiring on
    `StageAdmin` / `TeamAdmin`).

---

## 8. Migration

One new migration file: `core/migrations/0009_team_venue_stageentry.py`.

- Generated via `uv run manage.py makemigrations core`, then reviewed by
  hand.
- Expected contents:
  - `CreateModel("Team", …)` with the two `UniqueConstraint`s (name
    unconditional, start_number partial).
  - `CreateModel("Venue", …)` with `UniqueConstraint(tournament, name)`
    and the M2M `leagues` relation table.
  - `CreateModel("StageEntry", …)` with the `(stage, team)` unique
    constraint, the status check constraint, and the `(stage, group)`
    index.
- No data migration.
- Rollback: `uv run manage.py migrate core 0008` drops the three new
  tables (and the `venue_leagues` join table) cleanly. No external
  FKs yet; `Match` (#16) will reference `Team` once it lands.

---

## 9. File changes summary

| File | Change |
|---|---|
| `core/models.py` | Add `Team`, `Venue`, `StageEntry` classes |
| `core/admin.py` | Register `Team`, `Venue`, `StageEntry` |
| `core/tests/factories.py` | Add `TeamFactory`, `VenueFactory`, `StageEntryFactory` |
| `core/tests/test_team_venue_stageentry_models.py` | New — the 12 model-level tests |
| `core/tests/test_admin.py` | Extend with 4 admin smoke tests |
| `core/migrations/0009_team_venue_stageentry.py` | New — auto-generated |

Nothing else touched; all existing models, admins, factories, and tests
stay as-is.

---

## 10. Parent-spec deviations

- **`Team.country` uses `CountryField`**, not a bare `CharField(2)`.
  Rationale: the `django-countries` dep is already in use and provides
  validated ISO-2 values + admin widget for free. Storage width and
  ISO-2 semantics are identical, so this is a strict upgrade.
- **`Venue.leagues` cross-tournament invariant is not DB-enforced.**
  Parent spec implies the invariant ("leagues M2M — empty = any
  league; otherwise restrict"); this design defers enforcement to the
  Venue form/serializer (#13). Rationale in §3.
- **Team delete PROTECT is one-sided in v1.** Parent spec names both
  `StageEntry` and `Match` as blockers; only `StageEntry` ships here.
  `Match`'s PROTECT FK to `Team` is a requirement on #16, tracked in
  that issue.
- **`StageEntry.frozen_at >= entered_at` CheckConstraint.** Added
  mid-review (not in the original spec). Closes a latent corruption
  path before #20 starts writing the field.
- **`StageEntry.clean()` cross-league validation.** Added mid-review
  (not in the original spec). The spec deferred enforcement to
  #13/#14's form/serializer layer; `clean()` is the cheaper middle
  ground that protects the admin and `full_clean()` callers today.
- **`VenueModelAdmin.formfield_for_manytomany`.** Added mid-review —
  scopes the `leagues` M2M picker to the venue's own tournament so
  admin can't persist a cross-tournament assignment before #13's
  serializer enforcement lands.

No other parent-spec deviations. Field names, constraint names, index
name, and the `status` vocabulary match §5.1 exactly.
