# Onboarding flow (#221)

**Status:** approved design (2026-09-30)
**Branch base:** `main`

## Problem

A first-time organizer (or volunteer) landing on the scoreboard gets a bare
"Sign in" button. After signing in, only region admins can create a
tournament; everyone else hits a 403 with no explanation. Once a tournament
exists, the host has to discover leagues, fields, referees, teams and stages
page by page, and referees can only be added by the host typing them in.

The goal of #221 is a setup flow that is self-explanatory enough that a new
organizer can get a tournament running without asking or answering many
questions.

Gaps in the current code that the design has to close:

- `verify_view` always redirects to `LOGIN_REDIRECT_URL`; `?next=` is dropped,
  so any "log in, then come back here" flow (organize, join link) breaks.
- `HomeView` already computes the public tournaments visible to an anonymous
  caller but the template never shows them.
- `tournaments_visible_to` ignores referee records, so a linked referee of a
  private tournament cannot see it (or their own `my-matches/` page).
- There is no tournament-wide daily time window; availability exists only as
  per-field / per-referee windows.
- No QR generation (only scanning via vendored `jsQR`).

## Decisions

1. **Who may organize.** Region admins and site admins create tournaments
   directly (unchanged). Anyone else signed in submits an *organizer request*
   for a region; a region admin of that region (or a site admin) reviews it on
   a prefilled create form and approves (tournament created, requester becomes
   Host) or declines.
2. **Self-joined referees start active.** The host can deactivate or delete
   them, and rotate or disable the join code.
3. **One daily time window** per tournament, overridable per league. Per-day
   variation (e.g. a setup-only first day) is a follow-up.

## Slices

Each slice is its own PR, in this order (5 is independent).

### 1. Landing pages + login `next`

- `login_view` accepts `next` (hidden field on the form, from `?next=`),
  validated with `core.nav.safe_next_url`, and stores it in the session under
  `login_next` next to the challenge. `verify_view` pops it and redirects
  there, falling back to `LOGIN_REDIRECT_URL`. An off-site `next` is dropped.
- Anonymous `/`: three cards — **Join a tournament** (join-code box once
  slice 4 lands; public tournament list now), **Organize a tournament**
  (login with `next=/tournaments/new/`), **Official duties** (login; copy says
  regional reporting is coming).
- Signed-in `/`: the same card row, role-aware ("Create tournament" for
  region admins, "Request to organize" for others), then the existing
  upcoming-matches and tournaments panels.
- `TournamentCreateView` for a signed-in non-admin redirects to the request
  page (slice 2) instead of a bare 403.

### 2. Organizer requests + setup checklist

- `OrganizerRequest(requester, region, name, slug, start_date, end_date,
  timezone, description, message, status[pending|approved|declined],
  decided_by, decided_at, tournament, created_at)`.
  At most one pending request per (requester, region, slug).
- `/tournaments/request/`: any signed-in user; same fields as the create form
  but with all regions offered, plus a free-text message. On submit, admins of
  the region get a `PendingToast` and a best-effort email.
