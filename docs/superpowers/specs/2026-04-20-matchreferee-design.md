# MatchReferee through-model + assignment validation — design

**Issue:** [#18](../../../../issues/18)
**Date:** 2026-04-20
**Status:** implemented; hardened across two codex-exec review rounds

## Summary

Adds the `MatchReferee` through-model (spec §5.2) that binds
`Referee` to `Match` with a role enum and wires `Match.referees` as
a `ManyToManyField` with `through=MatchReferee`. Assignment-time
validation enforces the four constraints pinned by the acceptance
criteria — availability covers the match, league eligibility, no
team conflicts — plus three guards that follow from the surrounding
referee model family.

The auto-placement algorithm (#26) will consume the same `clean()`
logic when it bulk-creates `MatchReferee` rows after setting
`scheduled_start` and `venue`.

## Scope

### In scope

- `MatchReferee` model in `soccer/models.py`.
- Migration `0010_matchreferee.py` that creates the through table
  AND rewrites `Match.referees` to M2M-through.
- `MatchReferee.clean()` + `save()` with the seven validation
  branches below.
- `MatchRefereeAdmin` (changelist) + `MatchRefereeInline`
  (TabularInline on `MatchAdmin`).
- `MatchRefereeFactory` that wires a passing row by default.
- Tests covering every validation branch (pass + fail) and the M2M
  wiring.

### Out of scope (tracked elsewhere)

- Auto-placement algorithm itself — #26.
- Per-referee schedule views / conflict reports for organizers —
  Phase 2.
- `LeagueScheduleOverrides` / `ScheduleTemplate` models that supply
  the effective-duration fallback chain — separate issues.

## Resolved design decisions

### D1 — Cross-tournament invariant added as a seventh guard

Referee and match must belong to the same tournament:
`match.stage.league.tournament_id == referee.tournament_id`.

Rationale: the spec's acceptance list does not pin this, but every
sibling model (`RefereeLeagueEligibility`, `RefereeTeamConflict`)
enforces an analogous cross-tournament guard in `clean()`, and the
`Referee.tournament` FK is the natural scope. Adding it here prevents
a trivially malformed row that the eligibility check would only catch
indirectly.

### D2 — Effective duration for availability-coverage check

`RefereeAvailability` windows cover
`[scheduled_start, scheduled_start + effective_duration)` where:

```python
effective_duration = match.duration or datetime.timedelta(minutes=25)
```

The 25-minute default matches `ScheduleTemplate.default_match_duration`
from spec §5.2. The proper fallback chain (match override →
`LeagueScheduleOverrides.match_duration` →
`ScheduleTemplate.default_match_duration`) is out of scope — those
models don't exist yet. A `# TODO` marker will flag the call site so
it is rewired when those issues land.

Coverage semantics: half-open interval. Window
`starts_at <= scheduled_start` AND `ends_at >= scheduled_start + effective_duration`.
A window that ends *exactly* at match end counts as covering.

### D3 — Reject assignment when `scheduled_start is None`

The auto-placement flow (#26, spec §9.4) always sets
`scheduled_start` before creating `MatchReferee`. Manual admin
assignments should honour the same ordering — there is no coherent
availability check without a time-in-hand, and silently passing
validation is the worse failure mode.

Error message: `"Match must be scheduled (scheduled_start set) before a referee can be assigned."`

### D4 — Reject assignment on bye matches

`is_bye=True` matches are auto-completed 10:0 with no on-field play.
Assigning a referee is nonsensical. Reject in `clean()` rather than
letting it silently succeed.

Error message: `"Cannot assign a referee to a bye match."`

### D5 — Admin: changelist + inline on `MatchAdmin`

Register `MatchRefereeAdmin` as a top-level changelist AND attach a
`MatchRefereeInline(TabularInline)` to `MatchAdmin`. Rationale:

- Changelist surface matches the pattern used by every other
  referee-family model (`RefereeAvailabilityAdmin`, etc.) and is
  needed for autocomplete + bulk filtering.
- The inline is the ergonomic path for hosts assigning referees
  while editing a match.

No visibility gating on any field — `MatchReferee` has no PII-adjacent
fields (unlike `Referee.notes` and `RefereeTeamConflict.reason`).

## Model shape

```python
class MatchReferee(models.Model):
    class Role(models.TextChoices):
        MAIN = "main", "Main"
        ASSISTANT = "assistant", "Assistant"
        RESERVE = "reserve", "Reserve"

    match = models.ForeignKey(Match, on_delete=models.CASCADE, related_name="match_referees")
    referee = models.ForeignKey(Referee, on_delete=models.PROTECT, related_name="match_assignments")
    role = models.CharField(max_length=16, choices=Role.choices, default=Role.MAIN)
    assigned_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["match", "role", "referee_id"]
        constraints = [
            models.UniqueConstraint(fields=["match", "referee"], name="soccer_matchreferee_match_ref_uniq"),
        ]
```

- `Match.referees` is rewritten to
  `models.ManyToManyField(Referee, through="MatchReferee", related_name="matches")`.
- `match.on_delete=CASCADE`: deleting a match drops its assignments.
- `referee.on_delete=PROTECT`: deleting a referee with live
  assignments is refused — matches `Match.home_team`/`away_team` posture.

## Validation branches (all in `clean()`)

| # | Branch | Error field | Message (abridged) |
|---|---|---|---|
| 1 | Match `scheduled_start` is null | `match` | "Match must be scheduled..." |
| 2 | Match `is_bye=True` | `match` | "Cannot assign a referee to a bye match." |
| 3 | Referee tournament ≠ match tournament | `referee` | "Referee and match must belong to the same tournament." |
| 4 | No `RefereeAvailability` covering `[start, start+eff_dur)` | `referee` | "Referee has no availability window covering this match." |
| 5 | No `RefereeLeagueEligibility` for `match.stage.league` | `referee` | "Referee is not eligible to officiate this league." |
| 6 | `RefereeTeamConflict(referee, home_team)` exists | `referee` | "Referee has a conflict with the home team." |
| 7 | `RefereeTeamConflict(referee, away_team)` exists | `referee` | "Referee has a conflict with the away team." |

`save()` calls the same validation path (matches `Match` / the
referee-family pattern). Uniqueness on `(match, referee)` is
DB-enforced.

## Test matrix

For each numbered branch above: one **pass** path + one **fail**
path. Plus:

- `MatchRefereeFactory` produces a row that passes `full_clean()`.
- `Match.referees.add(ref, through_defaults={"role": ...})` round-trips.
- `role` defaults to `main`.
- `assigned_at` is set on insert (`auto_now_add`).
- Deleting a match cascades; deleting a referee with assignments is
  refused (ProtectedError).
- Duplicate `(match, referee)` raises `IntegrityError`.

## Migration plan

Single migration `0010_matchreferee`:

1. `CreateModel` for `MatchReferee`.
2. `AddField` / `AlterField` on `Match` to wire `referees` M2M with
   `through="soccer.MatchReferee"`.

`makemigrations` generates the correct ordering automatically; this
is documentation of expected shape, not a hand-edited migration.

Migration `0011_matchreferee_ordering` follows as a post-review fix —
drops `role` from `Meta.ordering` (alphabetical was misleading).

## Post-implementation hardening (codex-exec rounds 1 + 2)

Two rounds of independent codex-exec review surfaced the following
gaps, each closed in a logically separated commit:

**Round 1 — correctness** (`7474713`, `0bd6dfb`):

- `MatchReferee.clean` now rejects naive `match.scheduled_start`
  (mirrors the guard on `RefereeAvailability.clean`).
- `Referee.active=False` is now honoured as an assignment-level reject
  — the flag is no longer decorative.
- Effective-duration fallback uses `match.duration is None` instead of
  truthiness; `timedelta(0)` no longer silently promotes to 25 minutes.
- Team-conflict reporting names both sides (home AND away) when the
  referee clashes with both, avoiding a second form round-trip.
- `MatchReferee.save` raises `ValidationError` for partial FKs instead
  of falling through to an opaque `IntegrityError`.
- `Match._record_bye_errors` blocks flipping `is_bye=True` while
  `match_referees` exist — closes the asymmetric gap where
  `MatchReferee.clean` refuses insertion on byes but nothing prevented
  orphaning existing rows by flipping the match later.

**Round 2 — maintainability** (`9383406`, `eb240a7`, `c6cc297`):

- Failure tests now assert the expected message fragment (not just the
  `error_dict` key) so drift or the wrong branch firing is caught.
- `test_match_referees_m2m_round_trip` exercises the real Django API
  path (`match.referees.add(ref, through_defaults=...)`) rather than
  factory-driven through-row creation.
- `MatchRefereeFactory.referee` and the `_wire_passing_deps` helper
  got the same `duration is None` treatment as `clean()`.
- `MatchReferee.Meta.ordering` drops `role` (alphabetical was actively
  misleading; rendering layer handles role order when needed).
