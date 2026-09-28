# rcj-scoreboard v1 — design

**Status:** draft, awaiting review
**Date:** 2026-04-15
**Owner:** @mrshu

> **Implementation deviations (as of 2026-07):** this is a historical
> design document; the text below is preserved as written. The biggest
> drift is the frontend: the shipped app uses **no HTMX and no
> Alpine.js** (`django-htmx` was never added, and HTMX polling for
> live pages was explicitly deferred). The real stack is
> server-rendered Django templates with Bootstrap 5.3 utility classes,
> SortableJS for drag reordering, and small vanilla-JS helpers — see
> `templates/base.html` and `docs/DESIGN.md`. Read the HTMX/Alpine
> mentions in §2, §3, §4, §9, §13, and §14 with that in mind.

---

## 1. Overview

`rcj-scoreboard` is a Django web application for running RoboCupJunior competitions. v1 scope is **on-the-day tournament operations for RCJ Soccer**: registered teams arrive, the organizer manages the stage structure, fixtures are drawn, matches get played, results are entered, and standings are published.

The app is designed to extend to other RCJ leagues (Rescue Line / Maze / Sim, OnStage) in later versions by adding new per-league Django apps alongside `soccer/`, without changing `core/`.

v1 is also explicitly **not** a replacement for sibling tools in the RCJ ecosystem. `rcj-slot-manager` (team qualification / Cvent integration), `rcj-volunteer-manager` (volunteers / accreditation), `rcj-access-manager` (membership YAML + auth), and `robocup-awards-manager` (awards ceremonies) all remain authoritative in their domains. `rcj-scoreboard` is standalone for v1 — integration comes later.

## 2. Scope

### In scope for v1

- RCJ **Soccer** tournament ops: configure leagues, stages, teams, referees, venues; generate fixtures; schedule matches; enter results; compute standings; publish.
- Three tournament format types: Round Robin, Swiss, Single Elimination — composable into multi-stage Leagues.
- Full Referee model (availability, eligibility, conflicts) with auto-placement support.
- Magic-link email authentication.
- Region-first tenancy (site admin provisions Regions; Region admins create Tournaments).
- Per-tournament public/private toggle.
- Versioned REST API (`/api/v1/`) designed for the Android ref app and other integrations.
- HTMX + Bootstrap 5 + Alpine frontend, matching RCJ house style.
- Print-friendly CSS (no server-side PDF).

### Out of scope for v1

