# Federated RCJ platform — working design notes

Status: **in discussion**. This file is the running record of the federation
design: what is settled, what is pinned for later, and what is still open.
Nothing here is implemented yet.

The visual version, with every cross-boundary flow drawn and a
who-gets-what-when table per flow, is
[`docs/federation/proposal.html`](../../federation/proposal.html). The
diagrams below are the same ones, kept here so they render on GitHub.

## Diagrams

### Shape

```mermaid
flowchart TB
  Hub["Hub (RoboCup)<br/>node registry · regions &amp; leagues · team identities<br/>event log of every tournament · qualification · Cvent adapter"]
  SR["Super-regional node<br/>tournaments · volunteers · people"]
  R["Regional node<br/>tournaments · volunteers · people"]
  I["RCF / shared-infra node<br/>same software, same rules"]
  SR -- "results, audit events, team identities, artifacts, certificate records" --> Hub
  R -- "results, audit events, …" --> Hub
  I -- "results, audit events, …" --> Hub
  Hub -. "regions, leagues &amp; rulesets, templates, endorsements, public team identities" .-> SR
  Hub -. "reference data" .-> R
  Hub -. "reference data" .-> I
  R == "member data on registration, direct" ==> SR
```

### Entities

```mermaid
erDiagram
  Node ||--o{ Tournament : hosts
  Node ||--o{ Person : "is home to"
  Region ||--o{ TeamIdentity : "mints prefix for"
  SuperRegion ||--o{ Region : groups
  Authority ||--o{ Endorsement : grants
  Authority ||--o{ LeagueRecognition : grants
  League ||--o{ LeagueRuleset : "evolves by season"
  League ||--o{ LeagueRecognition : "recognised by"
  League ||--o{ TournamentLeague : "run as"
  Tournament ||--o{ TournamentLeague : offers
  Tournament }o--o| Tournament : "qualifies into (parent)"
  TournamentLeague ||--o| Endorsement : "held at level"
  TournamentLeague ||--o{ Stage : has
  TournamentLeague ||--o{ StageEntry : "team entries"
  Stage ||--o{ Match : schedules
  Match ||--o| Result : produces
  TeamIdentity ||--|| TeamRoster : "members listed in"
  TeamIdentity ||--o{ StageEntry : enters
  TeamIdentity ||--o{ Qualification : "offered to"
  TeamIdentity ||--o{ TeamArtifact : publishes
  TeamIdentity ||--o{ TeamGuardian : "mentors, guardians"
  TeamRoster }o--o{ Person : "points to (pid, home node)"
  Person ||--o{ Consent : "grants per purpose"
  Person ||--o{ VolunteerApplication : submits
  Person ||--o{ RecipientsLedger : "who received my data"
  Tournament ||--o{ VolunteerApplication : "for"
  TournamentLeague ||--o{ Qualification : "from / to"
  TournamentLeague ||--o{ QualificationQuota : "auto-accept limits"
  Tournament ||--o{ Certificate : issues
  Node ||--o{ AuditEvent : "signs and pushes"
```

### A team enters a tournament hosted on another node

```mermaid
sequenceDiagram
  autonumber
  participant O as Team owner
  participant Home as Home node
  participant M as Each member (or guardian)
  participant Host as Host node
  participant H as Hub
  O->>Home: enter team in tournament T
  Home->>Host: StageEntry(team_gid), no personal data
  Host->>H: entry replicated (team_gid only)
  Home->>M: "T needs your name and birth year. Allow the host node to access them?"
  M-->>Home: confirm (a guardian confirms for minors, opted-in people are not asked again)
  Home->>Host: the member fields T declared, directly, never via the hub
  Home->>Home: recipients ledger entry
```

### Signing in from any node

