# Referee app → scoreboard final-result API — design

**Issue:** #31 (`/api/v1/` placeholder — currently empty)
**Related repo:** `soccer-referee-app` (Flutter/Dart, offline-first, native mobile)
**Depends on:** #16 (auth/scopes), #9 (Match model & state machine), #27 (result CAS/409 UX)
**Spec anchors:** §5.2 state machine, §10.5 concurrency model

## 1. Purpose

The RCJ Soccer referee app (Flutter) runs on a referee's device at the pitch.
Today it publishes the **live** score/time over MQTT (HiveMQ) for public display
boards and pulls match metadata over plain HTTP from a third-party feed
(catigoal.com). It has no link to this scoreboard — the system of record — so a
human Editor must re-key every final result by hand.

This design lets a referee — logged into `scoreboard.junior.robocup.org` on their
own phone as an Editor/scorekeeper — open *their* match page and tap a **per-match
deep link**. Because the browser session is already authenticated, the server
mints a short-lived capability token **as that referee** and the App Link hands it
to the Flutter app on the same device. The app auto-configures the match screen
(teams, sides, venue, timing) and submits *that match's* final result — once — at
FullTime. The live MQTT mirror is untouched.

The referee is therefore both the authenticated `User` who creates the token and
the person at the pitch, so attribution is direct (no host-as-proxy), the
browser→app handoff is same-device (no QR or cross-device coordination), and the
token is minted-on-tap and spent minutes later (so its validity window is tight).

Three properties are load-bearing:

1. **Safe by construction.** The token names exactly one match, so a write can
   only ever land on that match — wrong-match submission is structurally
   impossible. The token is short-lived, single-result, and revocable.
2. **Idempotent under retry.** The app's offline outbox *will* re-send; a replay
   of an already-applied final must return the original success, not a conflict,
   and must never clobber a result a Host entered by hand.
3. **Simple to operate and to build.** No new web framework; reuses the existing
   result-commit path; the referee does zero manual match setup; there is no
   long-lived device credential and no device-token admin surface to maintain.

## 2. Locked decisions

- **Final result only.** One write at FullTime. The live mirror stays on MQTT and
  is out of scope here.
- **Per-match capability token**, one link per match, generated *by the referee's
  own authenticated web session* when they open their match page. Narrowest scope;
  no persistent credential lives on the device.
- **Referees are authenticated users.** Each submitting referee logs into the
  scoreboard (existing magic-link/sesame flow) and holds an Editor membership
  (`can_enter_results`) on the tournament. This is the new operational dependency
  the design takes on, and it is what makes per-referee attribution honest.
- **Delivery via deep link / App Link, same-device.** The authenticated phone
  browser hands the token to the app on the same phone; no QR/cross-device step.
- **The handoff sets up the match in the app** — teams, sides, venue, timing,
  `match_code`, current `version` — so the referee does no manual configuration.
- **Actor identity = the referee who created the link.** The referee is an
  authenticated `User` (Editor) who generated the token from their own session, so
  `reported_by` and the auditlog actor are the actual on-field submitter —
  attribution is direct, with no host-as-proxy. `can_enter_results()` is unchanged.
  The domain `Referee` (`soccer/models.py:1133`) has no linked `User` and is not
  used for attribution; it may still be stamped into the result comment.
- **Hand-rolled API, inside the soccer app.** The endpoints are purely
  match/soccer-domain, and `rcj_scoreboard/urls.py:20` already reserves the
  `/api/v1/` mount for `soccer.urls_api`. So the API lives in the soccer app — a
  `soccer/api/` package (shared auth/parse/response helpers + views) and
  `soccer/urls_api.py`, models in `soccer/models.py` — not a new top-level app and
  not DRF (over-engineered for ~3 endpoints in a repo with zero REST today), and
  not copy-pasted one-off views.
- **Soccer is mounted under a prefix, not at the `/api/v1/` root.** The soccer
  URLconf is included at `/api/v1/soccer/` (namespace `soccer_api`), so the soccer
  app never owns the whole `/api/v1/` namespace — a later `core`/`public` API
  slots in at its own `/api/v1/<app>/` prefix without touching soccer routing.

