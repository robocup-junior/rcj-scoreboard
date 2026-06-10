# Soccer Robot Inspection — Design

**Date:** 2026-06-10
**Status:** Approved for planning
**Scope:** Soccer only. Lives inside the existing `soccer` app.

## 1. Problem & Goals

RoboCupJunior Soccer rules require every robot to be **inspected and
certified every day before its first game** (rule 6.2.4), and the measured
values differ by league (rule 6.2.1). Today the system has no concept of a
robot, no inspection records, no robot photos, and no hardware/MAC tracking
— `core.Team` is the smallest unit.

This feature adds, for Soccer:

1. A **daily inspection record per robot**, capturing all the values
   measured for that robot's league (size, weight, ball-zone, voltage,
   plus pass/fail checks), with an overall result and notes.
2. A **photo gallery per robot** (multiple photos, mobile-camera capture).
3. A **MAC-address module registry**: track communication modules by MAC
   and assign each to a specific robot.

Inspection status is **surfaced as a soft warning** on matches/schedules
when a scheduled robot hasn't passed that day — it does **not** hard-block
result entry.

### Non-goals

- **Entry leagues are out of scope.** Only Vision and Infrared leagues are
  inspectable. Entry leagues simply never get an inspection profile.
- No hard gating of matches/lineups on inspection status.
- No configurable/host-defined criteria — templates are built-in (below).

## 2. Key design discovery: leagues have no machine-readable type

`core.League` (core/models.py:287) has only `name`, `abbrev`, `order` — no
category/sport field. A league's sport is inferred from its stages
(`Stage.league_app == "soccer"`, core/models.py:343); the league name
("Infrared") and abbrev ("IR", "VIS") are host-typed free text and cannot
reliably select a template.

**Resolution:** a per-league **inspection profile** that a Host sets up. It
(a) marks a soccer league as inspectable, (b) selects the built-in template
via an explicit `category`, and (c) declares robots-per-team. Only leagues
with a profile participate in inspection — this is also how "Soccer only"
is enforced.

## 3. Architecture

Everything lives in the `soccer` app, following the existing convention of
dedicated modules (cf. `core/team_import_views.py`):

- Models → added to `soccer/models.py`
- Built-in criteria → `soccer/inspection_criteria.py` (plain Python)
- Views → `soccer/inspection_views.py`
- Forms → `soccer/inspection_forms.py`
- URLs → added to the soccer URL conf
- Tests → `soccer/tests/`

Because it's in-app, the match-flag is a local function call — no cross-app
import.

## 4. Data model (`soccer/models.py`)

### `LeagueInspectionProfile`
Per-league config, **Host-managed**.
- `league` → `OneToOneField(core.League)`
- `category` → `TextChoices`: `VISION`, `INFRARED` (drives the template)
- `robots_per_team` → `PositiveSmallIntegerField` (default 2; editable)
- `created_at`

### `Robot`
Auto-created per team from `robots_per_team`.
- `team` → `FK(core.Team)`
- `number` → `PositiveSmallIntegerField` (1-based within team)
- `name` → optional label, blank
- `created_at`
- `unique_together(team, number)`
- **Lazy creation:** `ensure_robots(team)` runs `get_or_create` for
  `1..robots_per_team` when a team's inspection page is first opened.
  Raising the profile count adds robots; lowering it **never deletes
  anything** — surplus robots simply remain (surfaced as "extra").

### `Module`
MAC registry, **tournament-scoped**.
- `tournament` → `FK(core.Tournament)`
- `mac_address` → `CharField`, normalized (uppercase, colon-separated),
  validated against a MAC regex
- `label` → blank
- `module_type` → `CharField`, default `"comm"`
- `robot` → `FK(Robot, null=True, on_delete=SET_NULL)` — a module sits on
  ≤1 robot; a robot may hold several modules (reverse FK)
- `created_at`, `updated_at`
- **Unique:** MAC per tournament (`UniqueConstraint(tournament,
  Upper(mac_address))`).

### `Inspection`
One daily record per robot.
- `robot` → `FK(Robot, related_name="inspections")`
- `inspection_date` → `DateField`, set to "today" in the tournament
  timezone
- `result` → `TextChoices`: `PASS`, `FAIL`, `CONDITIONAL` (CONDITIONAL =
  cleared with a minor caveat; counts as OK for the match flag, §8)
- `inspected_by` → `FK(User, null=True, on_delete=SET_NULL)`
- `notes` → `TextField`, blank
- `created_at`, `updated_at`
- `unique_together(robot, inspection_date)` — re-inspection on the same day
  edits the same record (latest wins; auditlog keeps the edit history).
- **Today-only:** records can be created/edited **only for the current
  tournament day** (in tournament tz). Earlier days are read-only — no
  backfill or after-midnight correction. Random re-checks during the day
  edit the same day's record.

### `InspectionMeasurement`
One row per criterion of an inspection.
- `inspection` → `FK(Inspection, related_name="measurements")`
- `criterion_key` → `CharField` (matches a key in the built-in template)
- `value_number` → `DecimalField(null=True)` (numeric criteria)
- `value_bool` → `BooleanField(null=True)` (pass/fail criteria)
- `value_text` → `CharField(blank=True)` (rarely used; reserved)
- `passed` → `BooleanField(null=True)` — auto-computed against the
  criterion's limit; inspector may override
- `unique_together(inspection, criterion_key)`

### `RobotPhoto`
The gallery.
- `robot` → `FK(Robot, related_name="photos")`
- `image` → `ImageField(upload_to="robots/<tournament>/<team>/")`
- `caption` → blank
- `inspection` → `FK(Inspection, null=True, on_delete=SET_NULL)` — optional
  tag to that day's inspection