```mermaid
sequenceDiagram
  autonumber
  participant U as Person
  participant A as Node A
  participant B as Node B (home)
  participant X as Other nodes and hub
  U->>A: email address
  A->>A: one of mine? cached? no
  par blinded check, in parallel
    A->>B: blinded email
    B-->>A: evaluated under B's key
    A->>A: unblind, match in B's published filter
  and
    A->>X: blinded email
    X-->>A: evaluated, no match
  end
  A->>U: redirect to B
  U->>B: prove the email (one-time link)
  B->>U: share display name and roles with A?
  U-->>B: yes
  B-->>A: signed assertion, verified against B's registry key
  A->>A: cache this email → B
```

### Running the competition and keeping the record

```mermaid
sequenceDiagram
  autonumber
  participant Ref as Referee / organiser
  participant N as Hosting node
  participant H as Hub
  participant Pub as Public
  participant Up as Tournaments above
  Ref->>N: result 3–1
  N->>N: outbox event v1 (signed, actor pid)
  Ref->>N: correct to 3–2
  N->>N: outbox event v2
  N->>H: push events, idempotent, whenever connected
  H->>H: append to event log, update projection
  H-->>Pub: current result only
  H-->>Up: full history, actor as pid, name only if known to the hub
```

## Goal

Anyone who can host containers can run an instance ("node") of the platform,
so events can run on official infrastructure, on their (Super-)Region's
infrastructure, or on their own, for GDPR / data-residency reasons. Nodes stay
tethered to one central instance (the "hub") in a few defined ways:

- Teams are always created centrally (the hub issues team identifiers).
- Team profile pages are public and replicated to the hub.
- All tournaments, matches and results replicate to the hub, with a full
  version history, whether or not the tournament is official.
- Member / volunteer PII stays on the person's home node unless they opt in or
  a defined trigger (registration, qualification) moves it.
- Sign-in federates: an email entered on any node is routed to its home node.

Settled: the scoreboard codebase becomes the node software; the hub is the
same codebase with `node_role = hub` and extra apps enabled. Slot-manager's
quota / qualification / regions responsibilities move into hub-side apps.
Volunteer management becomes a node feature present on every node.

## Layers

Each layer has a different owner, direction of flow and consent rule.

### 0. Node registry — hub-owned

```
Node { node_id, name, base_url, signing_public_key, operator_contact,
       jurisdiction, regions_served[], tier: hub|superregional|regional|independent,
       status: pending → active → draining → decommissioned, terms_version }
```

- Only operators of official RoboCup regions (or super-regions / RCF) may run
  a node. A node generates a keypair and requests registration; a hub admin
  approves.
- Every replicated record is signed by its origin node.
- **Trust model: star.** Nodes trust the hub's registry; nodes do not trust
  each other implicitly. Node-to-node transfers are allowed but always
  (a) authenticated via the hub-registered keys and (b) authorised by a
  specific person's consent or a specific registration/qualification act.

### 1. Reference data — hub-owned, replicated down

Regions (stable slug + ISO country codes; `seed_rcj_regions` becomes the
canonical registry), seasons, content templates (see Content module),
RCF-owned leagues and their rulesets.

### 2. Leagues — federated catalog

A league is a multi-year thing with an evolving ruleset and continuity of teams
and events.

```
League            { league_id, name, owner: RCF | Region | Node, origin_node }
LeagueRuleset     { league, season, version, document, content_hash }
LeagueRecognition { league, authority: RCF | SuperRegion | Region, season }
```

- Leagues can be created on any node and **propagate all the way up** to the
  hub, including their specs/rulesets.
- A league has no single "scope"; it is *recognised* by zero or more
  authorities. The region decides which leagues are region-level leagues; RCF
  decides the international ones. A tournament may run a league at a given
  level only if the authority of that level recognises it (see Levels).
- Unrecognised ("local") leagues may run inside a regional or super-regional
  event, never inside an international one.

### 3. Team registry — hub-owned, created from any node

Split the team into two records:

```
TeamIdentity { team_gid, name, home_region, league, home_node, founded_season,
               recovery_email,            # hub-held, the ONLY email on the hub
               public_profile { logo, blurb, links, opt_in_member_names },
               status }
TeamRoster   { team_gid, members: [{ pid, home_node, role: owner|mentor|member }] }
```