## 3. Scope

**In scope:**

- Token-authenticated JSON routes under `/api/v1/soccer/`, served by a new
  `soccer/urls_api.py` (namespace `soccer_api`) and a `soccer/api/` package. The
  root mount in `rcj_scoreboard/urls.py:20` is wired to `path("api/v1/soccer/",
  include("soccer.urls_api"))` (with `app_name = "soccer_api"` declared inside
  `soccer/urls_api.py`) — a prefix, so `/api/v1/` stays free for future per-app
  includes (`/api/v1/core/`, `/api/v1/public/`) — and its stale "Replace with DRF
  URLconf" comment is corrected. No new `INSTALLED_APPS` entry — the models live in
  the soccer app. This matches the repo convention "root owns the major namespace,
  apps own the subtree below" (`/accounts/`, `/t/<slug>/` in `urls.py:24-26`).
- A `MatchCapabilityToken` model: `selector` + `verifier_hash` (split token), FK to
  the one `Match`, FK to the creating `User`, `expires_at`, `consumed_at`,
  `revoked_at`, `created_at`.
- A server-side `ResultSubmission` idempotency record keyed by
  `(token, idempotency_key)`.
- A bearer-token auth helper (CSRF-exempt, physically separate from session
  views), with failed-auth rate limiting via the existing `django-ratelimit`.
- A referee-facing web action on the match page: "Open in referee app" →
  generates a token as the logged-in referee and returns the same-device App Link.
- Android App Links / iOS Universal Links verification files served by the
  scoreboard domain (`assetlinks.json` / `apple-app-site-association`).
- Reuse of `commit_match_result_cas()` / `shadow_validate_match_payload()` for the
  write — same invariants, same auditlog, same 409 semantics as the form.
- Tests: auth (valid/expired/revoked/consumed), match auto-config payload,
  happy-path write, stale-version 409, terminal 409 (Host-completed-first),
  idempotent replay, single-use enforcement.

**Accepted limitation:** minting authority is tournament-wide, not per-assignment.
`can_enter_results` cannot prove the user is the referee assigned to *this* match
(`Referee` has no linked `User`), so any Editor in the tournament may mint a token
for any SCHEDULED match in it — the same blast radius as today's form. The per-match
scoping that matters lives in the *token*, not the minting gate.

**Out of scope:**