See [Section 16](#16-out-of-scope-for-v1) for the full list.

## 3. Decisions summary

| Area | Choice | Notes |
|---|---|---|
| Primary workflow | On-the-day tournament ops | Option "A" in Q1 |
| Leagues supported | Soccer only | Rescue, OnStage later as sibling apps |
| Match data entry | Post-whistle form + REST API | No live clock / in-match scoring |
| Format model | `League → ordered Stages → type ∈ {round_robin, swiss, single_elim}` | Hardcoded Stage types, no user-editable "Mode" templates |
| Tenancy | Region first-class, admin-provisioned | Site admin → Region admin → Tournament host → Tournament editor |
| Auth | Magic-link email only (`django-sesame`) | No passwords, no social login in v1 |
| Public visibility | Per-tournament `is_public` toggle | Binary: public tournament = all reads open; private = everything login-only |
| Match model | `goals`, `points` (override-able), `status ∈ {scheduled, completed, forfeited, cancelled}` | No halftime, no in-progress state |
| Referees | Full CatiGoal-style model (availability, league eligibility, team conflicts) | Enforced on assignment; auto-placement respects |
| Scheduling UI | Slot-grid auto-placement + form-based edits | Drag-drop grid deferred to v2 |
| Real-time | HTMX polling (~30s) | No WebSockets / Channels |
| PDFs | Browser print-to-PDF via `@media print` CSS | No WeasyPrint |
| Ecosystem integration | Standalone for v1, API-ready | No federation with `rcj-access-manager` / `rcj-slot-manager` |
| Team fields | `name`, `country`, `seed`, `start_number` + optional `mentor_*`, `members` | No logo, school, robot details in v1 |
| Points scheme | Per-tournament `points_win/draw/loss` (defaults 3/1/0) | Tiebreakers hardcoded |
| Standings tiebreakers | Points → Goal Difference → H2H Points → H2H Goal Difference | RCJ Soccer Sim spec; no "Goals For" |
| Byes (Swiss) | Counted as a win. `tournament.points_win` points, goals `10:0` | At most one bye per team per Swiss series |
| Architecture | `core/` + `soccer/` + `public/` Django apps. API lives in domain apps (e.g. `soccer/api.py`) mounted under `/api/v1/` | No separate `api/` app |

## 4. Architecture

### 4.1 Project structure

```
rcj_scoreboard/                    # Django project
├── rcj_scoreboard/
│   ├── settings.py
│   ├── urls.py             # mounts /, /api/v1/, /admin/, /accounts/
│   └── ...
├── core/
│   ├── models.py           # User, Region, RegionAdmin, Tournament,
│   │                       # TournamentMembership, League, Stage, Team, Venue
│   ├── scopes.py           # single source of truth for permission querysets
│   ├── admin.py
│   ├── views.py            # tournament dashboard, league/stage/team CRUD
│   ├── urls.py
│   └── tests/
├── soccer/
│   ├── models.py           # SoccerStageConfig, Match, Referee (+ availability,
│   │                       # eligibility, conflicts), MatchReferee, ScheduleTemplate,
│   │                       # VenueAvailability
│   ├── fixtures.py         # RR / Swiss / SE generators
│   ├── standings.py        # standings computation + tiebreakers
│   ├── scheduling.py       # auto-placement algorithm
│   ├── admin.py
│   ├── views.py            # HTMX views for match entry, schedule, standings
│   ├── api.py              # DRF serializers + viewsets
│   ├── urls.py             # HTML routes
│   ├── urls_api.py         # /api/v1/ routes
│   └── tests/
├── public/
│   ├── views.py            # read-only public tournament views
│   ├── templates/
│   └── urls.py
├── templates/              # shared Bootstrap layout, print CSS
├── static/
├── pyproject.toml          # Poetry
├── Dockerfile
├── docker-compose.yml
└── docker-compose.prod.yml
```

Dependencies flow one way: `public → core`, `soccer → core`. `core` imports nothing from the others.

### 4.2 Third-party dependencies

Core:

- Django 5.0+
- PostgreSQL 16 (prod), SQLite (local dev)
- `django-sesame` — magic-link auth
- `django-auditlog` — change tracking
- `django-bootstrap5` — form rendering
- `django-htmx` — HTMX integration helpers
- `djangorestframework` + `drf-spectacular` — REST API + OpenAPI schema
- `whitenoise` — static files
- `gunicorn` + `uvicorn`
- `django-environ` — env-based config
- `python-json-logger` — structured logs

Dev:

- `pytest-django`, `pytest-xdist`, `pytest-testmon`, `pytest-env`
- `factory-boy`
- `ruff` (lint + format)
- `mypy` + `django-stubs` (type checking — best-effort, not blocking)

## 5. Data model

### 5.1 `core/` app

```
User (extends AbstractUser, USERNAME_FIELD='email')
  email           unique, required
  first_name
  last_name
  is_active
  date_joined
  external_ref    JSONField, default={}   # future ecosystem sync placeholder:
                                          #   {"access_manager_member_id": "...",
                                          #    "github_login": "..."}

Region
  name            unique
  slug            unique
  country_codes   ArrayField[str]  # ISO-3166-1 alpha-2, for display
  created_at

RegionAdmin                        # M2M through-model
  user            FK(User)
  region          FK(Region)
  granted_at
  unique(user, region)

Tournament
  name
  slug            unique           # public URL: /t/<slug>/  (see reserved-slug note below)
  region          FK(Region)
  start_date      date
  end_date        date
  timezone        CharField        # IANA tz name
  is_public       bool, default False  # opt-in to public exposure, not opt-out
  description     text
  points_win      int, default 3
  points_draw     int, default 1
  points_loss     int, default 0
  has_third_place_match bool, default True      # Single-elim stages: bronze match yes/no
  is_archived     bool, default False           # post-event read-only state
  archived_at     datetime?
  external_ref    JSONField, default={}         # placeholder for future ecosystem sync
                                                # e.g. {"slot_manager_tournament_id": 123}
  created_at, updated_at

# URL placement: tournament URLs are mounted under /t/<slug>/ (NOT the site root).
# This reserves /admin/, /api/, /accounts/, /healthz/, /metrics/, /static/, /media/
# for site chrome without needing a reserved-slug list. All public tournament
# URLs in the spec that read /<slug>/ should be read as /t/<slug>/.

TournamentMembership               # M2M through-model
  user            FK(User)
  tournament      FK(Tournament)
  role            enum {host, editor}
  created_at
  unique(user, tournament)

League
  tournament      FK(Tournament, related_name='leagues')
  name                             # "2vs2 LW"
  abbrev                           # "LW" — used in match codes
  order           int
  unique(tournament, abbrev)
  unique(tournament, name)

Stage
  league          FK(League, related_name='stages')
  name                             # "Round 1", "Semi-Finals"
  order           int
  league_app      CharField        # 'soccer' | future: 'rescue' | 'onstage'
                                   # declares which per-league app owns this stage's config
  stage_type      CharField        # free-form string; meaning is interpreted by league_app
                                   # soccer: {round_robin, swiss, single_elim}
                                   # rescue (future): {heats, finals}
                                   # onstage (future): {performance, interview}
  status          enum {draft, open, complete}, default draft
  created_at
  unique(league, order)
  index(league_app, stage_type)

# core never imports from per-league apps. The league_app column lets core
# list stages and route UI to the correct per-league config view without
# importing any of those apps. Stage.stage_type is a string (not enum) on
# purpose: the core migration doesn't churn when a new league adds a new type.

Team
  league          FK(League, related_name='teams')
  name
  country         CharField(2)     # ISO-3166-1 alpha-2
  seed            int?
  start_number    int?
  mentor_name     str?             # MEMBER-ONLY (not exposed in public serializers/templates)
  mentor_email    str?             # MEMBER-ONLY — guardian PII of a minor; never public
  members         text?            # MEMBER-ONLY — may contain minor names
  external_ref    JSONField, default={}   # future ecosystem sync:
                                          #   {"slot_manager_team_id": 456,
                                          #    "robocup_global_team_id": "2026-JP-SOC-007"}
                                          # Kept as JSON rather than separate columns to
                                          # avoid schema churn as new external systems
                                          # appear.
  created_at
  unique(league, name)
  unique(league, start_number) when not null

# Public vs member-only field exposure (enforced in Team's PublicSerializer
# and in public HTML templates):
#   Public fields:      name, country, seed, start_number
#   Member-only fields: mentor_name, mentor_email, members

Venue
  tournament      FK(Tournament, related_name='venues')
  name                             # "Field 01"
  short_name                       # "F1", "S-1"
  leagues         M2M(League)      # empty = any league; otherwise restrict
  unique(tournament, name)

StageEntry                         # frozen stage participation — SSOT for standings/fixtures
  stage           FK(Stage, related_name='entries')
  team            FK(Team)
  group           int?             # 1, 2, ... for multi-group round_robin; null otherwise
  seed            int?             # seed within stage; assigned at fixture generation or manually
  status          enum {active, withdrawn, advanced, eliminated}, default active
  entered_at      datetime
  frozen_at       datetime?        # set when fixtures first generated; edits then restricted
  unique(stage, team)
  index(stage, group)
```

**Why `StageEntry` exists:** stage membership must be *decoupled from* `League.teams`. Adding/removing teams in the league mid-tournament (registration error, late arrival, withdrawal) must not retroactively corrupt a previously-played Stage's fixtures or standings. `StageEntry` is the SSOT for "who participates in this stage."

Rules:
- Fixture generation and standings read participants from `StageEntry` (filtered `status=active`), never from `League.teams` directly.
- On first fixture generation, `StageEntry.frozen_at` is set. After that, adding/removing entries requires an explicit "unfreeze" action (logged).
- Deleting a `Team` is blocked while any `StageEntry` or `Match` references it (PROTECT on delete). Instead, mark `StageEntry.status = withdrawn` and leave existing matches intact (withdrawal semantics below).
- `status=withdrawn` means the team no longer plays future matches in this stage. Already-completed matches keep their results. Scheduled matches involving a withdrawn team are converted to forfeits (winner: the opposing team, `points_win` points, goals `0:0`) or cancelled per host choice.

### 5.2 `soccer/` app

```
SoccerStageConfig
  stage               OneToOne(core.Stage, related_name='soccer_config')
  rr_legs             int?       # stage_type='round_robin' only (1 or 2)
  swiss_rounds        int?       # stage_type='swiss' only (total rounds intended)
  se_bracket_size     int?       # stage_type='single_elim' only (power of 2)
  seed_source_stage   FK(core.Stage, null, related_name='seeds_for')
  num_qualifiers      int?       # top N advance to next stage (display as "qualified")
  auto_seeded_at      datetime?

Match
  stage               FK(core.Stage, related_name='matches')
  group               int?       # for multi-group round_robin (1, 2, ...)
  code                CharField  # "LW#1:01" — unique per tournament
  sequence            int        # ordering within stage
  home_team           FK(core.Team, null)
  away_team           FK(core.Team, null)
  home_placeholder    str        # "Winner of QF1" when home_team null
  away_placeholder    str
  home_goals          int?
  away_goals          int?
  home_points         int?       # auto-computed unless explicitly set
  away_points         int?
  status              enum {scheduled, completed, forfeited, cancelled, withdrawn_forfeit}
  is_bye              bool, default False
  scheduled_start     datetime?
  duration            duration   # default from ScheduleTemplate
  venue               FK(core.Venue, null)
  referees            M2M(Referee, through=MatchReferee)
  comment             text
  reported_by         FK(User, null)
  reported_at         datetime?
  version             int, default 0   # optimistic-lock counter (bumped on each save)
  created_at, updated_at
  # auditlog-tracked

# State machine for Match.status (enforced in Match.save() + API):
#
#   scheduled ──► completed          (requires home_goals + away_goals set; valid for any stage_type)
#   scheduled ──► forfeited          (requires explicit home_points + away_points; goals typically 0:0)
#   scheduled ──► withdrawn_forfeit  (automatic: one team's StageEntry became withdrawn)
#   scheduled ──► cancelled          (terminal; no scores recorded)
#   completed ──► scheduled          BLOCKED; host must use "reopen match" (audit-logged)
#   completed ──► completed          (amend result — same status, new scores)
#   forfeited ──► completed          BLOCKED; host must "reopen" first
#   cancelled ──► any                BLOCKED; cancelled is terminal
#
# Invariants:
# - status=scheduled     → home_goals=null, away_goals=null, home_points=null, away_points=null
# - status=completed     → home_goals>=0, away_goals>=0 both set; points auto-computed if null
# - status=forfeited     → home_points + away_points explicitly set (one = points_win, other = 0)
# - status=cancelled     → goals and points all null
# - status=withdrawn_forfeit → goals 0:0, points (points_win : 0) for non-withdrawn side
# - is_bye=True          → status=completed, goals 10:0, points=(points_win:0), home_team set, away_team null
# - Completed/forfeited/withdrawn_forfeit → reported_by + reported_at MUST be set

MatchReferee
  match               FK(Match)
  referee             FK(Referee)
  role                enum {main, assistant, reserve}, default main
  assigned_at
  unique(match, referee)

Referee
  tournament          FK(core.Tournament, related_name='referees')
  first_name
  last_name
  active              bool, default True
  position            int?                         # seniority ranking (display)
  notes               text                         # HOST-ONLY visibility (was 'comments')
  created_at

# The referee.notes field:
# - Visible only to Tournament hosts + Region admins. NOT visible to editors,
#   NOT visible on public views, NOT included in any API response.
# - Placeholder text in the form: "Operational notes only. Do NOT store
#   passport numbers, emergency contacts, or other sensitive personal data."
# - Max 1000 characters, plain text, HTML-escaped on render.

RefereeAvailability                                # multiple windows per referee OK
  referee             FK(Referee, related_name='availability')
  starts_at           datetime
  ends_at             datetime
  check: ends_at > starts_at

RefereeLeagueEligibility                           # M2M through-model
  referee             FK(Referee)
  league              FK(core.League)
  unique(referee, league)

RefereeTeamConflict                                # "cannot host"
  referee             FK(Referee, related_name='conflicts')
  team                FK(core.Team)
  reason              text?
  unique(referee, team)

ScheduleTemplate                                   # 1:1 with Tournament
  tournament                OneToOne(core.Tournament)
  default_match_duration    duration, default 25 min   # fallback if League override is null
  break_between_matches     duration, default 5 min
  autoplace_enabled         bool, default True

# Per-league duration override (addresses "SuperTeam vs 2v2 need different slots")
LeagueScheduleOverrides                            # 1:1 with League; nullable overrides
  league                    OneToOne(core.League)
  match_duration            duration?              # null → falls back to ScheduleTemplate.default_match_duration
  break_between_matches     duration?              # null → falls back to ScheduleTemplate.break_between_matches

# Resolution order for a Match's effective duration:
#   match.duration (if explicitly set)
#   → LeagueScheduleOverrides.match_duration for match.stage.league (if set)
#   → ScheduleTemplate.default_match_duration

IdempotencyRecord                                  # for Idempotency-Key replay (Section 12.2)
  token               FK(ApiToken)
  key                 str               # client-supplied UUID
  request_fingerprint str               # sha256 of (method + path + canonical body)
  response_status     int
  response_body       JSONField         # the stored response to replay
  created_at          datetime
  expires_at          datetime          # = created_at + 24h
  unique(token, key)
  index(expires_at)                    # for GC sweep

# GC: a daily management command deletes rows where expires_at < now().

VenueAvailability                                  # multiple windows per venue / day OK
  venue               FK(core.Venue, related_name='availability')
  date                date
  starts_at           time
  ends_at             time
  check: ends_at > starts_at
```

### 5.3 Design decisions

- **Team scoped to `League`, not `Tournament`.** If a team joins multiple Leagues, the operator creates multiple `Team` records. A `TeamIdentity` cross-league abstraction is explicitly out of scope for v1.
- **`Stage` is generic.** Soccer-specific config lives in `SoccerStageConfig` (1:1). Future `rescue/` app adds `RescueStageConfig` the same way. `core` never imports from per-league apps.
- **`Match` carries its own result fields.** No separate `MatchResult` table. `django-auditlog` gives us history without another level of indirection.
- **Placeholders are strings, not entities.** `home_placeholder = "Winner of QF1"` is a label. An explicit service call (`resolve_downstream_placeholders`), invoked inside the result-submission transaction (Section 10.5), resolves dependent `home_team` / `away_team` when the feeder completes. No post-save signal.
- **Byes are stored as `Match` rows with `is_bye=True`.** Same pipeline as regular matches; special-cased only in rendering and H2H calculation.
- **No materialized `Slot` entity.** Schedule grid cells are computed on demand from `VenueAvailability` + `default_match_duration`. A match's `(scheduled_start, venue)` *is* its slot.

## 6. Tournament lifecycle

```
 1. Site admin creates Region (via Django admin), assigns RegionAdmin.
 2. Region admin logs in via magic link, creates Tournament → auto-host.
 3. Host configures: name, slug, dates, timezone, points scheme, is_public.
 4. Host creates Venues.
 5. Host creates Leagues.
 6. Host creates Stages per League, sets stage_type + SoccerStageConfig.
 7. Host creates Teams per League (or POST bulk via API).
 8. Host creates Referees + RefereeAvailability + RefereeLeagueEligibility
    + RefereeTeamConflict.
 9. Host configures ScheduleTemplate + VenueAvailability per venue/day.
10. For each Stage in order:
    a. "Enter stage"         → `StageEntry` rows created for participating teams
                               (manually, or auto-seeded from previous stage)
    b. "Generate fixtures"   → Match rows created (teams seeded or placeholders);
                               StageEntry.frozen_at is set
    c. "Auto-place schedule" → scheduled_start + venue + referees set
    d. Stage status: draft → open
    e. Editor enters match results (web form or API PATCH)
    f. All matches complete → Stage status → complete
    g. Next Stage's fixtures can now auto-seed from this one's standings.
```

The UI exposes this as a left-nav per-tournament: Config · Venues · Leagues · Stages · Teams · Referees · Schedule · Matches · Standings · Publish. No strict ordering enforced — the user can go back and edit — but actions are gated on dependencies being present (e.g., can't generate fixtures before a Stage has teams).

## 7. Fixture generation

Lives in `soccer/fixtures.py`.

### 7.1 Round Robin

Classic Berger tables. Reads participants from `StageEntry` where `status=active`, grouped by `StageEntry.group`. For a group of `n` teams (pad to next even with a phantom "bye" team), `n-1` rounds of `n/2` matches. With `rr_legs = 2`, generate the same rounds in reverse order with home/away swapped (mirror). Per-group matches are tagged `match.group = StageEntry.group`.

**Edge cases — enforced at fixture generation:**

- `n == 0`: validation error at stage config ("no active StageEntry in group"). Fixture generation aborts.
- `n == 1`: **no matches generated.** The single team is trivially top-of-group with zero matches played and zero goals. Logged as a warning. Standings show the team at rank 1 with `played=0`. If `num_qualifiers >= 1`, the team qualifies. With `rr_legs=2` the outcome is identical (still zero matches). This is valid but unusual, so the host UI shows a yellow-banner warning on the stage ("Group X has only 1 team — no matches will be played").
- `n == 2`: `rr_legs=1` → one match; `rr_legs=2` → two matches (home/away swapped, different match codes, different schedule slots).
- Phantom-bye padding (when `n` is odd): a virtual entry is inserted to make `n` even for Berger-table generation. Matches paired with the phantom are **not materialised as `Match` rows** — the real team simply doesn't play that round. **This is NOT counted as a Swiss-style bye** (no `is_bye=True` match, no +10 GD, no `points_win`). It's just "team X sits this round out, zero impact on standings." Round-robin byes are structural padding; Swiss byes are competitive artifacts — distinct concepts.

### 7.2 Swiss

Generated **one round at a time**, not all rounds up-front. Participants read from `StageEntry` where `status=active`.

**Feasibility check at Stage creation time.** For a Swiss stage with `N = |active entries|` and `R = swiss_rounds`:

```
max_rounds_for(N) =
    N - 1    if N is even    # full round-robin length; more → rematches forced
    N        if N is odd     # N rounds × (N-1)/2 pairings + 1 bye each round;
                             # each team plays every other team AND gets exactly
                             # one bye. Tight with max-one-bye-per-team rule.
```

The generator validates `R ≤ max_rounds_for(N)` and `N ≥ 2`. Violation blocks Stage save with a clear error: *"A Swiss stage with N=X teams admits at most R_max=Y rounds before rematches become mathematically forced."*

Note: this bound is the *mathematical maximum*. Practical Swiss tournaments usually run far fewer rounds (e.g. RCJ Soccer Sim runs 8 rounds with ~28 teams, far below the N-1=27 bound). The rule only kicks in to stop nonsensical configs like "8 rounds with 4 teams."

**Algorithm per round** (hard constraints, must all hold):

```
1. Compute current standings of this Stage (see Section 8).
2. Sort active entries by: Points → GD → H2H Points → H2H GD (desc).
3. If N is odd:
     BYE first — award to the lowest-ranked entry that has NOT yet had a bye
     in this Stage. If all eligible low-ranked entries have had a bye, expand
     search upward in reverse rank order. If NO entry is eligible (all have
     received a bye), FAIL the round generation with a clear message; host
     must manually resolve (drop a team / extend rules).
4. Pair the remaining teams via CONSTRAINED BACKTRACKING:
     - Start with the highest-ranked unpaired team.
     - Try pairing with the highest-ranked remaining team NOT yet played.
     - If no such team exists, backtrack.
     - Tolerate small rank displacements (top team may pair with #3 instead
       of #2 if #2 has already played them).
     - Hard constraint: no rematches. Hard constraint: no re-use of a team
       that received the bye in step 3.
5. If no valid pairing exists, FAIL the round generation. Report to host:
   "N teams, R rounds requested; this round cannot be generated without
   rematches. Options: extend rules (allow one rematch), add teams, drop
   teams, or finish Swiss early." No silent rematches.
```

**Hard invariants** (enforced in code, covered by tests):

- No two teams play each other more than once across the Swiss stage.
- Each team receives at most one bye.
- Withdrawn teams (`StageEntry.status=withdrawn`) are excluded from pairing for subsequent rounds; their already-completed matches keep their results; their scheduled-but-unplayed matches follow the withdrawal policy (Section 5.1).
- On withdrawal mid-Swiss, the remaining N may flip parity — the next round's bye logic handles odd N as above.

**No fallback to rematches.** The earlier spec allowed a "last resort" rematch if no valid pairing existed; that was incorrect. The only correct behaviours when a round cannot be generated without a rematch are (a) stop the Swiss early, (b) have the host manually extend constraints, or (c) have the host reduce `swiss_rounds`. None of these happen silently.

### 7.3 Single Elimination

Standard seeded bracket. For `bracket_size = 2^k` (power of 2):

```
Seeds 1..T arrive from seed_source_stage standings (or are manually seeded).
T = number of real teams; B = bracket_size; B - T = number of first-round byes.

First-round pairings: Seed 1 vs Seed B, Seed 2 vs Seed B-1, …
If T < B, the lowest B - T seed slots are "no team" (virtual). The opposing
upper-seed teams receive first-round byes.

Later rounds: placeholders "Winner of <match.code>" on home/away.
resolve_downstream_placeholders() (Section 10.5) materialises teams when
feeder matches complete.
```

**Bye handling in Single Elimination (distinct from Swiss byes):**

- **Not a Match row.** Unlike Swiss byes, SE first-round byes are NOT stored as `is_bye=True` match rows. They don't produce scores, points, or goal difference.
- **Round 2 materialisation.** When an upper-seed team receives a first-round bye, their round-2 match is created with `home_team` / `away_team` resolved directly to them (not via placeholder). When the paired round-1 match (the lower half of the bracket) completes, `resolve_downstream_placeholders` fills the other side of the round-2 match.
- **Example, T=6, B=8.** Seeds 7 and 8 don't exist. First-round pairings: (1–8=bye for 1), (4–5), (3–6), (2–7=bye for 2). Round-2 matches are created with Seed 1 and Seed 2 pre-filled (the bye side); the opposite team resolves via feeder.

**Third-place match:** controlled per-Tournament flag `has_third_place_match` (bool, default `True`). When enabled:

- After semi-finals resolve, the two semi-final *losers* play a bronze match.
- The bronze match is a regular `Match` row with a distinct code (e.g. `LW#5:3RD`) and `match.group=None`, `stage_type=single_elim` (same stage as the semis/final, distinguished by sequence / code suffix).
- Bronze-match result does not affect standings beyond the bronze participants' rank (3rd vs 4th).
- When disabled, both semi-finalists who lose are ranked 3rd-equal (no tiebreak). Rendered as "3-4" in printouts.

### 7.4 Auto-seed from previous stage

When `SoccerStageConfig.seed_source_stage` is set, `generate_fixtures(stage)`:

1. Opens a database transaction with `SELECT FOR UPDATE` on the source stage's `StageEntry` rows and the target stage's `StageEntry` + `Match` rows.
2. Computes standings of `seed_source_stage` (inside the transaction — reads are consistent with locked state).
3. Determines `N` (number of teams target stage needs): `se_bracket_size` for SE, `sum(teams_per_group * group_count)` for grouped RR, `N` for Swiss.
4. **Checks supply.** Let `A = |active+withdrawn entries in source stage|`. If `A < N`:
   - Generation aborts with a clear error: *"Target stage needs N=X teams but source stage only has A=Y available."*
   - Host options: (a) reduce target stage size (e.g. shrink SE bracket from 8 → 4); (b) add back a withdrawn team; (c) manually populate the remaining StageEntry slots.
5. **Handles cut-line ties.** The hardcoded tiebreaker chain (Points → GD → H2H Points → H2H GD) may leave teams tied *at* or *across* the cut line. Ties are resolved by the final deterministic fallback: `start_number` ascending, then `seed` ascending, then `id` ascending (see Section 8). Host can pre-empt by adjusting `start_number`.
6. **Optional confirm on tie-at-cut.** If at least one team's qualification was decided by the final deterministic fallback (not by any of the sporting tiebreakers), the host sees a confirmation modal before fixtures generate: *"Qualification between Team X and Team Y was decided by start number (all sporting tiebreakers equal). Review and confirm, or adjust manually."*
7. Populates the target stage's `StageEntry` rows (replacing prior active entries if regenerating), assigning `seed` in rank order.
8. Commits after writing the `StageEntry` rows and stamping
   `auto_seeded_at`. Fixture generation is a **separate service call**
   (`generate_single_elim` etc.) that the host triggers independently —
   auto-seed does not itself create `Match` rows. See the dedicated
   #25 design doc for the full flow; the split matches how
   `StageEntryBulkCopyView` ("Copy all teams from league") and the
   fixture generators compose today.
9. (Removed: fixture generation is now separate.)

Idempotent: re-running picks up updated standings, as long as the target stage's matches haven't started being played. **Re-seeding is blocked once any match in the target stage has `status=completed`** — the host must explicitly "unfreeze + reset stage" first (logged). This prevents silent corruption of an in-flight stage when someone corrects a prior stage's result.

**v1 scope:** auto-seed supports Single-Elim target stages only.
RR/Swiss targets need group-layout and seed-distribution fields
that do not exist on `SoccerStageConfig` yet; tracked for a
future issue. Non-SE targets raise `AutoSeedError`.

## 8. Standings computation

Lives in `soccer/standings.py`. Computed on demand (no cache in v1).

### 8.1 Algorithm

For a given `Stage` (+ optional `group`):

```
# Participants come from StageEntry, NOT from League.teams. This decouples
# standings/fixtures from any later edits to league membership.
entries = StageEntry.objects.filter(stage=stage, status__in={'active', 'withdrawn'})
if group is not None:
    entries = entries.filter(group=group)

rows = {e.team: Row(team=e.team, played=0, won=0, drawn=0, lost=0,
                    goals_for=0, goals_against=0, goal_diff=0, points=0)
        for e in entries}

for m in completed_matches(stage, group):
    if m.is_bye:
        apply_bye(rows[m.home_team])   # +1 played, +1 won, +10 GF, +0 GA,
                                       # +points_win points
        continue
    apply_match(rows, m, tournament_points_scheme)
        # increments played, W/D/L, goals, points for both sides,
        # respecting explicit home_points/away_points override when set

rank = stable_sort(rows.values(), by=[
    -points,                 # higher = better
    -goal_diff,
    -h2h_points,             # recursive in tied subsets
    -h2h_goal_diff,          # recursive in tied subsets
    lambda r: (
        r.team.start_number if r.team.start_number is not None else float('inf'),
        r.team.seed if r.team.seed is not None else float('inf'),
        r.team.id,
    ),                       # deterministic fallback — total-order guarantee
])
# Mark rows where fallback decided the rank (for UI warning):
for i, row in enumerate(rank):
    row.resolved_by_fallback = (i > 0 and
        row.points == rank[i-1].points and
        row.goal_diff == rank[i-1].goal_diff and
        row.h2h_points == rank[i-1].h2h_points and
        row.h2h_goal_diff == rank[i-1].h2h_goal_diff)
for i, row in enumerate(rank, start=1):
    row.rank = i
    row.qualifies = (i <= stage.config.num_qualifiers)

return rank
```

### 8.2 Tiebreakers — full chain

```
1. Competition Points
2. Goal Difference (goals_for − goals_against, over the stage's completed matches)
3. Head-to-Head Points (points earned in matches among the tied teams only)
4. Head-to-Head Goal Difference (among the tied teams only)
5. Deterministic fallback: start_number ASC, then seed ASC, then id ASC
```

**No "Goals For"** in the chain. H2H is resolved inside the tied subset — a second pass once (1) and (2) still leave ties. **Rule 5 guarantees a total order exists** — this matters in 3-team cycles (A beat B, B beat C, C beat A, with identical GD) where rules 1–4 can all tie symmetrically.

**When the fallback is used, the standings view flags the affected teams** with a small ⚠ icon and tooltip: *"Tied on all sporting criteria; ranked by start number."* When tied teams straddle a qualification cut line (auto-seeding into a next stage), the host is shown a confirmation modal before fixtures generate — see Section 7.4 step 6.

**Rationale for deterministic fallback vs. "manual resolution required":** tournaments are time-critical. A "resolve this by hand" gate creates stuck states. Deterministic fallback lets standings always render, while the visible warning empowers the host to override by adjusting `start_number` or manually editing `StageEntry.seed` if they disagree with the automatic result.

### 8.3 Bye handling

Byes are `Match` rows with `is_bye=True`. Their contribution to standings:

- +1 `played`, +1 `won`.
- `home_goals=10`, `away_goals=0` → +10 `goals_for`, +0 `goals_against`, +10 `goal_diff`.
- `home_points=tournament.points_win`, `away_points=0`.
- **Excluded** from H2H calculations (no opponent).

## 9. Schedule auto-placement

Lives in `soccer/scheduling.py`. Greedy, constraint-checking, not an optimizer.

### 9.1 Algorithm

```
def autoplace_stage(stage, n_referees_per_match=1):
    matches = unscheduled(stage).order_by("sequence")
    slots   = enumerate_slots(stage.league.tournament)  # lazy, earliest-first
    unplaced = []

    for m in matches:
        slot = first_valid_slot(slots, m)
        if not slot:
            unplaced.append((m, "no valid venue/time slot"))
            continue

        refs = pick_referees(m, slot, n_referees_per_match)
        if len(refs) < n_referees_per_match:
            unplaced.append((m, f"only {len(refs)} eligible referees available"))
            continue

        m.scheduled_start = slot.start
        m.venue           = slot.venue
        m.save(update_fields=["scheduled_start", "venue"])
        MatchReferee.objects.bulk_create(
            MatchReferee(match=m, referee=r, role=role) for r, role in refs
        )

    return Report(placed=len(matches)-len(unplaced), unplaced=unplaced)
```

### 9.2 Slot validity

A `(venue, start_time)` candidate is valid iff:

1. `[start_time, start_time + duration]` fits inside a `VenueAvailability` window for that `(venue, date)`.
2. No other scheduled `Match` at the same venue overlaps `[start_time, start_time + duration + break_between_matches]`.
3. Neither `home_team` nor `away_team` has another scheduled match overlapping that interval.
4. `venue.leagues.exists()` is False (universal venue) OR contains the match's league.

### 9.3 Referee validity

A referee is eligible for a match+slot iff:

1. `active=True`.
2. A `RefereeAvailability` window covers `[start_time, start_time + duration]`.
3. The referee is in `RefereeLeagueEligibility` for the match's league.
4. Neither team is in the referee's `RefereeTeamConflict` set.
5. Not already assigned to another match overlapping this interval.

Tie-break among eligible referees: lowest current match count (poor-man's load balancing).

### 9.4 Re-run semantics

Two per-stage buttons in the UI:

- **"Fill unscheduled"** — only touches matches with `scheduled_start IS NULL`. Safe to run repeatedly.
- **"Reset & re-place"** — requires confirm. Clears `scheduled_start`, `venue`, `MatchReferee` for matches in this stage (except completed ones, which are never touched), then runs auto-place.

### 9.5 Organizer feedback

After an auto-place run, a summary modal shows:

> Placed 17 / 20 matches.
> **Unplaced:**
> - `LW#2:11` — no eligible referees (Anna is the only eligible ref and she's busy 14:00–14:25)
> - `LW#2:12` — no free field between 14:00 and 14:30 (only Field 3 is league-compatible; it's double-booked)
> - `LW#2:13` — both teams have an overlap

Organizer can then fix root causes (add referee availability, add a venue, adjust existing match times) and re-run.

### 9.6 Day-of schedule-change UX

The most common operator intervention mid-event is "move this match by 30 minutes" or "shift everything on Field 2 after 14:00 by 20 minutes." These must be low-friction, not "edit one match at a time via form."

Three affordances in the matches table:

1. **Single-match quick-edit**: each match row has a `⏱ Reschedule` button opening a small popover (HTMX-rendered) with: new start time, optional new venue, optional referee swap. Submits via the same optimistic-lock path. Inline conflict preview: "⚠ would clash with Field 3 at 14:10" rendered live as the host adjusts.
2. **Batch shift**: filter the matches table (e.g. `venue=Field 2 AND date=today AND scheduled_start>=14:00`), multi-select the matching rows, pick "Shift all by..." (input: signed duration). Server validates each new `(venue, start)` against constraints; conflicts abort the whole batch with a clear list ("2 of 15 would clash"); user decides.
3. **Conflict-preview panel**: clicking a match opens a side-panel showing all other matches it overlaps with (time and/or team), plus a button "Resolve automatically" that runs auto-place on just this match (honouring its current venue preference).

### 9.6b Fast match-result entry (bulk lane)

Match day is chaotic — referees hand paper scoresheets to a score-table volunteer. v1 supports batch entry in the HTML UI (no bulk API endpoint):

- **Results-entry grid at `/t/<slug>/matches/enter/`**: filtered matches-table view showing only `status=scheduled` matches. Each row is an inline mini-form with just: home_goals, away_goals, submit. Keyboard navigation: Tab moves through fields; Enter submits the row and moves to the next. A completed row vanishes from the grid (it moved to `status=completed`).
- **Submit is per-row** (not a multi-row bulk POST) — keeps optimistic-locking sane. HTMX sends each row independently; concurrent submits from two editors are handled by `If-Match` at the row level.
- **Undo / quick edit**: a completed row remains visible via the "just submitted" ghost list for 60 seconds, with a single-click "Edit" that reopens the form pre-filled. Beyond 60 seconds, edits go through the normal matches table.

### 9.7 Editor / host collaboration — "reopen" and `409` UX

**When a host reopens a completed match**:
- Match reverts to `status=scheduled`. The `version` bumps (so any stale editor form hits `409`).
- The editor who originally entered the result (`reported_by`) receives an **in-app toast** on their next page load: *"Match `LW#1:01` was reopened by marek@example.com (12:45). Needs re-submission."*
- The match appears in the editor's results-entry grid again.
- No email notification in v1 (editors are expected to be active during the tournament).

**When two editors collide on the same match (`409`)**:
- Editor A opens the match form at v2, edits, submits → succeeds → v3.
- Editor B opened the form at v2, submits → `409`.
- HTML response re-renders B's form with:
  - A warning banner: *"⚠ This match was updated by alice@example.com at 12:43 (1 minute ago). Your entry conflicts with hers."*
  - **Both sets of values shown side by side**: Alice's (in the "current" column) and B's (in the "yours" column). B can click "Keep mine" (overwrites, bumps version), "Use Alice's" (discards B's input), or "Let me decide" (manual edit on top of current).
  - B's input is never silently lost.
- For API clients, `409` returns both the current state and the submitted body, with a `Retry-With-Current-Version` hint header.

All three use the same server-side scheduling primitives as auto-place. No drag-drop in v1.

### 9.7 Bulk referee import

Hosts can import referees in bulk via a **host-only UI at `/<slug>/referees/import/`** — CSV drop with columns:

```
first_name, last_name, active, position, eligible_leagues,
available_windows, cannot_host
```

- `eligible_leagues`: comma-separated league abbreviations (`"LW,OPEN"`).
- `available_windows`: semicolon-separated `YYYY-MM-DDTHH:MM/YYYY-MM-DDTHH:MM` intervals.
- `cannot_host`: comma-separated team names (looked up case-insensitively within the tournament).

A preview screen shows the parsed rows before commit; errors are highlighted inline. JSON variant available for the same endpoint via `Content-Type: application/json`. No API endpoint in v1 (host-UI only, to avoid a second permission model around referee editing).

### 9.6 Explicitly not v1

- No backtracking. Match order locks decisions.
- No "rest between a team's matches" as a hard constraint.
- No referee fairness beyond match-count tie-break.
- No auto-re-plan on data change (add a referee post-placement → organizer re-runs).
- No drag-drop grid. Form-based edits only.

## 10. Authentication & permissions

### 10.1 Magic-link auth

- `django-sesame` with `UrlAuthenticationMiddleware`.
- Login flow:
  1. User enters email on `/accounts/login/` form. Server sets a short-lived HttpOnly cookie `login_challenge` containing a random nonce.
  2. Server sends magic-link email to the entered address. Link URL includes `?token=<sesame>&challenge=<nonce>`.
  3. On click-through, the link is only honoured if the request's `login_challenge` cookie matches the `challenge` query param — i.e. the click happens **in the same browser session** that initiated the login. This materially mitigates intercepted/forwarded links; a stolen link from another device won't log the attacker in.
  4. Successful validation consumes the token, clears the challenge cookie, and establishes the session.
- Token lifetime: 1 hour. Session lifetime: 14 days sliding. Server-side session store (`django.contrib.sessions.backends.db`) so session invalidation is effective.
- Logout endpoint `/accounts/logout/` clears session + all session cookies. Logging out on one device does NOT log out other devices for that user (by design).
- **Session invalidation on membership/permission change:** when a `TournamentMembership` is revoked or an `ApiToken` is revoked, the affected user's / token's sessions are NOT pre-emptively expired; scope checks re-run per request (Section 10.4) so access cuts off at next request. Explicit "kick user" admin action available for security-sensitive cases.
- No passwords. No social login in v1.
- Email transport: Django SMTP backend; operator configures `EMAIL_*` env vars.
- **Enumeration mitigation:** regardless of whether the email exists, return the same "check your email" response. To mitigate timing differences in `lookup-or-create`, the login view runs both branches through a constant-time code path (always hash a dummy value and always perform the `User.objects.get_or_create` call) — verified by a timing-comparison test.
- **Brute-force / flood mitigation:** the login endpoint is rate-limited (20 req/hour per IP + 5 req/hour per email) via `django-ratelimit` or equivalent. Exceeded limits → `429` with a plain "try again later" message.

### 10.2 Bootstrapping

- Site admin via `python manage.py createsuperuser`.
- Site admin creates `Region`s and assigns `RegionAdmin`s in Django admin.
- Region admins self-serve from there (create Tournaments, invite members by email).

### 10.3 Role matrix

| Action | Site admin | Region admin | Host | Editor | Anon (public) | Anon (private) |
|---|:-:|:-:|:-:|:-:|:-:|:-:|
| Create Region | ✓ | | | | | |
| Assign RegionAdmin | ✓ | | | | | |
| Create Tournament in my region | ✓ | ✓ | | | | |
| Rename / delete Tournament | ✓ | ✓ | ✓ | | | |
| Edit Tournament config | ✓ | ✓ | ✓ | | | |
| Invite / remove members | ✓ | ✓ | ✓ | | | |
| Edit Leagues / Stages / Venues / Teams / Referees | ✓ | ✓ | ✓ | ✓ | | |
| Generate fixtures / auto-place schedule | ✓ | ✓ | ✓ | ✓ | | |
| Enter match results | ✓ | ✓ | ✓ | ✓ | | |
| View matches + results + standings | ✓ | ✓ | ✓ | ✓ | ✓ | 404 |
| View schedule / referee names on matches | ✓ | ✓ | ✓ | ✓ | ✓ | 404 |
| View referee personal data (availability, conflicts, comments) | ✓ | ✓ | ✓ | ✓ | | |

Private tournaments return `404` to non-members (including other logged-in users) — not `403`, to avoid leaking slug existence.

### 10.4 Scope enforcement

All querysets in HTML views AND DRF viewsets go through `core/scopes.py`:

```python
def tournaments_visible_to(user_or_token) -> QuerySet[Tournament]: ...
def tournaments_editable_by(user_or_token) -> QuerySet[Tournament]: ...
def can_edit_tournament(user_or_token, tournament) -> bool: ...
def can_enter_results(user_or_token, tournament) -> bool: ...
def can_manage_members(user_or_token, tournament) -> bool: ...
```

The scope functions accept either a `User` (session auth, check `TournamentMembership`) or an `ApiToken` (check `token.tournament == tournament AND required_capability in token.capabilities`). A single code path gates both surfaces.

DRF permission classes (`TournamentMemberOrPublic`, `TournamentEditor`, `TournamentHost`) call these. HTML mixins (`PublicOrMemberMixin`, `EditorRequiredMixin`, `HostRequiredMixin`) call them too.

Tests cover each scope function in isolation for both `User` and `ApiToken` branches.

### 10.5 Concurrency model

v1 uses **optimistic locking** on writes that race and **database transactions with row locks** on multi-row invariant operations.

**Optimistic locking (per-match writes):**

- `Match.version` is a counter bumped on each save.
- HTML form writes carry `version` as a hidden field; API writes use `If-Match: "v<N>"` header.
- Save path: `Match.objects.filter(pk=..., version=client_version).update(..., version=version+1)`. If zero rows updated → 409 (API) or re-render form with `"changed by someone else, review & resubmit"` message (HTML).
- `django-auditlog` captures history.

**Transactional operations (multi-row invariants):**

- **Submitting a result** (`PATCH /matches/{code}/`): transaction; `SELECT FOR UPDATE` on the Match row; version check; update; commit. Placeholder resolution for dependent matches runs in the same transaction (explicit service call, not a post-save signal).
- **Auto-seeding a stage from a previous stage** (`auto_seed_from_source`): transaction; `SELECT FOR UPDATE` on target Stage + source Stage + source `StageEntry` + source `Match` + every Team referenced by source entries (pk-ascending, to avoid deadlocks between concurrent auto-seeds); compute standings under those locks; write target `StageEntry` (with a fail-closed cross-league check on the locked Team rows) + stamp `auto_seeded_at` on `SoccerStageConfig`; commit. Blocked if target has any `Match` row, any `StageEntry` with `status IN ('advanced', 'eliminated')`, or any `StageEntry` with `frozen_at IS NOT NULL`; blocked if source has any `Match.status='scheduled'`. Tie-at-cut emits `AutoSeedTieAtCut` unless the caller's `ConfirmedCutSnapshot` matches the current `(cut_position, tied_ids, qualifying_ids)` — the view transport is a `django.core.signing`-signed hidden form token. Does **not** generate fixtures.
- **Auto-placement** (`autoplace_stage`): transaction; `SELECT FOR UPDATE` on matches of target stage + all `VenueAvailability` + `RefereeAvailability` in the window; run greedy assignment; commit. "Reset & re-place" is the same pattern with pre-clearing.
- **Manual scheduling edits** to a match (setting `scheduled_start`/`venue`/`referees`) use the same optimistic-lock pattern as result edits. Attempting to edit a match while auto-place is running yields either `409` (if the auto-place just committed and bumped version) or blocks briefly on the row lock and then succeeds.

**Explicit placeholder resolution (replaces post-save signal):**

- When a match transitions to `completed`, the handler calls `soccer.fixtures.resolve_downstream_placeholders(match)` inside the same transaction. That function queries matches in the same tournament with `home_placeholder` / `away_placeholder` referencing this match's code, sets the team, bumps their `version`. No signal subscription, no implicit ordering, no race.

**Background jobs (future):** if any of the above become too slow for inline transactional execution (unlikely at RCJ scale), they become Celery tasks with task-ID locks. Not needed for v1.

## 11. Public visibility

Per-tournament `is_public` toggle (default `False` — opt-in). Binary.

- **`is_public=True`:** anonymous can see schedule, matches, results, standings, team list, league structure, referee names on matches. Cannot see referee personal data (availability, conflicts, comments). All editing requires login.
- **`is_public=False`:** **every** `/<slug>/*` URL requires authenticated tournament membership. Results and standings included. Non-members (anon or otherwise) get `404`.

Implementation: a single `PublicOrMemberMixin` on tournament-scoped read views. No special-casing of results/standings.

## 12. API surface

Versioned at `/api/v1/`. Serializers and viewsets live in `soccer/api.py` and `soccer/urls_api.py`; mounted from main `urls.py`.

### 12.1 Endpoints

```
GET  /api/v1/tournaments/                                    list (visibility-filtered)
GET  /api/v1/tournaments/{slug}/                             detail
GET  /api/v1/tournaments/{slug}/leagues/                     list
GET  /api/v1/tournaments/{slug}/leagues/{abbrev}/            detail
GET  /api/v1/tournaments/{slug}/leagues/{abbrev}/teams/      list
POST /api/v1/tournaments/{slug}/leagues/{abbrev}/teams/      bulk-create (list body)
GET  /api/v1/tournaments/{slug}/leagues/{abbrev}/stages/     list
GET  /api/v1/tournaments/{slug}/leagues/{abbrev}/stages/{order}/             detail
GET  /api/v1/tournaments/{slug}/leagues/{abbrev}/stages/{order}/standings/   read
GET  /api/v1/tournaments/{slug}/matches/                     list (filterable)
GET  /api/v1/tournaments/{slug}/matches/{code}/              detail (code URL-encoded)
PATCH /api/v1/tournaments/{slug}/matches/{code}/             submit / edit result

GET  /api/v1/schema/                                         OpenAPI schema (YAML)
GET  /api/v1/docs/                                           Swagger UI
```

### 12.2 Primary contract — match result submission

```http
PATCH /api/v1/tournaments/eindhoven-2024/matches/LW%231%3A01/
Authorization: Token <token>
If-Match: "v0"
Idempotency-Key: 5e42f3b0-9c10-4a21-8e6f-2dd1c6e8f712
Content-Type: application/json

{
  "home_goals": 6,
  "away_goals": 3,
  "status": "completed",
  "comment": "great match",
  "reporter_device_id": "ref-tablet-4",
  "reported_at_client": "2025-04-15T14:20:45Z"
}
```

**`Idempotency-Key` (added for offline-capable clients):** a client-generated UUID. The server stores `(token, idempotency_key) → response` for 24 hours. A retry with the same key **returns the stored response** instead of re-applying the write — safe replay. A retry with the same key but a different request body returns `409 Conflict` with `{"detail": "idempotency key reused with different payload"}`.

**`reported_at_client`**: optional. The timestamp when the ref app captured the result locally. Server trusts this as the match's "happened at" time. If absent, server uses its own clock at receipt. Displayed in audit log as `reported_at_client` alongside the server-recorded `reported_at`.

Response `200 OK`:

```http
ETag: "v1"
Content-Type: application/json
```
```json
{
  "code": "LW#1:01",
  "status": "completed",
  "version": 1,
  "home_team": {"name": "Andys Geese", "country": "JP"},
  "away_team": {"name": "Aperture",    "country": "DE"},
  "home_goals": 6, "away_goals": 3,
  "home_points": 3, "away_points": 0,
  "reported_by": "ref-tablet-4 / anna@example.com",
  "reported_at": "2025-04-15T14:23:11Z"
}
```

Note the points: home team won 6:3, so with the default 3/1/0 scheme home gets 3, away gets 0. An earlier draft had this backwards.

**Semantics:**

- **Optimistic locking via `If-Match` / `ETag`.** Clients send `If-Match: "v<N>"` with the last-known `version`. Server `409 Conflict` if `version` has moved since. `GET /matches/{code}/` returns current `ETag: "v<N>"`. First write of a scheduled match: `If-Match: "v0"`.
- **Idempotent replay via `Idempotency-Key`.** Offline-captured results can be retried safely. Duplicate key + same body → stored response replayed. Duplicate key + different body → `409`. Keys are remembered per-`(token, key)` for 24 hours. Missing header allowed for interactive / host-UI use, required for the Android ref app. **Ordering with `If-Match`:** idempotency lookup runs FIRST. If `(token, key)` is found and the request fingerprint matches, the stored response is returned verbatim regardless of `If-Match`. If the fingerprint differs, `409 idempotency-key-reused-with-different-payload`. Only on a fresh `(token, key)` do we proceed to `If-Match` version validation. This prevents offline retries from being spuriously rejected because the server's `version` advanced after the first accepted write.
- **Late submissions are OK.** The server does not reject results based on how long ago the match was scheduled. The ref app is expected to queue while offline and POST on reconnect.
- `home_points` / `away_points` auto-computed from `{home,away}_goals` + tournament scheme unless explicitly provided.
- **`reporter_device_id`**: max 40 chars, `[A-Za-z0-9._\-]+`, rejected with `400` on violation; stored and HTML-escaped on render.
- State transitions enforced per Section 5.2's state machine. Illegal transitions → `422 Unprocessable Entity` with `{"detail": "...", "transition": "completed→scheduled", "hint": "use POST /matches/{code}/reopen/"}`.
- `django-auditlog` records every save regardless of source.

### 12.2a Companion endpoint — reopen a completed match

```http
POST /api/v1/tournaments/{slug}/matches/{code}/reopen/
Authorization: Token <token>
If-Match: "v<N>"
```

Transitions the match back to `status=scheduled` (goals/points cleared) and bumps `version`. Audit-logged. Only hosts and region admins can call it (editors cannot).

### 12.2b HTTP status codes (authoritative list)

| Code | When |
|---|---|
| `200 OK` | Successful read or update |
| `201 Created` | Team bulk-create success |
| `400 Bad Request` | Malformed JSON, unknown field, wrong type |
| `401 Unauthorized` | No / invalid token on a non-public endpoint |
| `403 Forbidden` | Token lacks the required capability (e.g. `results:write`) |
| `404 Not Found` | Slug doesn't exist, OR private tournament + non-member (leak-free) |
| `409 Conflict` | `If-Match` version mismatch (stale write) |
| `422 Unprocessable Entity` | Illegal state transition, failed invariant |
| `429 Too Many Requests` | Throttle hit |

### 12.2c Android ref app token enrollment flow

Tablets acquire their tournament-scoped tokens via a host-mediated pairing flow — no shared secret lives in the app.

```
1. Host navigates to /t/<slug>/tokens/ → "Pair a new device."
2. Server generates a single-use pairing code (8 alphanumeric chars, 10-minute TTL)
   and displays it + a QR code encoding:
     rcjcms://pair?url=<origin>&slug=<slug>&code=<pair_code>
3. On the tablet, the Android ref app's "Pair with tournament" screen either:
   (a) scans the QR code, or (b) accepts manual entry of origin+slug+code.
4. Tablet POSTs to /api/v1/tournaments/<slug>/devices/pair/ with:
     { "pair_code": "...", "device_label": "ref-tablet-4" }
5. Server validates pair_code (within TTL, not-yet-consumed), then mints a
   tournament-scoped ApiToken with capabilities {matches:read, results:write,
   standings:read, tournament:read}, and returns the token secret ONCE.
6. Tablet stores the token locally. Pair_code is invalidated server-side.
7. Host sees the new device in the tokens table with label + first-used timestamp.
```

Token rotation: host "revokes" → tablet's next request 401s → tablet shows "Please re-pair with tournament." No secret is reusable after revocation.

### 12.3 Auth

Two mechanisms:

1. **Session cookie** — same browser user (CSRF-protected writes). Permissions via normal scope functions.
2. **Tournament-scoped API tokens** — NOT generic `rest_framework.authtoken`. A dedicated model:

   ```
   ApiToken
     tournament      FK(core.Tournament)       # scope: this tournament only
     created_by      FK(User)                  # who minted it (audit trail)
     label           str                       # "ref-tablet-4", "score-ingest"
     key_hash        CharField(128)            # SHA-256 hash of the secret
     capabilities    ArrayField[str]           # {'matches:read', 'results:write', 'teams:read', ...}
     expires_at      datetime?
     last_used_at    datetime?
     revoked_at      datetime?
     created_at
     index(key_hash)
   ```

   - Secret value shown **once** at creation, never persisted plain-text.
   - **Secret format:** 32 random bytes (256 bits), base64url-encoded → ~43 characters. Prefixed with `rcjk_` (RCJ key) for discoverability in client code/log scanners. Generated via `secrets.token_urlsafe(32)`.
   - **Hash:** SHA-256 is adequate given the 256-bit input entropy (brute-forcing 2^256 space is infeasible regardless of hash). No salt needed because the input is high-entropy by construction. **Do not** allow user-provided or short tokens.
   - **Invalid-auth throttling:** separate throttle scope `token-auth-fail` at 20/min per IP. Incorrect token attempts don't bump any per-token counter (which would leak existence of a token). Token scan attacks are bounded by this IP throttle + the 256-bit keyspace.
   - Every API request checks: `tournament == request.resolved_tournament` AND required capability is in `capabilities`.
   - Cross-tournament access via the token is impossible — the token is bound to one tournament.
   - Hosts (and region admins) can mint / revoke tokens. Editors cannot.

**Capability vocabulary** (v1):

| Capability | Endpoints |
|---|---|
| `tournament:read` | Any `GET` under `/api/v1/tournaments/{slug}/...` (public or not) |
| `teams:read` | `GET /leagues/{abbrev}/teams/` |
| `teams:write` | `POST /leagues/{abbrev}/teams/` (bulk create) |
| `matches:read` | `GET /matches/...` |
| `results:write` | `PATCH /matches/{code}/`, `POST /matches/{code}/reopen/` (the latter requires host-minted token explicitly) |
| `standings:read` | `GET /stages/{order}/standings/` |

Public `GET` endpoints on `is_public=True` tournaments are anonymous-allowed (no token required). Same scope functions used by HTML views gate the DRF permission classes — private-tournament API access by non-members returns `404`, not `403` (matches the HTML "leak-free" rule).

### 12.4 Filtering, pagination, throttling

- Matches filterable by: `status`, `league`, `stage`, `date_from`, `date_to`, `venue`, `team`. One query param each.
- Pagination: DRF default, `page=` / `page_size=`. Default 50, max 200. Teams / stages / leagues un-paginated.
- Throttling: `anon` 100/min, `token-read` 1000/min, `token-write` 60/min.

### 12.5 OpenAPI

`drf-spectacular` produces the schema. Viewsets decorated with `@extend_schema` to capture example payloads. Schema + docs mounted under `/api/v1/`.

### 12.6 Explicitly not in v1 API

- Creating/editing tournaments, leagues, stages (server-rendered UI only).
- Editing referees / schedule.
- Bulk match-result endpoints.
- Webhooks out.
- GraphQL.

## 13. Frontend

- Server-rendered Django templates + **Bootstrap 5**.
- **`django-htmx`** for partial updates (match-result form → row refresh, schedule auto-place → grid refresh, public polling).
- **Alpine.js** for anything HTMX doesn't cover (availability window picker, modals).
- **No SPA framework.** No Node build step beyond `collectstatic`.
- **Polling:** `hx-trigger="every 30s"` on public matches + standings views.
- **Print CSS:** `@media print` rules on matches, standings, schedule templates. "File → Print → Save as PDF" produces usable handouts.
- **Mobile responsive** via Bootstrap grid. Match-result entry especially must work cleanly on phones.
- **No i18n.** English-only. `gettext_lazy` wrappers on strings so translations can be added later without refactor.

## 14. Testing strategy

- `pytest-django` + `factory-boy`.
- `--reuse-db` for local runs. `pytest-xdist` for parallel.
- **Three layers:**
  1. **Unit** tests for `core.scopes`, `soccer.fixtures`, `soccer.standings`, `soccer.scheduling`. Pure functions preferred; factory-loaded fixtures where not.
  2. **Integration** tests for the view layer: one positive + one permission-denied per guarded view. One "private tournament returns 404" test.
  3. **API contract** tests: happy path + auth failure + validation failure per endpoint. One schema snapshot test (`drf-spectacular` schema diff) — contract changes must be deliberate.
- **Not tested:** CSS, HTMX partial templates beyond "does it render." HTML snapshot tests are a maintenance tax without payoff here.
- **Coverage target:** 90%+ on `soccer/` business logic (fixtures, standings, scheduling); 70%+ elsewhere. No coverage on migrations, admin config.

## 15. Deployment

- **Docker Compose** for local dev + production. Services: `web` (gunicorn/uvicorn), `db` (Postgres 16), optional `mail` (maildev for local; real SMTP in prod).
- **Portainer** for production, triggered by GitHub Actions webhook on `main` merge. Matches `rcj-slot-manager` / `robocup-awards-manager`.
- **Static** via WhiteNoise.
- **Secrets** via env vars (`django-environ`). Never committed.
- **Migrations** run on container start.
- **Health check** at `/healthz/` returning 200 if DB is reachable.
- **Logs** to stdout; structured JSON via `python-json-logger`.

### 15.1 Backups & disaster recovery

- **Automated nightly `pg_dump`** of the Postgres volume to off-host object storage (S3 / Backblaze / equivalent — operator choice). Retention: 30 daily, 12 monthly.
- **Before a known tournament window** (host marks tournament with a `goes_live_on` hint, or operator triggers manually), switch to **hourly `pg_dump`** for the duration. Cron `management/commands/tournament_window_backup.py`.
- **Restore runbook** in `docs/runbook-restore.md`: single-command restore via `scripts/restore.sh <dump>`; tested at least once per quarter; timestamp recorded.
- **Point-in-time recovery** (WAL archiving) is *not* required for v1 — nightly + hourly-on-tournament-window is sufficient for a non-commercial tournament app.

### 15.2 Observability

- **`/healthz/`** returns 200 if DB + email queue are reachable; 503 otherwise. Suitable for container orchestrator health probe.
- **`/metrics/`** exposes Prometheus-format metrics (via `django-prometheus`): request rate / latency per URL, DB connection pool, matches written per minute, auto-place duration histogram.
- **Per-tournament audit log visible in host UI** at `/<slug>/audit/`: reverse-chronological feed of `django-auditlog` events scoped to this tournament's models (Match, Stage, StageEntry, Team, Referee, ApiToken). Filterable by actor (user email / token label) and object kind. Export to CSV for hosts' post-event review. Editors see a narrower view scoped to results only.
- **Sentry (or equivalent)** for error tracking — `SENTRY_DSN` env var, empty = disabled. Off by default in the open-source codebase; operators opt in.

## 15.3 Timezone semantics

- **Server:** database stores all `datetime` fields in UTC (Django default, `USE_TZ=True`).
- **Tournament:** `Tournament.timezone` is an IANA zone name (e.g. `Europe/Bratislava`). This is the tournament's "local time."
- **HTML views:** `scheduled_start` and similar timestamps render in `tournament.timezone` with a visible zone suffix ("09:00 CET"). No mixing with the viewer's browser timezone.
- **API:** all timestamps are ISO-8601 UTC with `Z` suffix. Clients convert for display.
- **Android ref app:** the tablet sends `reported_at_client` as an ISO-8601 UTC datetime (the tablet's clock, converted to UTC before sending). If the tablet's clock is wrong, audit log shows the skew.
- **`VenueAvailability.starts_at` / `ends_at`:** `time` only (no date/zone). Interpreted in `tournament.timezone` on the associated `date`.
- **DST transitions** inside a tournament window: unlikely for single-venue events, but if a tournament crosses DST, `tournament.timezone`-aware arithmetic is used for scheduling math. Tests cover one DST crossing.

## 15.4 Tournament archive / finalization

- Host can mark a tournament archived (`is_archived=True`, `archived_at=now`). All `PATCH`/`POST` endpoints return `423 Locked` afterward. `GET` still works.
- Unarchive is a host-only action (audit-logged).
- Auto-archive proposal: 30 days after `tournament.end_date`, the system emails the host "archive this tournament?" once. Nothing auto-archives without action.
- **Final snapshot export:** at any time (not just post-archive), host can hit `/t/<slug>/export/` to download a ZIP containing: standings PDFs (one per league/stage), match list CSV, team list CSV, audit log CSV, referee assignment CSV, and a JSON dump of all models scoped to this tournament (for re-importing into a future version). ZIP includes a `README.md` with generated timestamps.

## 15.5 v1 phasing (what ships first)

The spec has grown. Not every item below is required to call the product "usable." Phasing:

### Phase 1 — minimum usable v1 (MUST ship)

- Magic-link auth + role matrix (Site admin, Region admin, Host, Editor).
- Region, Tournament, League, Stage, Team, Venue, StageEntry, Match, MatchReferee, Referee, Soccer stage config.
- Round Robin fixture generation (including group sizes 1–2, phantom-bye padding).
- Swiss fixture generation (one round at a time, feasibility check, bye-first pairing, hard no-rematch invariant).
- Single Elim fixture generation (bye materialisation, third-place toggle).
- Standings computation with the full tiebreaker chain including deterministic fallback.
- Per-match result entry (HTML form + API PATCH with optimistic lock + idempotency key).
- Results-entry grid (§9.6b) — fast lane for paper scoresheets.
- Auto-place schedule (greedy) — referee validation, venue validation, team overlap.
- Public / private tournament toggle (default private).
- Public team serializer splits mentor/members fields out.
- Reopen endpoint + editor collaboration UX (reopen toast, 409 form).
- API tokens scoped per-tournament with capability flags + Android enrollment flow.
- Tournament timezone semantics.
- `/healthz/`, nightly `pg_dump` + documented restore runbook.

### Phase 2 — ship 2–4 weeks after Phase 1 (useful but not gating)

- Referee CSV/JSON bulk import (Phase 1 ships with Django admin entry; bulk import follows).
- Host-visible audit log UI (Phase 1 ships with Django admin audit; custom UI follows).
- Per-league `LeagueScheduleOverrides` (Phase 1 ships with one duration per tournament; per-league follows).
- Day-of schedule-change UX beyond the basic form (quick-reschedule popover, batch shift, conflict preview).
- `/metrics/` Prometheus endpoint.
- Tournament archive / snapshot export (§15.4).

### Phase 3+ (explicitly after v1)

- Drag-drop schedule grid.
- Rescue / OnStage per-league apps.
- Federation with `rcj-access-manager`.
- Live sync with `rcj-slot-manager`.
- Everything in Section 16.

Acceptance criteria (Section 17) are tagged with their phase. A Phase 2 item being incomplete does NOT block v1 Phase-1 release.

## 16. Out of scope for v1

So there's no ambiguity — these are explicit defers:

- Rescue (Line / Maze / Sim), OnStage, Tech-Challenge, Interviews leagues.
- Drag-drop scheduling grid (CatiGoal-style).
- Live match clock / in-match scoring UI.
- WebSockets / Django Channels.
- Server-side PDF generation (WeasyPrint).
- Password login, social OAuth, password reset.
- Federation with `rcj-access-manager` (auth or member lookup).
- Live sync with `rcj-slot-manager` for team rosters.
- Webhooks out.
- GO Database integration.
- i18n / translations.
- Embed / iframe mode for third-party websites.
- Custom PDF headers / letterhead uploads.
- Equipment tracking.
- Tournament-level "present / kiosk" mode beyond standard public views.
- Configurable standings tiebreakers (chain is hardcoded).
- Rich team fields: school/club, logo, robot photos.
- Cross-tournament `TeamIdentity` tracking.
- Mode editor UI (format templates are code enums, not user-editable).
- Bracket visualizer (single-elim stages show the bracket as a linear list of matches in v1; the pretty tree view is v1.5).
- Custom match duration **per stage** (per-*league* override IS in v1; per-stage further granularity deferred).
- Bulk match-result API endpoint.
- Multi-referee-per-match UI affordances beyond the base M2M (auto-place assigns 1 referee by default in v1).
- **Protest / appeal workflow.** RCJ allows teams to protest a result; v1 does not have a `disputed` status, a formal appeal thread, or a "review required" marker. Result corrections happen via `reopen` + re-entry. If protests need a formal state in the future, add a `MatchProtest` entity — do not overload the Match state machine.
- **Tournament archive workflow** — stub fields (`is_archived`, `archived_at`) exist in the model, but the full archive/unarchive UI + 30-day auto-prompt is Phase 2.
- **External identity synchronization.** `User.external_ref` and `Team.external_ref` are nullable JSON placeholders for future integration. v1 does not populate, read, or sync these values with any external system.
- **Cross-region polymorphic `Region.kind`.** `Region` in v1 is a geographic bucket only. A future integration layer can map `slot_manager.Region(kind=GEOGRAPHIC)` to this one; `LEAGUE` and `TOP_LEVEL` region kinds are out of scope.

## 17. Acceptance criteria (what "v1 done" looks like)

Criteria are tagged with their phase. `[P1]` = must ship to call v1 done. `[P2]` = Phase 2 follow-up, not a Phase 1 release gate. `[OPS]` = operational check, verified manually at deployment rather than automated in CI.

- [P1] Site admin can bootstrap a Region and a RegionAdmin through Django admin.
- [P1] A RegionAdmin can log in via magic link and create a Tournament.
- [P1] A Tournament host can configure Leagues, Stages, Teams, Referees, Venues end-to-end.
- [P1] A Stage of each type (RoundRobin, Swiss, SingleElim) generates fixtures correctly.
- [P1] Swiss byes are stored as `is_bye=True` matches with `10:0` / `points_win` points, once per team.
- [P1] Auto-place fills a schedule given venue + referee availability; unplaceable matches are listed with reasons (manual "looks reasonable" check in QA — not an automated "reasonable" assertion).
- [P1] Editors can enter match results via the web form; standings update.
- [P1] The same match result can be submitted via `PATCH /api/v1/.../matches/{code}/`.
- [P1] A public tournament's standings and schedule are visible to anonymous users.
- [P1] A private tournament returns `404` to non-members on all URLs.
- [P1] Print-to-PDF from the browser produces a usable standings / schedule printout (manual QA check).
- [P1] OpenAPI schema + Swagger UI available at `/api/v1/schema/` and `/api/v1/docs/`.
- [P1] Standings tiebreakers resolve in order: Points → GD → H2H Points → H2H GD → deterministic fallback.
- [P1] Permission tests cover each scope function and one guarded view per role.
- [OPS] Deployment: `docker compose up` boots the app locally; Portainer deploys from `main`.
- [P1] Stage membership is driven by `StageEntry`; editing `League.teams` mid-stage does NOT corrupt prior stages.
- [P1] Swiss round generation fails loudly (never silently rematches) when no valid pairing exists.
- [P1] Swiss bye is assigned BEFORE pairing, at most once per team, with deterministic fall-up if all low-ranked teams have had byes.
- [P1] Team withdrawal mid-stage: already-completed matches keep results; scheduled matches convert to `withdrawn_forfeit` (or host cancels).
- [P1] `PATCH /matches/{code}/` with stale `If-Match` returns `409 Conflict`; correct `ETag`/`version` flow on success.
- [P1] API tokens are tournament-scoped; a token from Tournament A cannot read or write Tournament B's data.
- [P1] Private tournament returns `404` for both HTML and API access by non-members.
- [P1] `completed` match cannot silently regress to `scheduled`; requires explicit `reopen` action, audit-logged.
- [P1] Auto-seed into a stage with any completed match is blocked; host must explicitly unfreeze + reset.
- [P1] `is_public` defaults to `False`; hosts opt in to public exposure.
- [P1] `mentor_name`, `mentor_email`, `members` are never exposed on public team serializers or public HTML templates.
- [P1] `Referee.notes` is visible only to hosts + region admins — not to editors, not public, not in API responses.
- [P1] Magic-link login requires the click to land in the same browser session that initiated (challenge cookie).
- [P1] Login endpoints are IP + email rate-limited; excess returns `429`.
- [P1] Failed token auth attempts are throttled per-IP separately from authenticated traffic.
- [P1] `PATCH /matches/{code}/` with repeated `Idempotency-Key` + same body replays the stored response; different body returns `409`. Idempotency lookup runs before `If-Match` validation.
- [P1] `reporter_device_id` is length- and charset-validated; HTML-escaped on render.
- [P1] Swiss feasibility enforced: `max_rounds_for(N)` = `N-1` for even N, `N` for odd N; values beyond rejected at stage save.
- [P1] Round Robin handles group size 1 (zero matches, team auto-top-of-group) and group size 2 without crashing.
- [P1] Round-robin phantom-bye padding does NOT create `is_bye=True` matches or affect standings.
- [P1] Single Elim with team count < bracket size: upper seeds materialise into round-2 directly; feeders resolve via `resolve_downstream_placeholders`.
- [P1] Third-place match toggle works; disabled = two semi-finalists share rank 3-4; enabled = distinct bronze match.
- [P1] Auto-seed aborts with a clear error when source stage has fewer qualifying teams than target needs.
- [P1] Tie at auto-seed cut line: deterministic fallback ranks by `start_number → seed → id`; host sees a confirmation modal.
- [P1] Standings 3-team cycle (A>B>C>A with identical stats) is resolved by fallback rule; `⚠` icon + tooltip on affected rows.
- [P1] Results-entry grid at `/t/<slug>/matches/enter/` supports keyboard-driven rapid entry; each submit is independent.
- [P1] Reopening a completed match shows the originating editor a toast on their next page load.
- [P1] `409` HTML response shows side-by-side values + "Keep mine / Use theirs / Let me decide" options (no silent data loss).
- [P1] Android ref-app enrollment: host generates pairing code → tablet POSTs → token issued; pairing code is single-use and TTL-limited.
- [P1] Tournament URLs mount at `/t/<slug>/` (not `/<slug>/`); `/admin/`, `/api/`, `/accounts/`, `/healthz/` reserved at root.
- [P1] Datetime rendering in HTML uses `tournament.timezone` consistently; API responses use UTC ISO-8601.
- [OPS] Nightly `pg_dump` configured; restore runbook checked in and last run successfully within the previous quarter.
- [P2] Host sees a per-tournament audit log at `/t/<slug>/audit/` with filter + CSV export. (Phase 1: Django admin audit.)
- [P2] Per-league `match_duration` override works; falls back to tournament default if null.
- [P2] Schedule-change UX: quick-reschedule popover, batch shift with conflict preview, per-match auto-place.
- [P2] Referee CSV/JSON import at `/t/<slug>/referees/import/` with preview + row-level errors.
- [P2] Tournament archive (`is_archived=True`) blocks writes with `423 Locked`; `/t/<slug>/export/` returns a ZIP with CSVs + JSON dump.