- `TeamIdentity` is hub-authoritative, public, replicated to every node.
- `TeamRoster` lives on the team's home node; it holds pointers to people, no PII.
- Member names on the public profile are **opt-in per team** (default off; most
  members are minors).
- The **team account owner** administers member accounts. Members' accounts
  may be homed on any node.
- **Recovery email:** the hub holds one contact email per team (collected at
  central team creation, so consent is natural there). It is used only for
  recovery: a reclaim is initiated by `team_gid`, the hub sends a one-time
  link to the recovery email, and the hub never looks anything up *by* email.
- **Team reclaim is a node feature**: if the owner is unreachable, a mentor or
  the region admin approves transfer of the owner role; after node loss, the
  new node drives reclaim through the hub's recovery-email link.

**Team identifier (`team_gid`)** — settled direction, exact format open:

- Hub-minted, human-readable, **region slug prefix**, a 6-digit sequence
  (a million teams per region) and a **Damm check digit** over the sequence
  digits (catches all single-digit errors and adjacent transpositions):
  e.g. `germany-000123-7`.
- The prefix is the *minting* region and is historical, not current: teams
  change league (and occasionally region) and identifiers must not embed
  mutable attributes. League is therefore **not** part of the identifier.
- Nodes pre-allocate blocks of identifiers from the hub so registration works
  during hub outages. Team creation otherwise depends on the hub, which is
  acceptable (it happens at registration time, never at match time).

### 4. Tournaments and the official record — node-owned, replicated up

```
Tournament { uuid, origin_node, parent_tournament, season, region, ... }
TournamentLeague, Stage, StageEntry(team_gid), Match, Result, Venue
```

- Every replicated model gets a `uuid` column and `origin_node`; integer PKs
  stay local.
- **All** tournaments replicate to the hub, including those whose official
  flag is "no".
- Replication: outbox table on the node → signed events with idempotency keys
  → hub. The hub stores the **full event log** (every version of every
  record) as the primary record and derives read-only projections. One writer
  per record, so no conflict resolution.
- **The hub is the system of record for match results and team results**,
  for every team, including teams whose members' PII never reaches the hub.
- Hub never edits replicated records.

**Audit trail visibility (settled):**

| Viewer | Sees |
|---|---|
| Public | current values only; no change trail |
| Anyone with a volunteering function on the tournament (admin … referee), on the node | every change, with actor names |
| Hub | every change event; actor as **pseudonym (`pid`) always**; actor *name* only if that person is known to the hub (opted in, or has logged into the hub before) |
| Higher-level tournaments in the endorsement chain | full trails of tournaments below, actors pseudonymised, names only where known to the hub |
| The tournament teams can **qualify to** | full trail of the feeding tournament_league **including names** |

The last row is what makes a **mandatory data-sharing acknowledgement** at
volunteer join time necessary: "I accept that this is necessary". General
principle: every mandatory pass of data is acknowledged by the person at the
moment they register (teams) or join (volunteers) a tournament; nothing
mandatory is buried in general terms.
- Tournaments form a tree per season via `parent_tournament` (the tournament
  teams qualify *into*).

### 5. Levels ("held at …") — per (tournament, league), endorsed

"Official" was the wrong word. What matters to communicate is **at which level
a league is held** at a tournament, because that determines rules authority
and where teams can expect to qualify to.

```
Authority    { kind: RCF | SuperRegion | Region, admins[] }   # hub entities
Endorsement  { tournament_league, level: regional|superregional|international,
               authority, granted_at, signature }
TournamentLeague.level ∈ local | regional | superregional | international
```

- `local` needs no endorsement.
- Any other level must be endorsed by the authority of that level (region,
  super-region, RCF), and that authority must recognise the league
  (`LeagueRecognition`). In practice the region admin is the same account that
  owns the region's top tournament, which is what "granted by the tournament
  above" meant; modelling it as an authority survives years with two or zero
  regional events.
