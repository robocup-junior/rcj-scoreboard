# CatiGoal Match Ingest (Part 1) — Design

**Date:** 2026-06-12
**Status:** Approved for planning
**Scope:** One-directional **read/import** from the legacy CatiGoal app into
this app. Brings published matches (and the graph they hang off) into the
scoreboard as **scheduled fixtures** to be played here. New `core` import
module + a `soccer`-aware committer + a `manage.py` command + a host web flow.

## 1. Problem & the larger flow

CatiGoal (`catigoal.com`) is the semi-official "RCJ Soccer CMS" used to run
RoboCupJunior Soccer events (e.g. RCJI25 "Salvador 2025", RCJE26 "Vienna
2026", RCJE2025 "Bari RCJE 2025"). For events run on this app, the intended
end-to-end flow is:

1. **Publish (CatiGoal):** the organiser creates and publishes matches on
   CatiGoal; the schedule becomes visible on its public read API.
2. **Load → this app (THIS DESIGN):** we pull the published matches and the
   tournament/league/stage/team/venue graph they reference, creating them
   here as **scheduled fixtures**.
3. **Play (this app, already built):** matches are refereed and scored here.
4. **Sync back (later phase, NOT this design):** our results are pushed back
   to CatiGoal — almost certainly by emulating a Django session + CSRF and
   `POST`ing to `/webapp/match/update/` (no token write API exists).

**This document designs only step 2.** Steps 3 and 4 are explicitly out of
scope (§9).

### Non-goals

- No scoring/playing logic (already in the `soccer` app).
- No result capture and **no push-back** to CatiGoal.
- No import of CatiGoal standings stats (often null; we recompute locally).
- No `MatchReferee` assignments (see §6.6).

## 2. The CatiGoal API (reverse-engineered)

CatiGoal is **Django + DRF** behind nginx (read-only: `Allow: GET, HEAD,
OPTIONS`). No published OpenAPI schema. The `/rest/v1/` prefix is a routing
convention, **not** PostgREST/Supabase. Two read endpoints are sufficient and
require **no auth**:

| Endpoint | Gives us |
| --- | --- |
| `/rest/v1/<SLUG>/leagues?format=json` | `{tournament_*, leagues:[{abbrev, name, league_stages:[{name,…}]}]}` — **authoritative** league `name`+`abbrev` and the **ordered** stage list per league |
| `/rest/v1/<SLUG>/matches?format=json` | `{tournament_name, tournament_abbrev, tournament_publishing_timezone, tournament_header_type, matches:[…]}` — everything else: teams (embedded), schedule, pitches, referees |

Endpoints that do **not** exist / are unusable: `/rest/v1/<SLUG>/teams`
(404 — the `/teams` HTML page ignores `?format=json`), `standings` (works but
stat fields are usually null). The authenticated `/webapp/` surface
(`match/list`, `team/list`, `match/update`) is **only** relevant to the later
push-back phase.

> **Open item:** the operator will supply the exact API base URL / slug for
> the live tournament. The client (§6.1) is parameterised for it; nothing in
> the design hard-codes `catigoal.com`.

### 2.1 Ground-truthed match schema & edge cases

Per-match fields (all nullability confirmed across 528 real matches):
`number` (int, never null), `team1`/`team2` (`{id,name,affiliation,
startnumber,external_key}` or **null**), `league` (str), `league_stage`
(str), `group_name` (str|null), `start` (ISO naive|null), `duration`
(`HH:MM:SS`|null), `pitch` (str|null), `goals1`/`goals2` (int|null),
`points1`/`points2` (int|null), `referees` (`[{first_name,last_name}]`,
never null), `last_published` (ISO, never null).

Edge cases the importer must handle:

- **Team object:** `id` is the **only** stable key — `external_key` and
  `startnumber` are *always* null. Dedupe on `id`.
- **Bye:** `team2` is null (`team1` set). May carry `goals 10:0` *or* null
  goals with `points 3:0`.
- **Placeholder:** **both** `team1` and `team2` null (empty Swiss-bracket
  slot). 3 such rows in RCJI25 — these are **dropped**, not byes.
- **`tournament_publishing_timezone`** is POSIX-style `Etc/GMT±N` (valid IANA;
  sign inverted vs UTC offset) and can be **entirely absent** (RCJE2025).
- **Affiliation** is free text in a different format per tournament (§6.3).
- **Stage names are inconsistent** across tournaments (§6.2).
- **`Interview *` / `Friendly Match`** leagues/stages are non-competitive.

## 3. Goals & success criteria

1. Pull published matches from CatiGoal into a local Tournament graph as
   **scheduled fixtures**, correctly mapped onto `core`/`soccer` models.
2. **Idempotent & incremental:** re-running picks up newly-published matches
   and changed metadata as deltas, without disturbing matches already being
   played here. A no-op re-poll is ~1 query.
3. **Fast:** match writes use a bulk path (measured ~1,600–4,000× fewer
   queries than naive per-row `save()`; see §7).
4. Two front-ends (CLI + host web preview→confirm) over **one** shared
   planner/committer.
5. Every automatic inference (country, stage type) is **surfaced for review**
   in the preview; nothing silently guesses.

## 4. Validated strategies (empirically measured)

A simulation over the three real feeds (528 matches) validated each decision.
The winning strategies, with measured results:

- **Country** (`affiliation` → ISO-3166 alpha-2): **hybrid** — per-tournament
  segmentation + alias map + whole-string substring fallback. 154/188 teams
  auto-resolved, **0 wrong**; of the 34 unresolved, 32 are SuperTeam
  composites / Interview placeholders with empty affiliation (no country
  exists). Real competing teams resolve ≈100%. The alias map is load-bearing
  because `pycountry.search_fuzzy("Republic of Korea")` returns **KP**, not
  KR. Ship this alias map (lowercased name → ISO-2):

  ```
  republic of korea→KR, korea→KR, south korea→KR, chinese taipei→TW,
  taiwan→TW, iran→IR, russia→RU, uk→GB, united kingdom→GB, usa→US,
  united states→US, united states of america→US, uae→AE,
  united arab emirates→AE, brasil→BR, macau→MO, macao→MO, hong kong→HK,
  vietnam→VN, czech republic→CZ, czechia→CZ
  ```

  Unresolved → host **default country** + a manual-review flag in the preview.

- **Stage normalisation:** **hybrid** — use the `leagues` endpoint as the
  authoritative ordered stage list (structure + `Stage.order`), classify
  `stage_type` by regex, and **collapse runs**. Only this strategy was both
  constraint-valid *and* structurally faithful (0 orphaned matches, 0
  constraint violations across all three tournaments). Classifier, applied to
  each `leagues`-endpoint stage name in list order:

  ```
  starts "interview" OR contains "friendly"   -> SKIP (non-competitive)
  ^\s*Swiss\s*R?(\d+)\s*$                      -> SWISS  (round = N)
  /group\s*phase\s*(\d+)\s*$/                  -> RR_ROUNDS (round = N)
  contains "final" or "semi"                   -> SINGLE_ELIM
  contains "group"|"round robin"|=="rr"|"stage…" -> ROUND_ROBIN
  else                                         -> UNKNOWN (orphan; flag)
  ```

  Collapse rules (verified against real data):
  - **Swiss run** (`SwissR1..N`): one `swiss` Stage, `swiss_rounds = N`, one
    `StageRound(index=n)` per round; each match → its round. Guard
    `swiss_rounds <= max_rounds_for(N_active)`.
  - **Numbered Groupphase run** sharing the same roster (RCJE2025 "Groupphase
    1..6" share all 11 teams, 0 rematches): one `round_robin` Stage played as
    N `StageRound`s — *not* N stages, *not* N groups. If a future feed's
    numbered groups have disjoint rosters, fall back to separate RR stages
    (detected at import and flagged).
  - **Semifinals / Finals:** separate `single_elim` stages in `leagues`
    order; `se_bracket_size = 2`. Finals `" k. Set"` `group_name` → multiple
    legs/matches **within one** Finals stage (not separate stages, not RR
    groups).
  - **Round Robin / Group Phase / RR / single "Stage N":** one `round_robin`
    Stage; `group` from `group_name` (`Group N` → N).
  - Re-densify `Stage.order` to gap-free 1..k after collapsing.

  `group_name` mapping: `Group N` → int N; `" k. Set"` → None (finals leg,
  not a group); null → None.

- **Match write path:** bulk for the cold import, per-row `save()` for warm
  deltas (§6.5, §7).

## 5. Match status mapping (scheduled fixtures)

Because matches are *published then played here*, they import as **fixtures**:

| CatiGoal shape | Imported as |
| --- | --- |
| `team1` set, `team2` null | **bye** — canonical completed 10:0 / `points_win:0`, `reported_by`=system user, `reported_at`=`last_published` |
| `team1` null **and** `team2` null | **dropped** (placeholder; re-imported once teams are assigned) |
| both teams set | **`scheduled`** — `home_team`/`away_team`, `scheduled_start`, venue, `duration`; **no goals/points** (this app owns results) |

If a both-teams match already carries a score on CatiGoal, it is **still
imported as `scheduled`** and **flagged** in the preview ("already scored on
CatiGoal") — this app is the source of truth once loaded. (Confirmed with the
operator.)

Other mapping details: `scheduled_start` = `start` localised to the
tournament timezone; `duration` parsed from `HH:MM:SS`; Swiss matches attach
their `StageRound`; `code` auto-generated (`{abbrev}#{order}:{seq:02d}`,
`:BYE` suffix for byes); `sequence` = CatiGoal `number`.

## 6. Architecture

Five isolated units; each has one purpose, a defined interface, and is
independently testable. The import module lives in `core` (cross-league
concern); the committer's `soccer`-specific match writing lives in `soccer`.

### 6.1 `CatigoalClient` — fetch (read-only, no auth)

Input: base URL + tournament slug. Fetches `leagues` + `matches`. Handles
timeout, bounded retry, and absent fields. Returns raw dicts. Depends only on
`requests`. The source URL is recorded in `Tournament.external_ref`.

### 6.2 Feed DTOs

Typed parse of the raw JSON (`TournamentMeta`, `LeagueDTO`, `StageDTO`,
`TeamDTO`, `MatchDTO`) so the rest of the importer never touches the wire
format. Normalises timezone (`Etc/GMT±N`, absent → host override) here.

### 6.3 `ImportPlanner` — pure, no DB writes

Input: feed DTOs + a read-only DB snapshot + host params. Output: a **Plan** —
the intended graph (Tournament, Leagues, Stages+StageRounds, Teams, Venues,
StageEntries, Matches), each row classified **create / update / skip** by
diffing on `external_ref` keys, plus a list of **warnings** (country
fallbacks, orphan stages, dropped placeholders, skipped non-competitive
stages, "already scored" matches, disjoint numbered groups). This is exactly
what the simulation already computes. Carries the §4 strategies.

### 6.4 `external_ref` keys (idempotency)

```
Tournament.external_ref = {"catigoal": {"slug","source_url","header_type"}}
League:    natural key (tournament, abbrev) — store {"catigoal":{"abbrev"}}
Stage:     {"catigoal": {"source_stages": ["SwissR1", …]}}  (collapsed run)
Team.external_ref       = {"catigoal": {"id", "affiliation_raw", "slug"}}
Match.external_ref      = {"catigoal": {"slug", "number", "last_published"}}
```

Re-import diff: look up by key → **create** if absent; **update** if
`last_published` advanced (or metadata changed); **skip** if unchanged.

### 6.5 `ImportCommitter` — writes, one transaction

Applies the Plan in dependency order inside a single `transaction.atomic()`
(with a `select_for_update` on the Tournament to serialise concurrent
imports, matching the house pattern in `league_views.py` /
`team_import_views.py`):

```
Tournament → Leagues → Stages → StageRounds → Teams → Venues
           → StageEntries → Matches
```

Small parents (tournament/leagues/stages/rounds/venues — tens of rows) go
through per-row `full_clean()` + `save()`, keeping their audit trail.
**Matches use the fast path** (§7): `bulk_create` for new rows, `bulk_update`
for changed rows, per-row `save()` only for the small audited delta slice.
Emits **one import-event audit record** per run.

### 6.6 Referees

Distinct `(first_name, last_name)` → `Referee` rows only. **No `MatchReferee`**
— its `clean()` requires `scheduled_start`, non-bye, active referee,
availability windows, and league eligibility, none of which the feed
provides.

### 6.7 Front-ends (shared planner/committer)

- **CLI:** `manage.py import_catigoal <url|slug> [--dry-run] [--region …]
  [--default-country XX] [--tz …] [--points 3/1/0] [--replace-imported]`.
  `--dry-run` prints the Plan (the simulation output).
- **Host web flow:** paste link → **preview** (Plan: per-type create/update/
  skip counts + warnings) → **confirm** → commit. Mirrors the session-stash
  preview→confirm pattern in `core/team_import_views.py`. Host-only
  (`HostRequiredMixin`).

### 6.8 Host-supplied parameters (absent from the feed)

`region` (required — the feed has none), `start_date`/`end_date` (pre-filled
from min/max match `start`), `timezone` (feed value or override; required when
the feed omits it), `default_country`, points scheme (default 3/1/0),
`is_public` (default False, privacy-first).

## 7. Performance — fast match writes

Measured against the real models (sqlite, wall-time + query count):

| Path | N=200 | N=2000 | q/row |
| --- | --- | --- | --- |
| naive per-row `save()` | 1,600 q | 16,000 q | 8.0 |
| `save()` w/ warm FKs | 600 q | 6,000 q | 3.0 |
| **`bulk_create`** | **1 q** | **4 q** | **0.002** |
| re-sync, 0% changed | 1 q | 1 q | — |
| re-sync, 5% changed | 2 q | 2 q | — |

`Match.save()` is a flat **8 queries/row** N+1 (3 lazy FK reloads +
`stage.league.tournament` traversal + previous-status lookup + the
`_record_code_uniqueness` `.exists()` + INSERT). The committer therefore:

1. **Change-detects on `last_published`** (stored per match in
   `external_ref`) — only changed matches are touched; a no-op re-poll is 1
   query.
2. **Pre-loads** teams/stages/StageRounds into dicts once; assigns FK `*_id`
   directly (no lazy loads).
3. **Replicates `save()`'s side effects in Python** (cheap, no DB): generate
   `code`; compute points via `Match.auto_points_for` (and force the bye
   canonical 10:0); set `version=0`; run the in-memory validator (proven
   474/474); **dedupe codes in a `seen` set** (the tournament-wide
   code-uniqueness check is Python-only and not enforced by `bulk_create`).
4. **`bulk_create(batch_size=500)`** for new, **`bulk_update`** for changed.
   DB CheckConstraints (`goals_paired`, `points_paired`, `status_valid`,
   `(stage,sequence)`/`(stage,code)` unique) **still fire on INSERT** as the
   backstop.

**Trade-off (accepted):** `bulk_create` fires no per-row `auditlog` entry
(`post_save` is skipped). Mitigation: one import-event audit record per run;
warm-delta **edits** route through per-row `save()`, preserving audit and the
CAS `version` path exactly where history matters, without the N+1 at import
scale.

## 8. Testing

- **Planner (unit, no DB):** the three cached real feeds
  (`RCJI25`/`RCJE26`/`RCJE2025`) become test fixtures; assert the produced
  Plan's graph counts, stage classification, country resolution (0 wrong),
  placeholder drops, and non-competitive skips — the simulation's measured
  numbers become regression assertions.
- **Committer (integration, `@pytest.mark.django_db`):** commit a Plan;
  assert rows land with correct FKs, codes, bye canonical shape, StageRounds,
  StageEntries; **idempotency** (import twice → second run is a no-op);
  `--replace-imported` guard; bulk path correctness.
- **Client:** mock `requests`; assert URL construction, timezone handling,
  absent-field tolerance.
- **Benchmark:** the existing query-count/wall-time benchmark guards the bulk
  path against regressions to per-row `save()`.

## 9. Out of scope (later phases)

- **Step 3 — play/score:** already in the `soccer` app.
- **Step 4 — push results back to CatiGoal:** no token write API; the path is
  Django **session + CSRF impersonation** of `/webapp/match/update/`
  (`GET /webapp/login/` → CSRF → `POST` login → `sessionid` cookie → CSRF-
  protected POST), as demonstrated by `dbscoach/catigoal-api-adapters`. To be
  designed separately; ideally a sanctioned contract is requested from the
  CatiGoal maintainer first.

## 10. Risks

- **Lossy stage inference** on a future tournament with a novel stage-name
  scheme → surfaced as UNKNOWN orphans in the preview, never silently mapped.
- **Country mis-resolution** → 0 wrong on current data; alias map shadows the
  KP/KR fuzzy hazard; unresolved rows get a host default + manual flag.
- **Concurrent live edits vs re-import** → import only touches CatiGoal-keyed
  rows; `--replace-imported` is required to merge into a tournament that
  already holds non-CatiGoal matches.
- **CatiGoal API drift** (closed-source, single maintainer) → isolated behind
  `CatigoalClient` + DTOs; a wire-format change touches one unit.
