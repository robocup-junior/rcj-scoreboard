# Host power tools: activity log, referee import, saved filters

Date: 2026-10-20 · Issues: #40, #43, #263 · Status: approved in brainstorm, pending plan

## Why

Three day-of-event pains for tournament hosts, bundled as one demoable feature
for the weekly meeting:

- **"Who changed this score?"** Changes are already recorded by
  django-auditlog, but only superusers can see them, in Django admin. Hosts
  need an answer in seconds during a dispute (#40).
- **Entering 30 referees by hand.** Referees can only be added one form at a
  time (#43).
- **Lists forget what you were looking at.** Teams and Referees have no
  filters; the few filters elsewhere vanish on reload (#263).

Each part is independent: no decision in one constrains the others.

### Demo script

1. Upload a referee CSV. The preview catches two bad rows; fix, re-upload; two
   referees already exist, so the yellow overwrite box asks for a tick; import.
2. Filter Referees to IR / Active. Log out, log back in: the tinted
   "Showing your saved filter" bar is there. Clear it.
3. Teams overview: pick IR, filter "Inspection: Not passed today".
4. Change a score through the referee app link. Open Activity: the change is at
   the top ("Referee app link for IR#1:3 (issued by anna.k)"). Download CSV.

Mockups (visual reference, approved): `.superpowers/brainstorm/87207-1792525786/content/bundle-a-v3.html`
(Activity, upload, preview) and `bundle-a-v4.html` (saved filter states, Teams
filters, overwrite confirmation). These are local, gitignored files; screenshots
should be attached to the PR.

## Goals / non-goals / anti-goals

Goals:
- Every audited change is tied to exactly one tournament, always.
- Hosts see their own tournament's full change history from launch onwards.
- Bulk referee entry that is safe to re-run.
- Personal, persistent filters on Teams and Referees, with a store other lists
  can reuse later (NAV-10/NAV-12 in #236 will build on it).

Non-goals:
- Showing changes recorded before launch (they stay in Django admin; no backfill).
- Editor (scorekeeper) access to Activity. Hosts only.
- Filters on lists other than Teams and Referees.
- A referee API endpoint. The JSON import is a file upload, not an API.
- Undo/revert from the Activity page.

Anti-goals (a failure even if it "works"):
- Per-model copy-pasted tournament lookups scattered across apps ("spaghetti").
- An audit log with silent holes: changes that happen but never appear.
- A half-applied import.
- A filter that is restored without the user noticing why rows are missing.

## Part 1: Activity log (#40)

### Tournament scoping (foundation)

Decided approach (cross-checked with Codex against installed django-auditlog
3.4.1): keep the stock `auditlog.LogEntry` and stamp
`additional_data["tournament_id"]` on every entry at write time.

- **One central registration helper** replaces the bare `auditlog.register(...)`
  loops in `core/models.py:561` and `soccer/models/__init__.py:~75`. Each model
  is registered once with a declaration of how to reach its tournament, e.g.
  `audit_register(Team, tournament="league__tournament")`,
  `audit_register(Tournament, tournament="self")`. The helper installs the
  `get_additional_data` hook (auditlog calls it from `log_create` and
  `log_m2m_changes`), preserving any other additional data a model already
  supplies. Nothing else in the codebase should resolve tournaments for audit
  purposes.
- **Deletions:** auditlog writes the delete entry in `post_delete`, when parents
  may already be gone. The helper caches the tournament id in `pre_delete` so
  cascade deletes still resolve.
- **Fail loudly.** If the tournament can't be resolved, raise; the save fails
  (decided by the user). Enforced by:
  - a resolver that raises on missing/invalid scope, plus a `LogEntry`
    `pre_save` guard that rejects entries without `tournament_id`;
  - a test that iterates auditlog's registry and asserts every registered model
    has a resolver, plus the manual-only `log_create` sources (e.g. capability
    token revocation, `soccer/views/match_edit.py:~415`, logs an unregistered
    model);
  - mutations and their audit writes inside `transaction.atomic()` so a failed
    resolution rolls the change back.
- **Index** the JSON key with an expression index that matches the query the
  view actually issues, on both Postgres (prod) and SQLite (tests).
- **No backfill.** Entries recorded before this ships have no `tournament_id`
  and are not shown. The `pre_save` guard applies only to new entries.
- **Moving between tournaments** is not something the app does; it isn't
  supported. If an object's tournament would change, raise rather than guess.

### Coverage

Already audited: Tournament, League, Stage, Team, StageEntry, StageRound, and the
soccer models registered in `soccer/models/__init__.py`. Add:

- `Referee` (`tournament`), `RefereeLeagueEligibility`, `RefereeAvailability`,
  `RefereeTeamConflict` (via `referee__tournament`). Referee models live in
  `soccer/models/referee.py`.
- `RescueRun` (`rescue/models.py:206`, via its stage/league path), and other
  rescue models whose edits matter in a dispute (builder to pick; at least runs
  and maps).
- **Bulk writes that bypass signals** (`queryset.update()`, `bulk_create()`,
  `bulk_update()`) on any audited model must be recorded too, through one
  shared "record this bulk change" helper rather than ad hoc `log_create` calls.
  Known cases: drag-to-reorder (`core/views/ordering.py:32-39`), rescue run
  import (`rescue/views.py:~960`). There are ~67 bulk-write call sites across
  core/soccer/rescue; the builder inventories which touch audited models.

### Who did it

- Logged-in users: their email (auditlog's actor, from `AuditlogMiddleware`).
- Referee-app submissions (`soccer/api/views.py`, authenticated by
  `MatchCapabilityToken`): shown as
  **"Referee app link for <match code> (issued by <creator>)"**. The API already
  records `token.created_by` as the actor (`soccer/api/views.py:~319`); it
  additionally stamps the token (e.g. `additional_data["via_token"]`) so the
  Activity view can tell an app submission from the creator's own edit.

### The page

- URL `/t/<slug>/activity/` (issue said `/audit/`; "Activity" is the user-facing
  name). New sidebar item "Activity", visible to hosts only.
- Access: hosts of **this** tournament (`HostRequiredMixin` /
  `can_edit_tournament`). Everyone else gets the standard denial (private
  tournament: 404 for non-members, as the issue requires).
- Newest first, paginated. Columns: When, Who, What (kind + object label +
  created/updated/deleted pill), Change (field: old → new, readable field labels
  and values, e.g. "score home 2 → 3").
- Filters: Who, What (kind of object), From/To date. "Clear".
- **Download CSV** exports exactly the filtered rows.
- See mockup screen 1.

## Part 2: Referee import (#43)

Mirrors the existing team import (`core/views/team_import.py`,
`core/csv_import.py`, `templates/team/import_*.html`): upload → preview →
confirm, preview held in the session.

- Entry: "Import CSV" button next to "New referee" on the Referees list. Host-only.
- Input: a CSV file, or a JSON file (array of objects with the same keys) via the
  same upload field. The issue's `Content-Type: application/json` POST variant is
  replaced by the file upload.
- Columns: `first_name`, `last_name` (required), `active` (yes/no, blank = yes),
  `position`, `eligible_leagues` (league codes, comma-separated),
  `available_windows`, `cannot_host` (team names, comma-separated).
- **Availability format (readable):** `2027-03-20 09:00-17:00`, several
  separated by `;`, overnight as `2027-03-20 22:00 - 2027-03-21 02:00`.
  Interpreted in the tournament's time zone. Strict parsing; anything else is a
  row error. Same validation as `RefereeAvailability.clean()` (in tournament
  dates, end after start).
- Upload page: short explanation, a **"Download a ready-made template"** button,
  and a collapsed "What goes in each column" guide with friendly names. No raw
  column list or CSV text on the page (user disliked it). See v2/v3 upload screen.
- **Errors:** any error row blocks the whole import (as the team import does).
  Each error is shown under its row with a clear message (unknown league code,
  unknown team, bad time window, duplicate name inside the file…).
- **Existing referees** (same first + last name in this tournament):
  - Preview marks them "Overwrite" and shows a yellow box listing each one with
    what changes (leagues, windows, can't-referee teams) and a warning that data
    added by hand and missing from the file will be removed.
  - The Import button is disabled until "Yes, overwrite these N referees" is
    ticked. The server enforces the tick, not just the browser.
  - Overwrite **replaces** eligibility, availability and conflicts with the
    file's contents.
  - *(Builder's call, accepted)* Matching ignores case and repeated/edge
    whitespace but not accents ("jonas  weber" = "Jonas Weber" ≠ "Jonas Wéber").
    A row matching two existing referees is a row error. Overwrite keeps fields
    the file doesn't carry (`notes`, linked login `user`); a blank `position`
    clears it, so the referee ends up exactly as the row says.
  - **Existing match assignments (user decision: block).** If an overwrite would
    make any existing `MatchReferee` assignment invalid under
    `MatchReferee.clean()` rules (inactive, no covering availability window, not
    eligible for the league, conflict with either team), that row is an error
    naming the affected matches, e.g. "Mia Schulz is assigned to IR#1:3 but would
    no longer be eligible for IR". The host unassigns first, then re-imports.
- The whole import is one transaction and goes through the audit helper, so
  every created/updated referee shows in Activity.

## Part 3: Saved filters (#263)

- **Store:** a small per-user preference model keyed by (user, tournament, list
  key) with a JSON value and an updated timestamp. Generic enough for NAV-10 /
  NAV-12 to reuse; this bundle only uses it for filters.
- **Behaviour:** automatic. Changing a filter updates the list straight away and
  saves it. There is no Save button. On the next visit (reload, next day, after
  logout/login), the saved filter is applied.
- **Making it obvious (user asked for this to look nice):** when a list opens
  with a restored filter, the filter bar is tinted and shows
  "↺ Showing your saved filter · from <relative time>", one chip per active
  filter (each removable with ×), and a prominent "Clear filters" button. Fields
  in use are highlighted. A small orange dot on the sidebar item marks lists
  that have an active filter. With no filter, the bar is plain. See v4 screens.
- **Referees filters:** league, name search, active status.
- **Teams overview filters:** league, name search, country, and **inspection
  status today** (passed / failed / not inspected / not passed). Inspection is
  shown only when the chosen league is a soccer league with inspection set up;
  hidden for "All leagues" and rescue leagues. *(Builder's call, accepted)*
  The Teams overview is public but inspection data is editor-only, so the
  inspection filter is shown to editors and hosts only. Status comes from the
  existing `team_inspection_statuses()` in `soccer/inspection.py`. Other filters relevant to a sport
  may be added on the same terms (shown only where they make sense).
- Filters work with JavaScript (instant update) and degrade to a normal GET form
  without it. Saved filters that point at something deleted (e.g. a league) are
  dropped silently.

## Delivery

- One branch / one PR (`feat/host-power-tools`), demoable as a whole.
- Commit per issue, with the audit-scoping foundation as its own first commit:
  1. audit helper + tournament stamping + coverage + bulk-write recording,
  2. Activity page (#40),
  3. referee import (#43),
  4. saved filters (#263).
- Before the PR: Codex second opinion; after opening it and after later code
  commits: review-anvil-improve-pr.

## Left to the builder

- Exact names of the helper, preference model, URLs and templates.
- Page size, CSV column set, how field names/values are humanised.
- Which rescue models beyond runs and maps to register.
- How the bulk-write helper records changes (one entry per row vs one summary
  entry), as long as each change is visible and tournament-scoped.
- Front-end mechanics of instant filtering (existing vanilla JS style, no new
  framework).