- Super-regions (Americas / EMEA / APAC, as in slot-manager) become reference
  entities with their own admins.
- **Endorsements are per season.** Reminders go out well before expiry (e.g.
  90 and 30 days before season end). **Renewal cascades down:** when the
  upper-level tournament for season S+1 receives its endorsement, the
  authorities beneath it are prompted to renew the endorsements of their
  tournaments for S+1 in one step.
- Qualification paths follow levels: regional → super-regional →
  international.

### 6. Qualification — hub-coordinated, both ends confirm

```
Qualification      { team_gid, from_tournament_league, to_tournament_league,
                     status, history }
QualificationQuota { to_tournament_league, from (tournament_league or region),
                     auto_accept_limit }
```

- Both the qualified-from and qualified-to tournaments confirm.
- The qualified-to tournament may auto-accept up to `auto_accept_limit` per
  league (this is slot-manager's allocation logic, moved to the hub).
- **Procedure must match rcj-slot-manager's current slot assignment as
  closely as possible** (quota allocation per region × league × season →
  region rep assigns slots to teams → team registers; slot states new →
  assigned → visited → registered / returned / declined / forfeited, plus a
  global waitlist pool). The exact state machine is to be lifted from
  slot-manager's `slots` app when this layer is specced; the sketch below is
  provisional.
- State machine (provisional superset):
  `nominated → [intent_declared_by_team] → accepted_by_to (auto within quota,
  manual beyond) → registered_by_team (member PII → destination host node)`,
  with deadlines on acceptance and registration; `declined | forfeited |
  expired` trigger waitlist promotion.
  - The bracketed intent step (yes/no, no PII) is enabled per destination
    tournament via `require_intent_before_acceptance`, default **off**. It
    only changes *when a slot is consumed*: with it on, slots go only to
    willing teams, which matters where travel cost makes declines common
    (the world event), hardly at all regional → super-regional.
  - Maps onto slot-manager's existing slot states (assigned, registered,
    declined, forfeited, waitlist).
- PII moves only at registration and only to the destination host node, never
  via the hub.

### 7. People — node-resident, portable

```
Person { pid (uuid, minted by the creating node), email,
         legal_name, display_name,        # configurable separately
         profile, roles[], consents{}, home_node }
```

- **No per-person stub on the hub.** The hub holds people only when they opt
  in ("put me on the central node", expected to be popular once the
  face-book feature exists); such a person has a full profile copy on the
  hub, and the hub then answers discovery for them like any node. The home
  node stays primary. This applies equally to **volunteers**: an opted-in
  volunteer's profile and applications replicate to the hub.
- `display_name` is what public profiles and the face book show;
  `legal_name` is for certificates and registration. Both are the person's
  to set.

Consent lives **only on the home node**, modelled as **versioned purposes**:

```
ConsentPurpose { key, version, wording, introduced_in_release }
Consent        { pid, purpose_key, granted: bool, purpose_version, at }
```

- Initial purposes: propagate account to hub; publish name on team page;
  announcements (incl. calls for volunteers for other events). Finer
  granularity is expected later; start coarse.
- A **`broad`** purpose, explicitly worded as "do what you deem reasonable; I
  will cancel whatever I don't want to receive". New purposes default to
  granted for people with `broad`, and are asked of everyone else. Every
  message carries an unsubscribe for its purpose. **Legal review** item:
  GDPR prefers specific consent; defensible for a volunteer-run non-profit
  with legitimate interest for related communications plus easy opt-out.
- Roles and consent are evaluated on the node at delivery time (see
  Messaging), so the hub does not need them.

PII movement triggers:

| Trigger | PII goes to | Basis |
|---|---|---|
| Person ticks "propagate my account" | hub | consent |
| Team is registered for a tournament on another node (incl. regional → superregional, **directly, without the hub**, so EU data can stay in the EU) | host node | **each member is pinged** to register / allow the host node to access their profile; until they do, the host sees the roster slot as "pending consent" with no profile. Members with the global "push me to central" permission are not asked again. |
| Volunteer applies to an event on another node | host node | application act; prompted during the sign-in redirect |
| Team confirms qualification | destination event's host node | confirmation prompt in the team account |

**Recipients ledger**: every node keeps, per person, which nodes/hub received
which PII, when, on what basis. Required to honour erasure requests across the
federation.

**Minors (settled):** members below the digital-consent age (13–16 depending
on country) cannot grant the access ping themselves; an **adult mentor or
guardian confirms** on their behalf.

**Mentors and guardians:**

```
TeamGuardian { team_gid, pid, kind: mentor | guardian, for_members[] (guardians),
               copy_all_mail: bool (default true) }
```

- A team may have several mentors and guardians.
- By default they receive copies of every email concerning any of their
  teams, so that if a member neglects to register or confirm something, the
  mentor can act for them.
- Mentors/guardians may perform confirmations on behalf of minor members.

### 8. Federated sign-in

- **Discovery (settled): blinded N-way check, no central email list.** Users
  must not need to know their home node. Order of checks:
  1. the node's own users (most logins happen at the right node, since the
     event link points there);
  2. the node's **cache** of `hash(email) → node` from previous successful
     federated logins (each user does the full check at most once per node);
  3. all other nodes and the hub, in parallel, ordered by how many external
     users each has previously sent, using a **per-node OPRF key** (RFC 9497):
     node B publishes a compact filter of `OPRF_{K_B}(email)` for its users
     (refreshed periodically; ~4 bytes/user); node A blinds the email, B
     evaluates with `K_B`, A unblinds and checks the filter locally. On a
     miss B learns nothing; on a hit A redirects the user to B.
  - Who holds what: each node = its own users + its own key; hub = nothing
    about non-opted-in people. Load is trivial (a 2000-user node will never
    see 10 federated logins a minute).
  - Accepted trade-off: a node (or the hub) can confirm whether a guessed
    email is one of *its own* users; nothing more.
- Each node is an identity provider (OIDC-style) for its own users and a
  relying party for everyone else; token signatures are verified against the
  hub-registered node keys, so no pairwise node trust is needed.
- Flow (e.g. volunteer from node B signing up on node A): A asks the hub for
  the home node of the email → redirect to B → authenticate on B → B shows
  "share these details with A?" → redirect back to A with a signed assertion
  and the consented attributes. The same flow serves team members joining a
  tournament on another node.

**Why keyed hashes, and what "reversible" means.** A plain hash of an email
is *technically* one-way, but email addresses are low-entropy: anyone holding
a hash list can guess candidates (leaked address lists, `first.last@gmail.com`
patterns) and hash them to find matches. A keyed hash (HMAC / OPRF output)
prevents this because a candidate cannot be tested without the key. Each node
keeps its own key, so a leaked filter from node B is useless to anyone but B,
and the blind evaluation means B never sees the email being looked up.

### 9. Volunteers — node feature on every node

- Volunteer-manager functionality (profile, application, selection, support,
  comms, on-site ops, reporting) exists on every node. Volunteers are Persons
  with volunteer roles and event-scoped applications.
- **Settled direction:** retain *all* functionality of the live React/Supabase
  volunteer-manager (it already holds one round of real volunteers, who will
  be migrated), then add whatever Stefan's in-scoreboard branch / #189
  requires on top.