- A `User`↔`Referee` assignment gate (would narrow minting to the assigned referee;
  deferred — needs a referee-account model that doesn't exist yet).
- The app's MQTT mirror of the live score. Live events to the scoreboard: §4.2a.
- Changes to the existing session+CSRF form endpoints.
- Flutter app implementation (specified at the interface level only, §8).
- A general public read API and any per-device/long-lived token model.

## 4. API surface (`/api/v1/soccer/`)

All routes require `Authorization: Bearer <token>` (the per-match token). All are
CSRF-exempt and live in `soccer/api/`, never mixed with the session views. There is
**no match-list endpoint** — the token already names the match.

### 4.1 `GET /api/v1/soccer/match`

Returns the single match this token authorizes, with everything the app needs to
auto-configure its screen.

- Resolves the token → its `Match`. No `match_code` in the URL; the token is the
  selector. A token for a match no longer SCHEDULED still resolves but the body
  carries `status` so the app can warn.
- Re-checks authorization at *use* (not just creation): `token.created_by.is_active`
  and `can_enter_results(token.created_by, tournament)` must still hold (see §5.1).
- Response uses fields that actually exist in this repo: `match_code`,
  `home_team`/`away_team` names, side order, `venue` short name, `scheduled_start`,
  legacy `duration_seconds` as the scheduling-slot duration (`Match.duration` with
  fallback to `ScheduleTemplate.default_match_duration`), explicit
  `slot_duration_seconds`, `period_duration_seconds`, `half_time_duration_seconds`,
  `play_duration_seconds`, tournament `timezone`, `version`, `status`. The
  referee app uses the explicit period/half-time fields for its live clock and
  keeps the legacy `duration_seconds` fallback only for older scoreboard servers.
- Additive, non-breaking extensions to the same payload (later issues, keys always
  present so the app parses them unconditionally):
  - `home_module_macs`/`away_module_macs` (#70) — per-side comm-module MACs indexed
    by robot number for BLE auto-pairing; `[]` for an unresolved side or a
    non-inspectable league. See `_team_module_macs` in `soccer/api/views.py`.
  - `home_inspection_status`/`away_inspection_status` (#112) — each side's soft
    inspection status for the **current competition day** (today in the tournament
    timezone, `soccer.inspection.tournament_today`), one of `"ok"` (every fielded
    robot cleared today), `"failed"` (all inspected today, ≥1 FAIL), or `"missing"`
    (no profile/robots, an uninspected fielded robot, or an unresolved side). Passes
    through `soccer.inspection.team_inspection_status`; see `_team_inspection_status`
    in `soccer/api/views.py`.
  - `home_team_notes`/`away_team_notes` (#141) — strings for referees, newest
    review first. Only the notes a soccer manager confirmed for that team
    appear. The original comments stay on the matches where they were made.
    A side without notes, an unresolved side or a match with a result gets
    `[]`. Inspection conditions keep their own fields and confirmation flow.
  - `home_team_id`/`away_team_id` (#141) — each side's team id, `null` for an
    unresolved side. The app sends them back in `comment_teams`.
  - `home_inspection_notes`/`away_inspection_notes` (#112) — the free-text
    inspection notes recorded for that side's fielded robots on the same **current
    competition day**, as a list of `{"robot": <number>, "note": <text>}` objects
    ordered by robot number. Only fielded robots (`number <= robots_per_team`) with
    a non-empty note contribute an entry; `[]` for an unresolved side, a
    non-inspectable league, or a day with no notes. Companion to
    `*_inspection_status` so the referee app can show *why* a side is flagged.
    Passes through `soccer.inspection.team_inspection_notes`; see
    `_team_inspection_notes` in `soccer/api/views.py`.
  - `home_inspection_robots`/`away_inspection_robots` (#112) — per-**robot**
    inspection for the current competition day: a list of `{"robot": <number>,
    "status": "ok"|"cleared"|"failed"|"missing", "note": <text>}`, one entry per fielded
    robot (`number <= robots_per_team`) ordered by number. `status` uses the
    vocabulary of `_inspection_status`, plus `"cleared"` (#735): an `"ok"` robot whose
    Conditional had its conditions met or was cleared, which the team-level status still
    counts as `"ok"`. A not-yet-minted robot reads `"missing"`.
    `note` folds in the per-robot comment (`""` when none). `[]` for an
    unresolved side or a non-inspecting league. The team-level `_inspection_status`
    / `_inspection_notes` keys are retained unchanged for existing consumers. See
    `team_inspection_robots` / `_team_inspection_robots`.
  - `*_inspection_status` can also be `"conditional"` (#380): every fielded robot is
    recorded and at least one has an open Conditional (worse than `"ok"`, better than
    `"failed"`).
  - `home_inspection_conditions`/`away_inspection_conditions` (#380) — the open
    conditions of that side's blocked robots: `[{"id", "robot", "text", "met"}]`. An open
    Conditional carries over from earlier days until its conditions are all met, the
    soccer committee clears it, or the robot is inspected again.
  - `blocked` / `block_message` (#380) — checked **before kick-off**. A Conditional
    blocks only that robot; `blocked` is true only when no fielded robot of a team can
    play. `block_message` names the robots that must not play (`""` when none). The
    server never refuses a score because of it; a team that cannot meet its conditions
    forfeits. A result response may carry `inspection_warning` (same text).

  - Inspection modes (#403): the per-league profile's "Inspection required" setting is
    `once`, `daily` or `every_game` (the default for soccer leagues; Rescue and OnStage
    profiles default to `daily`). The payload carries `inspection_mode`
    (`null` without a profile), `{side}_can_play`, and per robot `can_play`, `needs`
    (`inspection`, `inspection_today`, `failed`, `conditions`, `pregame_inspection`) and
    `pregame_inspected` (`null` outside `every_game`). All of it is computed for the
    **match's** date, not today. `*_inspection_status` can also be `"pregame"`.

  - `inspection_notices` (#403): the texts of the hosts' active inspection notices for the
    match's league (`[]` when there are none), for the referee to read out at the table. They
    are written on the inspection items page of #379.

  - From #403 the pre-kick-off gate (`blocked`, `block_message`, `*_inspection_conditions`)
    comes from the same resolver: a robot is also blocked by a missing, stale (daily mode) or
    failed inspection, or by no inspection recorded for this match (every-game mode); the
    reason per robot is in `needs`. Only conditions can be confirmed through
    `match/conditions/`; the others are fixed at the inspection desk.

  - What each mode means (#403): the default is `every_game`, so a robot without an inspection
    for the match shows as blocked until it is inspected (a score is still never refused). `once` counts a robot's latest inspection for the whole
    event; `daily` needs one on the match's day; `every_game` needs a full inspection
    recorded for that match (`pregame_inspected`), made at the inspection desk or from the
    match page's "Inspect robot N now". The block is a pre-kick-off gate, not a score
    refusal; a team that cannot play forfeits.

### 4.1a `POST /api/v1/soccer/match/conditions/`

Body: `{"conditions": [id, ...]}`, ids from `*_inspection_conditions`. Marks those
conditions met (by the token's creator, via `"app"`); ids that are not open conditions of
this match's two teams are ignored. Once every condition of an inspection is met it is
cleared. Answers `200 {ok, confirmed, <the conditions/blocked fields>}`, `401`, `409
terminal` (match no longer scheduled), `422`, `423` (archived). Idempotent; it does not
use up the token.

### 4.2 `POST /api/v1/soccer/match/result`

Body: `{home_goals: int, away_goals: int, version: int, idempotency_key: str,
comment?: str}`. The match is taken from the token, **not** the body or URL.

Optional `device_submitted_at` (ISO-8601 with an offset, e.g. `2026-11-03T14:05:09+01:00` or
`...Z`): the referee device's own clock at the moment of sending. It is stored as
`Match.device_submitted_at` next to the server's `reported_at`, and shows in the match's audit
entry. A missing, naive (no offset) or unparseable value is ignored, never an error, and the
field is not part of the idempotency hash. Older app versions need not send it.

Optional `comment_teams` (#141): a list of the team ids (`home_team_id`/`away_team_id`) the
comment is about. The soccer committee's review starts a note from the comment for those teams
only. Anything other than a list of integers is a `422` (`"must be a list of ids"`); ids of
teams not in the match are ignored, and an empty comment marks no team. Each result write
replaces the marks, so a client that sends none marks no team. A non-empty `comment_teams`
(deduplicated and sorted) is part of the idempotency hash, so a retry with the same key must send
the same marks or gets the `409` for key reuse. An empty or missing list hashes the same as a
request without the field, so hashes stored before the field existed still match.

**Important constraint discovered in the code:** `commit_match_result_cas()` opens
its *own* `transaction.atomic()` over the match update + auditlog
(`soccer/views.py:96`), and `resolve_downstream_placeholders_best_effort()`
explicitly assumes "the caller has already committed its CAS write"
(`soccer/services/match_writes.py:53`). So we **must not** wrap the CAS in an outer
transaction (that would demote its commit to a savepoint and break the propagation
contract). Idempotency durability therefore comes from a *recognize-our-own-write*
rule, not from one giant transaction.

Write path:

1. **Recheck auth at use.** `token.created_by.is_active` and
   `can_enter_results(token.created_by, tournament)` must still hold; otherwise
   `401`. (A revoked Editor must lose the token before its TTL expires.)
2. **Idempotency lookup.** If a `ResultSubmission` for `(token, idempotency_key)`
   exists, return its stored status + body verbatim (replay → original response).
   If the *same* key arrives with a different `request_hash`, return `409`
   `{reason: "idempotency_key_reused"}`.
3. **Attempt the CAS** via `commit_match_result_cas()` with `actor =
   token.created_by` and the body `version`; the match is `token.match`, so scope
   cannot be subverted. Then let propagation run after it, exactly as the existing
   view does.
4. **On CAS success:** in a short follow-up transaction set `token.consumed_at`
   and insert the `ResultSubmission` (status + serialized body). Return `200`.
5. **On CAS miss:** refetch the row and classify (the existing helper can't — its
   `_conflict_response()` always says `conflict`, `soccer/views.py:894`):
   - **Recognize our own write:** if the match is now `COMPLETED` with goals equal
     to this request and `reported_by == token.created_by`, a prior attempt of
     *this* submission already succeeded (e.g. we crashed before step 4). Backfill
     the `ResultSubmission`/`consumed_at` and return `200`. This is what makes the
     idempotency guarantee hold across a mid-write crash *without* an outer
     transaction.
   - Else if `status != SCHEDULED` → `409 terminal` (**a Host completed it by hand
     first**).
   - Else (still SCHEDULED, version differs) → `409 conflict`.

Responses — the API defines its **own** JSON contract (the existing grid view's
terminal response is just `{ok, reason, edit_url}`, `soccer/views.py:831`, which is
too thin for the app):

- `200` `{ok: true, ...new state incl. version}` on commit (or recognized replay).
- `409` `{ok: false, reason: "conflict", current: {status, home_goals, away_goals,
  version}}` on stale version while still SCHEDULED.
- `409` `{ok: false, reason: "terminal", current: {status, home_goals, away_goals,
  version, reported_by}}` if no longer SCHEDULED. The app parks the outbox item as
  a conflict for the referee; it must **not** auto-refetch and resubmit.
- `422` `{ok: false, reason: "invalid", errors: {...}}` on bad payload.
- `401` on missing/invalid/expired/revoked token or revoked Editor membership.
- `409` `{ok: false, reason: "idempotency_key_reused"}` (see step 2).
- `409` `{ok: false, reason: "consumed", current: {...}}` when the link was already used for a
  result and the key is new.
- `423` `{ok: false, reason: "archived"}`, `429` `{ok: false, reason: "rate_limited"}`.

**Kept refusals (2026-12-31).** A refused result does not stay on the phone alone. The server
keeps it (§5.3) and adds `"kept": true` to the refusal. The status and the `reason` do not change:
older app versions stop resending on `409` and would go on retrying on a `202`. Kept are
well-formed submissions of a genuine link that were refused with `terminal`, `conflict`,
`consumed`, `invalid` because of the match (a knockout draw, a cancelled or forfeited match), or
`unauthorized` because the link had expired but still takes live events (until the end of the
tournament's day it was made on). A kept `409` and `422` has `current`, so the app can show both
scores:

```json
{"ok": false, "reason": "invalid", "errors": {"__all__": ["…"]}, "kept": true,
 "current": {"status": "scheduled", "home_goals": null, "away_goals": null, "version": 3}}
```

A `401` never says anything about the match. For an expired link it is
`{"ok": false, "reason": "unauthorized", "kept": true}`.

Without `kept`, nothing was kept, and a `422` has no `current`: a revoked link, a person who lost
the right to enter the result, an archived tournament, a malformed body (which includes a NUL
character or a lone surrogate in `idempotency_key` or `comment`), or a key that was used
with other scores or for a saved result. The server keeps the newest 20 undecided results of a
link; the oldest makes room. After the link has expired it takes 5 more in the same way, and cuts
their comments to 500 characters. A retry with the same key adds no second row and gets the same answer. A corrected result needs a
new key. It then replaces the earlier one of the same link as the one the committee is asked
about; if it is accepted, nobody is asked. Accepting it settles only what the server had received
before the accepted result was reported (`reported_at`): a result that came in after it stays
waiting, also when a crash or a slow request records the accepted one late.

### 4.2a Live events: `POST /api/v1/soccer/match/events/`, WebSocket `/api/v1/soccer/match/live/`

Both take the same signed batches (`docs/ai/08_LIVE_EVENTS.md` in the referee app). The
WebSocket reads the token from the `Authorization` header of its handshake and answers each
text message with one JSON message, in order: `"type": "ack"`, or `"type": "error"` with the
`reason` the HTTPS answer has, after which the server closes the socket. `rate_limited` has
the seconds to wait in `retry_after`. A message above 1 MB closes the socket with code 1009, a
server error with 1011, a restart with 1012, each without a JSON message. 30 s without a
message also close it.

A match keeps at most 1,000 events, whatever link they come with. A new event beyond that is
answered `rejected` with the reason `match_full` in the ack, and that is final like the other
reasons. A repeat of a kept event is still a `duplicate`, and the heartbeat still moves the
clock. Each web process takes at most 200 phones on the WebSocket, and at most 50 from one
address. A phone that gets no place has its handshake refused and sends over HTTPS.

### 4.3 Link generation (session-authed web action)

On their match page, a referee (an authenticated Editor with `can_enter_results`)
taps "Open in referee app." Minting a bearer credential is a state-changing side
effect, so it is a **CSRF-protected `POST`** (the existing write forms are CSRF
forms, `templates/soccer/match_edit.html:22`, and CSRF middleware is active,
`settings.py:74`) — never a GET, which a top-level navigation could forge. The
authorization for *minting* is tournament-wide, exactly like the existing form:
`can_enter_results` does not (and cannot) prove the user is the referee assigned to
*this* match, because `Referee` has no linked `User` (`soccer/models.py:1132`). We
accept that any Editor in the tournament may mint a token for any SCHEDULED match
in it (§3) — the per-match safety lives in the token, not the minting gate.

The server records `created_by = request.user`, stores only the token's hash, and
returns the App Link `https://<host>/r/<token>` with `Cache-Control: no-store` and
`Referrer-Policy: no-referrer`, which the same-device browser hands to the app.

**The `/r/<token>` route** must: serve over HTTPS only; carry the same no-store /
no-referrer headers; redact the token from Django/gunicorn/reverse-proxy access
logs (path-based secret); and, when the app is not installed, fall back to a store
link or a short instructional page rather than echoing the token into a page the
browser caches or indexes.

## 5. Data model

### 5.1 `MatchCapabilityToken`

- `selector` (indexed, public) + `verifier_hash` — a split-token scheme: the link
  carries `<selector>.<secret>`. Look the row up by `selector` (indexed, so the
  query is fast and not itself secret-dependent), then **constant-time compare** a
  hash/HMAC of `secret` against `verifier_hash`. (A single `token_hash` you both
  index *and* "constant-time compare" is contradictory — the index lookup already
  leaks match/no-match timing; the selector/verifier split fixes that.)
- `match` (FK → `Match`, `on_delete=CASCADE`) — the sole authorized match. If a
  Host regenerates/deletes fixtures after links are issued, the token dies with
  its match row and resolves to `401` — the app has no code/time/team discovery
  fallback and fails closed (see §6).
- `created_by` (FK → `User`) — the referee (an Editor) who tapped the link;
  becomes `reported_by` / auditlog actor. Must hold `can_enter_results` on the
  match's tournament at creation **and at every use** (see below).
- `expires_at` — short TTL covering one match's lifecycle: from the tap (just
  before kickoff) through FullTime plus an offline-retry buffer. A few hours,
  **not** a day; a day was only needed by the abandoned pre-printed-QR delivery.
  Make it a single tunable constant (default e.g. 3h) rather than per-match config.
- `consumed_at` (nullable; set on the first successful COMPLETED write)
- `revoked_at` (nullable)
- `created_at`

Auth on **every** request = look up by `selector`, constant-time-compare the
`verifier_hash`, then `revoked_at IS NULL`, `expires_at > now`, and — re-checked at
use, not just creation, mirroring how `EditorRequiredMixin.dispatch()` re-runs
checks per request (`core/mixins.py:128`) — `token.created_by.is_active` and
`can_enter_results(token.created_by, tournament)`. No new branch in
`core/scopes.py:25`: the principal is the real `created_by` user.

### 5.2 `ResultSubmission`

- `token` (FK → `MatchCapabilityToken`)
- `idempotency_key` (str)
- `request_hash` (hash of the normalized payload)
- `response_status` (int), `response_body` (JSON)
- `created_at`
- Unique constraint on `(token, idempotency_key)`.

A `ResultSubmission` row is written only **after** a CAS success (or a recognized
own-write replay) — there is no "pending" state, because the recognize-our-own-write
rule in §4.2 reconstructs the success after a crash rather than relying on a durable
pending claim. A row therefore always records a real, applied result.

### 5.3 `KeptResult` (2026-12-31)

A refused submission (§4.2, Kept refusals): match, link, who sent it, the teams the match had,
goals, comment and the teams it is about, confirmations, `device_submitted_at`, `received_at`, the
key, why it was refused, its state, and who decided it and when. It is written in a transaction of
its own after the refused write, so it survives that one's rollback. Unique per link and key.
`actual_modules` is not kept.

- `waiting`: the newest of its link. It is a to-do for the Soccer committee while the match has no
  result or another one. On the match page they use it as the result or keep the saved one. It
  cannot be used if the teams of the match were changed since the referee opened it (a team
  deleted since counts), or if it would send another team on to a later match that is over or
  cancelled.
- `earlier`: the same link sent another result later.
- `same`: equal to the official result, when it came or once somebody entered it. Nobody is asked.
  Equal means the same goals for the same home and away team, and no team changed after the link
  was made: the same digits for swapped sides are the opposite result.
- `used`, `set_aside`: decided.

Using a kept result over a saved one tells the person who entered the replaced one, as reopening a
match does.

Deleting the match deletes its kept results; the audit log keeps what they said. The "Delete all
matches" page of a stage says how many of them still wait for a decision. Deleting the
referee's account deletes the link but not the kept result.

## 6. Reliability story

- **Outbox (app side).** On FullTime the app enqueues the final with a stable
  `idempotency_key` (generated once, persisted), retrying on connectivity. The
  server only has to honor the key.
- **CAS ≠ idempotency.** `version` guards against *stale* overwrites;
  `ResultSubmission` guards against *re-applying* a success. Both are needed.
- **Late final vs. manual Host entry.** Host-by-hand completion wins. The app's
  late write hits a terminal `409`, parks as a conflict for human review, is kept for the
  committee (§5.3), and never clobbers. This is the deliberate, safe failure mode.
- **Single-use token.** `consumed_at` makes a token good for one official result;
  unused tokens lapse at `expires_at`. A replay of *that same* submission still
  succeeds via the idempotency record.
- **Crash-safe idempotency without an outer transaction.** The CAS commits on its
  own (its helper owns the transaction, and propagation must run *after* that
  commit), so we cannot wrap it. Instead, a retry after a mid-write crash hits the
  CAS-miss path and the *recognize-our-own-write* rule (§4.2) — match now COMPLETED
  with our goals and our `reported_by` — reconstructs the `200` and backfills
  `consumed_at` + `ResultSubmission`. Concurrency on one token is bounded by the
  match-row CAS (only one write at a given `version` wins); the loser is classified
  terminal or conflict.
- **Fixture regeneration invalidates links.** Tokens FK a concrete `Match` row
  (`on_delete=CASCADE`); if a Host regenerates fixtures, outstanding links stop
  working (401) by design — the referee re-opens a freshly issued link.
- **Propagation failures.** Unchanged: the feeder write commits even if downstream
  placeholder propagation fails (`soccer/services/match_writes.py:50`), with
  `propagation_failed: true` in the response. The app treats `200 +
  propagation_failed` as success.

## 7. Security

- **App Links / Universal Links for external entry; custom scheme for the
  same-device handoff button.** Verified https links (hosted `assetlinks.json` /
  AASA) prevent another app from claiming the scheme and intercepting the token,
  and remain the path for QR scans, Messages, and email. **Revision
  (soccer-referee-app#57):** the *handoff page's* primary button cannot use the
  Universal Link — iOS deliberately suppresses Universal Links tapped from a page
  already on the same domain, so on iPhone the link only ever opened the landing
  page, never the app. The button therefore uses the custom scheme
  `rcjrefmate://r/<token>` (`settings.REFEREE_APP_DEEPLINK_SCHEME`), which is
  exempt from the same-domain rule. Any server other than
  `settings.REFEREE_APP_DEFAULT_SERVER` adds its own address as
  `?base_url=<percent-encoded origin>`; the app asks before it switches server.
  The hand-off page's QR code holds `https://<server>/r/<token>/` on every server,
  because phone cameras do not open custom schemes. When the system does not open
  the app itself, that page shows the same custom-scheme button.
  The residual risk — a custom scheme is not
  domain-verified, so a malicious app already installed on the referee's device
  could register `rcjrefmate://` and receive the tapped link — is **accepted**:
  it is the same class as the "first bearer wins" property below and is bounded
  by the same compensating controls (tight TTL, single-use `consumed_at`,
  `revoked_at`, fail-safe host-override, `no-store`/`no-referrer`), plus the tap
  happens same-device on the referee's own phone. The https link stays on the
  page as the secondary "open in browser" fallback (and the not-installed path).
- **"First bearer wins" is an accepted property, not a solved one — but its window
  is small.** Unlike the SESAME magic link, which binds the URL token to a browser
  session (`core/auth_views.py:128`, `SESAME_*` in `settings.py:145`), a capability
  link has *no* device/session binding: anyone who obtains the link before the
  referee submits can post that match's official result. Because the token is
  minted on the referee's own tap, handed same-device browser→app, and spent
  minutes later at FullTime, that pre-use window is naturally short. We accept the
  residual risk for a low-stakes, revocable, fail-safe capability and compensate:
  - **Tight TTL** (`expires_at` ≈ one match's lifecycle, a few hours) — the
    dominant mitigation. No day-long links.
  - **`Cache-Control: no-store` + `Referrer-Policy: no-referrer`** on the
    generation response that returns the token.
  - **Access-log redaction** for `/r/<token>` (and the API routes) so the secret
    is not persisted in proxy/server logs.
  - **HTTPS-only** in production (already the posture).
  - **Revocation** (`revoked_at`) for a link known to have leaked.
- Tokens stored as `selector` + `verifier_hash`; the raw secret is encoded into
  the link once and never persisted (§5.1).
- CSRF-exempt only on the bearer-token `soccer/api/` routes; never shared with a
  session view.
- Failed-auth throttling via `django-ratelimit` (already a dependency).
- Auditlog records `token.created_by` as actor — the referee themselves, who is an
  authenticated `User` and the on-field submitter. Attribution is direct and
  honest; the assigned `Referee` may still be noted in the comment.

## 8. App-side interface (informative, not built here)

In `soccer-referee-app`: register the App Link / Universal Link, an intent handler
that extracts the token and calls `GET /api/v1/soccer/match` to auto-fill the
match screen, a persisted outbox for the FullTime `POST /api/v1/soccer/match/result`, and
conflict surfacing on `409`. No changes to the MQTT/BLE live paths.

## 9. Testing

- Auth: valid, missing, malformed, expired, revoked, already-consumed; wrong
  `verifier` for a valid `selector` → 401 (constant-time path).
- Auth recheck-at-use: token whose `created_by` was deactivated / lost Editor
  membership after minting → 401 on both GET and POST.
- Minting: link generation is POST-only; a GET to the mint URL is rejected; CSRF
  token required.
- Auto-config: `GET /api/v1/soccer/match` returns the right teams/venue/`scheduled_start`/
  `duration_seconds`/timezone/version/status.
- Write: happy path → 200 + version bump + auditlog actor = token.created_by +
  token.consumed_at set.
- Concurrency/classification: stale version while SCHEDULED → 409 conflict;
  status flipped non-SCHEDULED (Host completed first) → 409 terminal with `current`
  incl. status/goals/version/reported_by; row untouched in both.
- Crash recovery: simulate CAS-committed-but-ResultSubmission-missing, then replay
  → recognize-our-own-write → 200 (not 409), `consumed_at` backfilled.
- Idempotency: replay same key → stored 200; same key + different payload → 409
  reuse error; second *distinct* submission on a consumed token → refused.
- App-link verification files are served and well-formed; `/r/<token>` sets
  no-store/no-referrer and falls back gracefully when the app is not installed.
