# Referee + availability + eligibility + conflicts models — design

**Issue:** [#17](../../../../issues/17)
**Date:** 2026-04-20
**Status:** design approved; implementation pending

## Summary

Adds the Referee data model to the `soccer/` app per spec §5.2: a
`Referee` record plus three child models — `RefereeAvailability`,
`RefereeLeagueEligibility`, `RefereeTeamConflict` — that together
power auto-placement (#26) and assignment validation (#18).

This design is a direct translation of the acceptance criteria in #17
and the spec's §5.2 field list, with four resolved design decisions
captured below.

## Scope

### In scope

- Four models in `soccer/models.py`, one migration, admin
  registrations, factories, and tests.

### Out of scope (tracked elsewhere)

- `MatchReferee` through-model for assigning referees to matches (#18).
- Referee bulk CSV/JSON import (#43, Phase 2).
- Any UI beyond Django admin.
- Auto-placement algorithm itself (#26).

## Resolved design decisions

### Q1 — Cross-tournament invariants: Python-level only

`RefereeLeagueEligibility.league.tournament_id` must equal
`referee.tournament_id`, and likewise for
`RefereeTeamConflict.team.league.tournament_id`. These invariants are
enforced in each model's `clean()`. No denormalized `tournament` FK is
added to the through tables, and no DB `CheckConstraint` is added
(joined-field check constraints are not expressible in Django across
backends).

Rationale:

- Matches existing patterns in the codebase
  (`Match._record_fk_invariants`, `SoccerStageConfig.clean`).
- A referee is scoped to a single tournament by `Referee.tournament`
  and, per user guidance, is rarely shared across leagues even within
  a tournament — cross-tournament cases are vanishingly rare in
  practice.
- `.bulk_create()` / raw `.update()` paths that bypass `clean()` are
  operator-owned escape hatches (see `SoccerStageConfig.save`
  docstring).

### Q2 — `Referee.notes` admin visibility: hide, don't read-only

`notes` is hidden entirely from non-host admin users via
`RefereeAdmin.get_fields`. It is NOT shown as read-only.

- Superusers always see it.
- Users with a `TournamentMembership(role=HOST)` for the referee's
  tournament see it on the change form.
- On the add form (where no `obj` exists), it is shown to users who
  are a host for ANY tournament — they plausibly are about to create
  a referee for that tournament.
- Editors (`role=EDITOR`) never see it. Anonymous staff never see it.

`notes` is also excluded from `list_display`, `search_fields`,
`list_filter`, and `readonly_fields`. It never appears anywhere other
than the change/add form for authorized users.

Rationale: spec §14 acceptance criterion requires notes to be "NOT
visible" to editors, not merely non-editable. Read-only would still
leak PII-adjacent content.

### Q3 — `position` is non-unique, nullable, `≥ 1`

`position` is a `PositiveIntegerField(null=True, blank=True,
validators=[MinValueValidator(1)])`. Ties are allowed; the admin
orders by `(position NULLS LAST, last_name, first_name, id)` so
unranked referees sort to the bottom and ties break deterministically
by name.

### Q4 — `RefereeAvailability` window bounds

- DB-level: `CheckConstraint` `ends_at > starts_at`.
- Python-level `clean()`: soft-reject windows that fall **entirely
  outside** `[tournament.start_date 00:00, tournament.end_date+1
  00:00)` in the tournament's timezone. Partially-overlapping windows
  pass.
- No minimum window size — the auto-placement algorithm (#26) will
  filter windows that can't fit any match duration.

## Models

### `Referee`

```python
tournament   FK(core.Tournament, related_name='referees', on_delete=CASCADE)
first_name   CharField(max_length=100)
last_name    CharField(max_length=100)
active       BooleanField(default=True)
position     PositiveIntegerField(null=True, blank=True,
                                  validators=[MinValueValidator(1)])
notes        TextField(blank=True, default="", max_length=1000,
                       help_text="Operational notes only. Do NOT store "
                                 "passport numbers, emergency contacts, "
                                 "or other sensitive personal data.")
created_at   DateTimeField(auto_now_add=True)

Meta.ordering = [F("position").asc(nulls_last=True),
                 "last_name", "first_name", "id"]
```

Cross-backend note: SQLite orders `NULL` first ascending by default and
PostgreSQL orders it last; `F("position").asc(nulls_last=True)` pins
nulls-last on both backends so unranked referees sort consistently to
the bottom.

`__str__` returns `f"{last_name}, {first_name}"`.

### `RefereeAvailability`

```python
referee     FK(Referee, related_name='availability', on_delete=CASCADE)
starts_at   DateTimeField
ends_at     DateTimeField
created_at  DateTimeField(auto_now_add=True)

constraints:
  CheckConstraint  ends_at > starts_at
                   name="soccer_refereeavail_ends_after_start"
indexes:
  (referee, starts_at)  name="soccer_refereeavail_ref_start_idx"
```

`clean()`:
- If `referee_id` is set, reject windows fully outside the
  tournament's `[start, end+1day)` range in tournament timezone.

Multiple windows per referee are allowed (spec comment: "multiple
windows per referee OK").

### `RefereeLeagueEligibility`

```python
referee     FK(Referee, related_name='league_eligibilities', on_delete=CASCADE)
league      FK(core.League, related_name='referee_eligibilities', on_delete=CASCADE)
created_at  DateTimeField(auto_now_add=True)

constraints:
  UniqueConstraint  (referee, league)
                    name="soccer_refereeleagueelig_ref_league_uniq"
```

`clean()`: `league.tournament_id == referee.tournament_id` or
`ValidationError`.

### `RefereeTeamConflict`

```python
referee     FK(Referee, related_name='conflicts', on_delete=CASCADE)
team        FK(core.Team, related_name='referee_conflicts', on_delete=CASCADE)
reason      TextField(blank=True, default="")
created_at  DateTimeField(auto_now_add=True)

constraints:
  UniqueConstraint  (referee, team)
                    name="soccer_refereeteamconflict_ref_team_uniq"
```

`clean()`: `team.league.tournament_id == referee.tournament_id` or
`ValidationError`.

## Admin

Four admin classes in `soccer/admin.py`:

### `RefereeAdmin`

```python
list_display          ("last_name", "first_name", "tournament",
                       "position", "active")
list_filter           ("tournament", "active")
list_select_related   ("tournament",)
search_fields         ("last_name", "first_name")  # NOT notes
autocomplete_fields   ("tournament",)
readonly_fields       ("created_at",)
ordering              (F("position").asc(nulls_last=True),
                       "last_name", "first_name", "id")
```

`get_fields(request, obj)` hides `notes` unless the user is a
superuser or a host (see Q2).

### `RefereeAvailabilityAdmin`, `RefereeLeagueEligibilityAdmin`, `RefereeTeamConflictAdmin`

Straight listings — `list_display`, `list_select_related`,
`search_fields` on referee name + tournament, `autocomplete_fields`
on the FKs, `readonly_fields=("created_at",)`.

## Factories

Four factories in `soccer/tests/factories.py`. Each builds a valid
default row:

- `RefereeFactory` — tournament via `SubFactory(TournamentFactory)`;
  first/last names sequence-generated.
- `RefereeAvailabilityFactory` — window starts at `09:00` UTC on the
  referee's tournament `start_date`, duration 3h.
- `RefereeLeagueEligibilityFactory` — creates a new `LeagueFactory`
  pinned to the referee's tournament so the cross-tournament
  invariant is satisfied by default.
- `RefereeTeamConflictFactory` — creates a `TeamFactory` whose league
  is pinned to the referee's tournament.

## Migration

Single migration `soccer/migrations/XXXX_referee_models.py` adds the
four tables, their constraints, and the index on
`RefereeAvailability(referee, starts_at)`. No data migration.

## Tests

### `soccer/tests/test_referee_models.py` (new)

- `Referee`: create, `__str__`, `full_clean()` on oversized `notes`
  (>1000 chars), `position < 1` rejection, ordering with a mix of
  null and non-null positions.
- `RefereeAvailability`: create, `ends_at <= starts_at` rejected both
  at `full_clean()` and at DB level (`IntegrityError`). Window fully
  before tournament start → `ValidationError`; window fully after
  end → `ValidationError`; window partially overlapping → passes.
- `RefereeLeagueEligibility`: create, duplicate `(referee, league)` →
  `IntegrityError`, league in different tournament →
  `ValidationError`.
- `RefereeTeamConflict`: create, duplicate → `IntegrityError`, team
  in different tournament → `ValidationError`, `reason` optional.

### `soccer/tests/test_admin.py` (additions)

- `RefereeAdmin.get_fields` hides `notes` for an editor user on the
  change form.
- Shows `notes` for a superuser.
- Shows `notes` for a user with a host membership in the referee's
  tournament.
- Editor in tournament A viewing a referee in tournament B does NOT
  see `notes` even if they happen to be host of A.

## Risks / non-risks

- **No DB-level cross-tournament protection.** Accepted (Q1). The
  same risk already exists for `Match` FK invariants; the mitigation
  is the same — bulk paths are operator-owned.
- **`get_fields` admin gate bypassed by a custom ModelForm.** Not a
  real risk: admin is Host/superuser surface in Phase 1 (per memory:
  editors are scorekeepers and don't hit admin for referees).
- **Multiple availability windows without overlap check.** Spec calls
  this out as acceptable ("multiple windows per referee OK"). Actual
  overlap resolution is the auto-placement algorithm's job (#26).

## Follow-ups (not this issue)

- #18: `MatchReferee` through-model and assignment validation.
- #26: Auto-placement using availability + eligibility + conflicts.
- #43: Referee CSV/JSON bulk import.