- **Comparison finding (2026-10-08):** the Supabase app covers roughly 90% of
  #189 (21 pages, 22 tables, 24 migrations: profile, application, selection,
  support cases, enquiries, accommodation, email templates/queue/log, LOC
  scoping, on-site check-in/attendance, chair packets, withdrawn-application
  snapshots, exports). Gaps vs #189: separate application/waitlist/closing
  deadlines, Rescue-CMS reviewer handoff, some email automation. Stefan's
  Django branch covers ~20% (7 tournament-scoped models, CSV import/export,
  no applications, email, support or on-site flows). Decision: **port into a
  new Django app (`volunteers`) on a new branch**, not on Stefan's branch;
  flows need not be identical, but no functionality may be lost. Lift from
  Stefan's branch into the new app: CSV import module (catalog matching external_id →
  email → name with ambiguity detection; upload → preview → confirm),
  `VolunteerRole` + `VolunteerAssignment` (tournament/league-scoped, ordered,
  multiple), `VolunteerLeaguePreference` (rank ≤ 20), structured past-events
  M2M, forms/templates/tests/factories. Restructure: his tournament-scoped
  `Volunteer` splits into node-wide `Person` profile + per-tournament
  `VolunteerApplication` (the Supabase `volunteer_events` row) carrying the
  five status enums; add tshirt_size, dietary_requirements, other_languages,
  volunteer_statement, birth_year. Supabase `user_roles(role, event, league)`
  (admin / exec / league_chair / support / onsite_ops / loc) becomes
  additional roles on the scoreboard's existing `TournamentMembership`.
  Everything else (support cases, enquiries + threads, accommodation
  booking/inventory/assignment, email templates/queue/log, check-in and
  attendance, chair packets, withdrawn snapshots, LOC scoping, dashboards,
  autosave drafts) is ported from the Supabase app.
- Business rules to reproduce from the Supabase RLS / security-definer
  functions: `has_role()`, `chairs_league()`, `loc_can_manage_volunteer_event()`
  (host-region scoping), trigger `prevent_applicant_support_case_staff_write`
  (staff-only fields), trigger `prevent_volunteer_self_status_update`
  (applicants edit travel/notes only; staff own acceptance/league/status).
- Migration: ~5k `volunteer_events` rows per event, 2k+ `email_log` rows,
  snapshots; identity is by email (match to `Person.email`, case-insensitive);
  acceptance/support statuses, email log, withdrawn snapshots and attendance
  must be preserved verbatim, never re-derived; cut over between events.
- In the federation the ported app is simply the node's volunteer module;
  "events" map to tournaments; `region` free text maps to `Region`; the
  `loc` role becomes host-region matching on `Region`.
- Joining a tournament as a volunteer includes the mandatory data-sharing
  acknowledgement (see audit visibility, layer 4).
- Opt-in flag: "also alert me about calls for volunteers for other events";
  the flag (not the email) is on the PersonStub.
- Cross-node application uses the federated sign-in flow above.

### 10. Messaging via the hub without addresses or people

The hub never needs people, only **targeting predicates that nodes evaluate**
against data they hold. All predicates are expressible in federation-level
data the hub legitimately has:

| Target | Hub uses | Hub sends to | Node resolves with |
|---|---|---|---|
| mentors of all Soccer teams in region X | `TeamIdentity` | each team's home node: roles {mentor} of teams {gids} | its rosters |
| teams qualified for event Y | `Qualification` | same | same |
| volunteers with role R at tournament Y | host node of Y | that node: volunteers with role R at Y | its applications |
| all opted-in volunteers anywhere | nothing | every node: persons with role volunteer and consent C | its people |

- Members homed on another node than their team: the team's home node fans the
  delivery out to the member's home node directly (node-to-node,
  registry-authenticated).
- Two message categories: **participation notices** (schedule change,
  qualification offer) need no opt-in; **announcements** (calls for volunteers
  elsewhere) require the consent flag. The node checks consent per category at
  delivery time.
- Every message is also shown in-app, so people without email consent still
  see participation notices.
- The hub logs the campaign and per-node delivery counts, never addresses.

### 11. Content module — templates and per-event pages

Rules, FAQs, tournament-mode explanation, general event rules, logistics.

```
ContentTemplate { scope: hub|region|node, kind, body, version }
EventPage       { tournament, kind, template_ref, body (amended copy) }
```

Templates propagate down like reference data; nodes and regions can add their
own. Rulesets from the league catalog can be referenced from pages.