- `/tournaments/requests/`: pending requests the caller can decide (region
  admin of the request's region, or site admin); also shown as a panel on
  home. `/tournaments/requests/<pk>/`: prefilled `TournamentCreateForm` (so a
  slug clash can be fixed) plus Approve / Decline. Approve creates the
  tournament and the requester's Host membership atomically; the requester
  gets a `PendingToast`.
- **Setup checklist** on the dashboard (host only, until every required step
  is done or the host dismisses it): Leagues → Time window → Fields →
  Referees → Teams → Stages, each linking to its page with ✓ / count.
  `core/setup_checklist.py::checklist(tournament) -> list[SetupStep]` is pure
  and unit-tested. `TournamentCreateView` redirects to the dashboard, where the
  checklist is the first thing shown.

### 3. League picker + time window

- `core/league_catalog.py`: the standard RCJ leagues (name, abbrev, app).
  Soccer leagues are selectable; Rescue / OnStage are listed disabled until
  their league apps exist.
- `/t/<slug>/leagues/select/` (host): a checklist of catalog leagues. Ticking
  creates the league (appended to the order); unticking deletes it only when it
  has no teams and no stages, otherwise it is shown locked. Custom leagues keep
  using `+ New league`.
- `Tournament.day_starts_at` / `day_ends_at` (`TimeField`, nullable, naive in
  the tournament timezone, both-or-neither, end after start). Settable on the
  create and edit forms.
- `League.day_starts_at` / `day_ends_at` nullable overrides with the same
  both-or-neither rule; `League.time_window()` resolves inheritance, like
  `League.scoring()`.
- Field list gets **Fill availability from time window** (host, POST): for each
  tournament day, creates a `FieldAvailability` for every field that has no
  window on that day yet. Idempotent.

### 4. Referee join link + QR

- `Tournament.join_code`: 8 chars from an unambiguous alphabet, unique,
  nullable (`NULL` = joining disabled). Host actions: enable/rotate, disable.
- `TournamentMembership.Role.REFEREE`: view-only. It widens
  `tournaments_visible_to` (all membership roles) but not
  `tournaments_editable_by` / `can_edit_tournament` / `can_enter_results`,
  which filter roles explicitly.
- `/join/` (code entry form) and `/join/<code>/` (root-level so the slug is not
  needed): login required via the slice-1 `next` round trip, rate limited per
  IP. The page shows the tournament name and a form (first name, last name,
  leagues). Submitting creates, in one transaction: the `Referee` linked to the
  user, `RefereeLeagueEligibility` rows, a REFEREE membership (unless the user
  already has a membership), and one `RefereeAvailability` per tournament day
  from the time window when one is set. Hosts get a `PendingToast`. A user
  already linked as a referee is sent to `my-matches/`.
- Host panel on the referee list: join URL, copy button, inline SVG QR
  (`segno`, pure Python), rotate / disable.

### 5. Format suggestions

- `soccer/format_suggestions.py::suggest_formats(n_teams, n_fields,
  available_minutes, slot_minutes) -> list[FormatSuggestion]`, pure. Candidates:
  single round robin; groups of 4–5 + single-elim top 4/8; Swiss with
  `min(ceil(log2 n) + 1, max_rounds_for(n))` rounds + single-elim top 8. Each
  suggestion carries its stage list, match count, pitch-minutes needed and a
  fits/doesn't-fit flag; results are ranked fits-first, then by matches per
  team.
- Shown on the league detail page to hosts once the league has ≥ 2 teams and
  no stages. **Apply** creates the suggested stages (with their
  `SoccerStageConfig`) in one transaction.

### 6. Volunteer requests

Unlike the join link (members only, joins at once), this is a public sign-up
that a host decides. Refereeing is the only volunteer role so far; other roles
are #189.

- `VolunteerRequest`: tournament, user, first/last name, preferred leagues,
  note, status (pending / approved / denied), `decided_by`, `decided_at`. At
  most one pending request per user and tournament (partial unique constraint).
- `Tournament.accept_volunteer_requests` (default on, in the edit form).
  Requests are open while it is on and the tournament is public and not
  archived; the dashboard then shows everyone a "Volunteer as a referee" panel
  with the link, a copy button and the QR code (shared `qr_svg`).
- `/t/<slug>/volunteer/`: login required (the tournament `next` round trip);
  a private tournament 404s like everywhere else. While requests are closed a
  signed-out visitor sees that before signing in (a printed QR code outlives
  the setting), with a sign-in link to check an earlier request. The form asks
  for the name, preferred leagues (required when the tournament has leagues)
  and a note, and toasts the hosts. The page doubles as the status page:
  pending, or approved with a link to `my-matches/`; after a denial the form
  comes back. Linked referees are sent to `my-matches/`. Submissions are rate
  limited per user (10/h).
- Referee list (hosts): "Pending volunteer requests" with Approve / Deny; the
  dashboard shows hosts the pending count. Approve runs under a row lock and
  enlists the user exactly like the join link (`enlist_referee`), or only
  marks the request approved if they already referee. Deny creates nothing.
  Either way the requester gets a toast and a best-effort email.

## Non-goals

Qualifier links between tournaments, team self-registration, and the
regional-representative reporting workflow. The landing page's "Official
duties" card is where the latter will surface.
