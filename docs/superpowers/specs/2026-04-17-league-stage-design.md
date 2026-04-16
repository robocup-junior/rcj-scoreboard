# League + Stage Models — Design Spec

**Issue:** [#6 — League + Stage models](https://github.com/robocup-junior/rcj-scoreboard/issues/6)
**Parent spec:** [`2026-04-15-rcj-scoreboard-design.md`](2026-04-15-rcj-scoreboard-design.md) §5.1
**Status:** approved, ready to plan

---

## 1. Scope

Add two new `core/` models — `League` and `Stage` — plus their factories, admin registrations, and one migration. Nothing else.

**In scope**
- `core.League` model
- `core.Stage` model (free-form `league_app` + `stage_type`, status enum)
- Admin registrations for both
- factory-boy factories for both
- Model-level tests (creation, constraints, ordering, normalization)
- Admin smoke tests (changelist / add / change views)
- One migration file: `core/migrations/0008_league_stage.py`

**Out of scope (explicit non-goals)**
- `Team`, `Venue`, `StageEntry` — issue #7
- `SoccerStageConfig` (1:1 with Stage, rr_legs, swiss_rounds, bracket_size, seed_source_stage) — issue #15
- Fixture generation — issues #20+
- League-scoped schedule overrides — Phase 2
- Stage status transition enforcement (draft → open → complete rules) — comes with fixture generation (#20+); v1 stores the field but does not enforce transitions
- CRUD views / URLs / templates — issue #11
- DRF serializers and API endpoints — issue #31
- Any soft-delete or archive flag on League/Stage — not in parent spec

---

## 2. `League` model

```python
class League(models.Model):
    tournament = models.ForeignKey(
        Tournament, on_delete=models.CASCADE, related_name="leagues"
    )
    name = models.CharField(max_length=100)
    abbrev = models.CharField(
        max_length=10,
        validators=[RegexValidator(r"^[A-Z0-9]+$", "Use uppercase letters and digits only.")],
        help_text="Short code used in URLs and match codes, e.g. IR, VIS, E1SK.",
    )
    order = models.PositiveIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["tournament", "order", "name"]
        constraints = [
            models.UniqueConstraint(
                "tournament",
                Upper("abbrev"),
                name="core_league_tournament_abbrev_ci_uniq",
            ),
            models.UniqueConstraint(
                fields=["tournament", "name"],
                name="core_league_tournament_name_uniq",
            ),
            models.UniqueConstraint(
                fields=["tournament", "order"],
                name="core_league_tournament_order_uniq",
            ),
        ]

    def save(self, *args, **kwargs):
        if self.abbrev:
            self.abbrev = self.abbrev.upper()
        super().save(*args, **kwargs)
```

### Design decisions

- **`name` — `max_length=100`.** League names in practice can be long, e.g. `"Entry 1:1 Standard Kit"` (22 chars). 100 is generous without being silly.
- **`abbrev` — `max_length=10`, `^[A-Z0-9]+$`.** Used in URLs (`/leagues/{abbrev}/…` per parent spec §10) and in match codes. Uppercase alphanumeric keeps both terse and URL-safe. Example abbrevs hosts might pick: `IR`, `VIS`, `E1SK`, `E1IR`.
- **`abbrev` normalization.** `save()` upper-cases the value before the regex validator fires. DB-level case-insensitive uniqueness is enforced independently via a functional `UniqueConstraint` on `(tournament, Upper("abbrev"))` (named `core_league_tournament_abbrev_ci_uniq`) — same pattern as `User.email`'s `Lower("email")` constraint. This keeps the guarantee intact even when raw `UPDATE` or `.update()` calls bypass `save()`.
- **`order` — `PositiveIntegerField` with `unique(tournament, order)`.** Strict uniqueness. Reorder UX (bulk renumber / swap) is issue #11's problem; v1 requires the host to pick non-colliding orders.
- **`on_delete=CASCADE` to Tournament.** Deleting a tournament drops its leagues (and their stages). Matches the existing `Tournament → TournamentMembership` pattern. Soft-delete via `Tournament.is_archived` is the recommended safe path.
- **No `updated_at`.** Matches `Region` / `RegionAdmin`. Parent spec doesn't require it.
- **No soft-delete.** Not in parent spec.

---

## 3. `Stage` model

```python
class Stage(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        OPEN = "open", "Open"
        COMPLETE = "complete", "Complete"

    league = models.ForeignKey(
        League, on_delete=models.CASCADE, related_name="stages"
    )
    name = models.CharField(max_length=100)
    order = models.PositiveIntegerField()
    league_app = models.CharField(
        max_length=32,
        help_text="Which per-league app owns this stage's config (e.g. 'soccer').",
    )
    stage_type = models.CharField(
        max_length=32,
        help_text="Interpreted by league_app. Soccer: round_robin | swiss | single_elim.",
    )
    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.DRAFT
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["league", "order"]
        constraints = [
            models.UniqueConstraint(
                fields=["league", "order"],
                name="core_stage_league_order_uniq",
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=["draft", "open", "complete"]),
                name="core_stage_status_valid",
            ),
        ]
        indexes = [
            models.Index(
                fields=["league_app", "stage_type"],
                name="core_stage_app_type_idx",
            ),
        ]
```

### Design decisions

- **`status` — `TextChoices` at the Python layer AND a DB `CheckConstraint`.** Mirrors the `TournamentMembership.role` pattern. Python enum for app code; DB constraint defends against hand-written SQL / `.update()` calls that bypass Python-level validation.
- **`stage_type` — plain CharField, no `choices=`.** Acceptance criterion: "free-form string so a future `rescue` app can add values without a core migration." Enforced by a test asserting `_meta.get_field("stage_type").choices` is falsy.
- **`league_app` — plain CharField, no validator, no `choices=`.** Symmetric reasoning: the whole point of this column (per parent spec §5.1 comment) is to decouple core from per-league apps. A validator re-couples it. Bad values surface at the per-league view-layer routing.
- **`on_delete=CASCADE` to League.** Deleting a league drops its stages. Symmetric with League → Tournament.
- **`unique(league, order)`.** Per parent spec §5.1. Same reorder-pain tradeoff as League; reorder UX is #11's problem.
- **Index on `(league_app, stage_type)`.** Per parent spec §5.1. Supports future "list all soccer single-elim stages" queries from per-league apps.
- **No status-transition enforcement.** v1 stores the field and defaults to `draft`; the `draft → open → complete` state machine arrives with fixture generation (#20+).
- **No `updated_at`.** Symmetric with League.

---

## 4. Admin

Two new registrations in `core/admin.py`, following the existing Tournament / Region pattern:

```python
@admin.register(League)
class LeagueModelAdmin(admin.ModelAdmin):
    list_display = ("name", "abbrev", "tournament", "order")
    list_filter = ("tournament",)
    list_select_related = ("tournament",)
    search_fields = ("name", "abbrev", "tournament__name")
    autocomplete_fields = ("tournament",)
    ordering = ("tournament", "order")
    readonly_fields = ("created_at",)


@admin.register(Stage)
class StageModelAdmin(admin.ModelAdmin):
    list_display = ("name", "league", "order", "league_app", "stage_type", "status")
    list_filter = ("status", "league_app", "stage_type", "league__tournament")
    list_select_related = ("league", "league__tournament")
    search_fields = ("name", "league__name", "league__tournament__name")
    autocomplete_fields = ("league",)
    ordering = ("league", "order")
    readonly_fields = ("created_at",)
```

- `autocomplete_fields` for the FK columns — consistent with existing `TournamentModelAdmin` and `TournamentMembershipModelAdmin`.
- `list_select_related` to avoid N+1 on the changelist. For Stage this reaches two levels deep (`league__tournament`) so the `tournament` column in `list_display` — if added later — doesn't requery.
- `list_filter` on the categorical columns (`status`, `league_app`, `stage_type`) and on `tournament` / `league__tournament` for hierarchical drill-down.

---

## 5. Factories

Append to `core/tests/factories.py`:

```python
class LeagueFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "core.League"

    tournament = factory.SubFactory(TournamentFactory)
    name = factory.Sequence(lambda n: f"League {n}")
    abbrev = factory.Sequence(lambda n: f"L{n:03d}")  # "L000", "L001", ...
    order = factory.Sequence(lambda n: n)


class StageFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "core.Stage"

    league = factory.SubFactory(LeagueFactory)
    name = factory.Sequence(lambda n: f"Stage {n}")
    order = factory.Sequence(lambda n: n)
    league_app = "soccer"
    stage_type = "round_robin"
```

- `LeagueFactory.abbrev` produces `L000`, `L001`, … — matches the `^[A-Z0-9]+$` regex, stays under 10 chars, guaranteed unique via `Sequence`.
- `StageFactory` defaults to `league_app="soccer"`, `stage_type="round_robin"` — the realistic v1 case; tests can override.
- Model strings (`"core.League"`, `"core.Stage"`) instead of class imports — same pattern as existing factories; lets factory-boy resolve via the app registry at first-use time.

---

## 6. Tests

### Model tests — new file `core/tests/test_league_stage_models.py`

1. **Basic creation & defaults.** Factory-created `League` and `Stage` save. `Stage.status` defaults to `"draft"`. `Stage.created_at` is set. `League.created_at` is set.
2. **League unique constraints.** `unique(tournament, abbrev)`, `unique(tournament, name)`, `unique(tournament, order)` each raise `IntegrityError` on duplicate insert. Same `abbrev` across different tournaments is allowed.
3. **Stage ordering.** `unique(league, order)` enforced. `Stage._meta.ordering == ["league", "order"]`. Queryset returns stages in order across multiple leagues.
4. **`abbrev` normalization.** `League(abbrev="ir")` saves as `"IR"`. `League(abbrev="I-R").full_clean()` raises `ValidationError` (regex rejects the hyphen).
5. **`stage_type` is free-form.** `Stage._meta.get_field("stage_type").choices` is falsy. `Stage` with `stage_type="made_up_type"` saves without DB error. (Acceptance criterion.)
6. **`league_app` is free-form.** Symmetric to #5. `Stage` with `league_app="rescue"` saves without DB error.
7. **Status CheckConstraint.** `Stage.objects.filter(pk=s.pk).update(status="garbage")` raises `IntegrityError` — the DB constraint fires even when the Python `TextChoices` layer is bypassed.
8. **Cascade.** Deleting a `Tournament` deletes its `Leagues` and their `Stages`. Deleting a `League` deletes its `Stages`.

### Admin smoke tests — extend `core/tests/test_admin.py`

9. Superuser GET on `League` changelist, add, and change views each return 200.
10. Superuser GET on `Stage` changelist, add, and change views each return 200.
11. Autocomplete endpoint for League (as used by StageAdmin) returns the linked league.

---

## 7. Migration

One new migration file: `core/migrations/0008_league_stage.py`.

- Generated via `uv run manage.py makemigrations core`, then reviewed by hand.
- Expected contents:
  - `CreateModel("League", …)` with three `UniqueConstraint`s (abbrev, name, order — each per-tournament).
  - `CreateModel("Stage", …)` with the `(league, order)` unique constraint, the `status` check constraint, and the `(league_app, stage_type)` index.
- No data migration — new tables.
- Rollback: `uv run manage.py migrate core 0007` drops both tables cleanly. No FKs from outside `core` reference these models yet (those arrive in #7 and #15).

---

## 8. File changes summary

| File | Change |
|---|---|
| `core/models.py` | Add `League`, `Stage` classes (+ `RegexValidator` import) |
| `core/admin.py` | Register `League`, `Stage` |
| `core/tests/factories.py` | Add `LeagueFactory`, `StageFactory` |
| `core/tests/test_league_stage_models.py` | New — the 8 model-level tests |
| `core/tests/test_admin.py` | Extend with 3 admin smoke tests (League views, Stage views, autocomplete) |
| `core/migrations/0008_league_stage.py` | New — auto-generated |

Nothing else touched; `Tournament`, `Region`, `User`, `TournamentMembership`, their admins, factories, and tests remain as-is.

---

## 9. Parent-spec deviations

None. The parent spec §5.1 fields, constraints, index, and comment semantics are preserved exactly. The only parent-spec example that's stale — `"2vs2 LW"` / abbrev `"LW"` — is a placeholder; this spec's example abbrevs (`IR`, `VIS`, `E1SK`) are illustrative of the current soccer league lineup but are not hard-coded anywhere in the schema.