### 12. Certificates

```
Certificate { cert_id, tournament, subject (team_gid or pid), kind, template,
              rendered_pdf_hash, issued_at, issuer_node, signature,
              verification_url }
```

- Printing engine on every node; every certificate recorded on the issuing
  node; digitally signed with the node key; carries a QR code and link to a
  verification page on the official portal.
- **Verification including the name, without the hub holding it** (same
  pattern as the EU digital COVID certificate):
  - Payload `{cert_id, tournament, kind, team_gid, subject_name, issued_at,
    nonce}` + node signature is encoded in the QR code and in the **URL
    fragment** of the verification link (`/verify#…`); browsers never send
    the fragment to the server.
  - The verification page's JS fetches the issuer's public key (by
    `node_id`) and the `cert_id` status (issued / revoked) from the hub,
    verifies the signature client-side, and displays the name.
  - The hub stores `{cert_id, issuer_node, kind, team_gid, issued_at,
    hash(payload)}`; the random nonce makes the hash useless for guessing
    names. The hub learns only `cert_id` at verification time.
  - Works offline with a cached key list.
- The hub-side record (everything except the name) is **always pushed**.

### 13. Node migration and disappearance

Two cases, both must preserve teams, tournaments and results (already covered
by full replication) and people (the hard part).

**Planned (region moving onto shared infra / decommissioning):** accounts are
transferred node → node intact; nobody re-enters data. The user accepts the new
node's terms at next login. (Legal review: controller change notice.)

**Catastrophic failure of a non-hub node:** replicated data survives on the
hub. People who opted in survive on the hub. Everyone else recovers through
their **team**: on a new node, enter the `team_gid` → the hub sends a one-time
link to the team's recovery email → the owner re-establishes the team on the
new node and re-invites members, who re-enter profile data. Volunteers with no
team and no opt-in simply re-register. Settled: re-entry after catastrophe is
acceptable; no PII escrow and no per-person list on the hub.

### 14. Operations — node deployment

- Default: nodes **auto-update from a federation release channel** (the
  existing Portainer webhook pattern, pointed at a release feed). Two
  channels: **stable** and **dev**. Operators may pin or delay. Formal beta
  cuts are not expected to happen often. This is what lets consent purposes, protocol and schema
  evolve without coordinating every region by hand.
- Every hub↔node and node↔node exchange carries a **protocol version**; a
  lagging node fails loudly, never silently.
- Schema migrations must be backward compatible for at least one release so
  pinned nodes keep replicating.

### 15. Cvent (international event registration)