- `uploaded_by` → `FK(User, null=True)`
- `created_at`

All models registered with django-auditlog at the bottom of `models.py`,
matching existing convention.

## 5. Built-in criteria templates (`soccer/inspection_criteria.py`)

A dict keyed by `category` → ordered list of a `Criterion` dataclass:
`key, label, kind (NUMBER|BOOL), unit, limit, comparator (LE for max),
expected (for BOOL: the passing value)`.

Derived from the rules (6.1.x / 6.2.1):

**Shared (both categories):**
- `voltage_v` — NUMBER, ≤ 48.0 V
- `top_marker` — BOOL, present (rule 3.5)
- `handle` — BOOL, present (rule 3.4)
- `kicker_compliant` — BOOL (rule 6.2.3 / Appendix A)
- `colors_ok` — BOOL (not orange/yellow/blue; interfering lights covered;
  rule 3.1)

**Vision** (rule 6.2.1):
- `diameter_cm` — NUMBER, ≤ 18.0
- `height_cm` — NUMBER, ≤ 18.0
- `ball_zone_cm` — NUMBER, ≤ 1.5
- (no weight limit)

**Infrared** (rule 6.2.1):
- `diameter_cm` — NUMBER, ≤ 22.0
- `height_cm` — NUMBER, ≤ 22.0
- `weight_g` — NUMBER, ≤ 1500
- `ball_zone_cm` — NUMBER, ≤ 1.5
- `no_ir_emission` — BOOL (rule 6.2.2: no ToF/LiDAR/IR emitters)

On save, each measurement's `passed` is computed (NUMBER: value vs limit
via comparator; BOOL: value == expected). Overall `result` is suggested —
all pass → `PASS`, any fail → `FAIL` — and the inspector may override to
`CONDITIONAL`.

## 6. Views, URLs, permissions

Class-based views + existing mixins (`core/mixins.py`,
`core/scopes.py`). All querysets filtered tournament → league → team to
prevent cross-tournament leakage; visibility → auth → authorization order.

| View | URL | Permission |
|---|---|---|
| League inspection dashboard (teams→robots, today's status badges; prior days viewable read-only via `?date=`) | `/t/<slug>/<abbrev>/inspection/` | `EditorRequiredMixin` |
| Robot inspection page (today's criteria form + photo upload + module assignment, one screen) | `/t/<slug>/<abbrev>/inspection/<team_pk>/<robot_no>/` | `EditorRequiredMixin` |
| Module registry (list / create / assign / unassign) | `/t/<slug>/inspection/modules/` | `EditorRequiredMixin` |
| Photo upload / delete | endpoints under the robot page | `EditorRequiredMixin` |
| Profile setup (category + robots_per_team) | under league config | `HostRequiredMixin` |

**Role rationale:** recording inspections, photos, and module data is
operational scorekeeper work → **Host + Editor** (`EditorRequiredMixin`).
The profile is tournament *config* → **Host only** (`HostRequiredMixin`),
consistent with the Phase-1 rule that all core config CRUD is Host-only.
Module CRUD is **Editor-allowed** because MACs are entered at the
inspection table, not during tournament setup.

## 7. Photos / media infrastructure

ImageField support does not exist yet. Required setup:
- Add **Pillow** dependency (uv).
- Configure `MEDIA_ROOT` / `MEDIA_URL` in settings.
- Serve media in **dev** via `static()` in the root URL conf. WhiteNoise is
  static-only — **prod media serving needs a real backend/route**; flagged
  as an infra note (out of scope for the feature code, but called out).
- Mobile capture via `<input type="file" accept="image/*"
  capture="environment">`.
- **Photos are optional** — an inspection saves with zero photos; they
  never block recording a result.

## 8. Match flag (soft warning)

A read-only helper `team_inspection_status(team, date) -> {ok | missing |
failed}`: for the team's robots, does each have an `Inspection` for that
date with `result in {PASS, CONDITIONAL}`? (`PASS` and `CONDITIONAL` both
count as OK; `FAIL` or no record → not OK.) Called from soccer match &
schedule views to render a warning badge when a scheduled match's date has
a robot that isn't OK. No hard block. Unscheduled matches (no date) are
skipped. The match's date is derived from its scheduled time in the
tournament timezone.

## 9. Testing (pytest + factory-boy, `soccer/tests/`)

Factories for `LeagueInspectionProfile`, `Robot`, `Module`, `Inspection`.
Coverage:
- `ensure_robots` creates exactly `robots_per_team`; raising count adds,
  lowering never deletes robots with data.
- Template selection per category (Vision vs Infrared field sets).
- Per-criterion `passed` computation (numeric limit + bool expected) and
  overall `result` suggestion.
- MAC normalization + per-tournament uniqueness (and cross-tournament
  reuse allowed).
- One-inspection-per-robot-per-day constraint; re-inspection edits in
  place.
- Today-only enforcement: recording/editing a non-current tournament day
  is rejected; prior days are read-only.
- Lowering `robots_per_team` deletes nothing (surplus robots remain).
- Photos optional: an inspection (including PASS) saves with zero photos.
- `team_inspection_status`: `PASS` and `CONDITIONAL` → ok; `FAIL` and
  missing record → not ok.
- Permission enforcement: editor can record, anon cannot, editor cannot
  edit the profile (host-only).

## 10. Suggested implementation phases (for the plan)

1. Models + `LeagueInspectionProfile` + `ensure_robots` + admin/auditlog +
   migrations.
2. Built-in criteria + inspection recording form/views (no photos/modules).
3. Photo gallery + media infra (Pillow, MEDIA_*).
4. Module registry + robot assignment.
5. Match-flag helper + badge wiring in soccer match/schedule views.