Finding from the slot-manager code (2026-10-08): **Cvent is required-but-
steered, not the system of record.** Teams and slots originate in
slot-manager; the Cvent attendee is created as a *child* of the local team
(`Slot.cvent_attendee_id` is the sync key). Slot-manager is authoritative for
team identity, participants, the registration workflow, payment
reconciliation and decline/remind actions. Cvent is authoritative only for
**RSVP status**, **custom-question answers** (passport data etc., synced back
nightly into `ParticipantSeasonProfile`), **orders/payments** and **email
delivery**. All Cvent writes are human-triggered or human-scheduled
(CLAUDE.md: no autonomous writes). Slot-manager has already reclaimed
certificates from Cvent (#862, #871).

Implications for the hub as source of truth for qualification + registration:

- Still **pushed** to Cvent: qualified registrations (contact + attendee),
  payment transactions while Cvent bills, optionally email orchestration.
- Still **read** from Cvent: orders/payments, RSVP status while participants
  RSVP there, custom-question answers until the hub collects them itself.
- Needs redesign: the nightly sync (`refresh_cvent_event.py`), participant
  profile sync, payment-eligibility filtering, validation-field writeback,
  invitation-list management, all of which assume Cvent as the reconciliation
  partner.
- Cvent stays a hub-side adapter, exactly where it is today in slot-manager;
  nodes never talk to it.

## Pinned (agreed in principle, details later)

- **Team results**: not just statistics; *all* results replicate (settled,
  now part of layer 4). Derived statistics for team pages can be computed on
  the hub.
- **Team artifacts**: robot pictures, engineering journals, etc. on public
  team pages, **verifiably archived** because they are sometimes competition
  input. Settled: content-addressed (SHA-256), signed by the submitting node,
  timestamped on receipt, and the **content is copied to the hub** (storage is
  cheaper than losing data to a dead regional server). Remaining detail: size
  limits, allowed types, retention.
- **Audit log on the hub**: all versions of all replicated data (layer 4;
  visibility settled there; retention t.b.d.).
- **Payments for non-international events**: other payment modalities than
  Cvent (regional fees, local providers). Noted 2026-10-08; disregard for now.

## Open questions

1. Hub event-log retention period.
2. Volunteer-manager: cut-over timing relative to the next international
   event, and whether the Supabase edge-function emailer is replaced by the
   node's own mail queue (direction and parity list settled in layer 9).
3. Cvent: how much of RSVP / custom questions / payments the hub takes over,
   and when (role settled in layer 15: required-but-steered).
4. Federation agreement: hub as controller for team recovery emails, opted-in
   profiles and artifacts; controller-change notice on planned account
   migration; `broad` consent.
5. Release mechanics: who cuts stable releases; how a node reports its
   version and channel to the hub.
6. Artifacts: size limits, allowed types, retention.

## Decisions log

- 2026-10-07: hub-and-spoke federation; scoreboard is the node software.
- 2026-10-08: all tournaments sync (official or not); member names on public
  profiles opt-in; team reclaim is a node feature; nodes do not trust each
  other implicitly but sign-in auto-federates and regional → superregional PII
  transfer is direct; team creation may depend on the hub, with pre-allocated
  identifier blocks; two kinds of official, per league, granted only by the
  parent tournament; qualification confirmed by both ends with auto-accept
  quota; local leagues allowed in official non-international events; league
  specs propagate to the hub.
- 2026-10-08 (later): nodes only for official region operators; `team_gid`
  prefixed with region slug; re-entry of PII after catastrophic node loss is
  acceptable, no escrow; certificate verification must show the name without
  the hub holding it (fragment + client-side signature check); "official"
  reframed as *level held at* with endorsement by region / super-region / RCF
  authorities and per-authority league recognition; the region decides its
  region-level leagues; hub-side messaging targets groups via predicates
  evaluated on nodes, so the hub stub carries no roles or consent flags;
  discovery is pick-your-node first, OPRF email lookup as fallback.
- 2026-10-08 (third batch): discovery is OPRF lookup against the hub, no
  pick-your-node step (the stub list is needed for reclaim anyway);
  qualification is one superset state machine with an optional intent step
  per destination tournament, default off; consent as versioned purposes
  with a `broad` purpose; nodes auto-update from a release channel by
  default; endorsements per season with early reminders and downward renewal
  cascade; Damm check digit on `team_gid`.
- 2026-10-08 (fourth batch): no per-person list on the hub; the hub holds one
  recovery email per team and opted-in full profiles only; discovery is a
  blinded N-way check with per-node keys and caching; display name separate
  from legal name; qualification procedure to mirror slot-manager's slot
  assignment; node-to-node roster access is direct but only after each
  member accepts the access ping; certificate hub record always pushed,
  without the name.
- 2026-10-08 (fifth batch): hub is system of record for all results; all
  team results replicate; artifacts copied to the hub; audit visibility
  matrix (public none; tournament volunteers everything; hub and higher
  levels pseudonymised unless the actor is known to the hub; qualification
  destination gets names, backed by a mandatory acknowledgement at volunteer
  join); every mandatory data pass is acknowledged at register/join time;
  minors confirmed by adult mentor/guardian; multiple mentors/guardians per
  team with copy-all-mail default on; opted-in volunteers replicate to the
  hub; stable + dev release channels; retain all Supabase volunteer-manager
  functionality and migrate its data.
