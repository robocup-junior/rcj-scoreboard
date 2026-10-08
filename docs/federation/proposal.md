# One RoboCupJunior record, many places to run it

**Current draft · 2026-10-08 · open for discussion.** Comments on
[#226](https://github.com/robocup-junior/rcj-scoreboard/issues/226); proposed
changes as PRs against `docs/federation-proposal`.

A proposal to let any official RoboCup region run the scoreboard, volunteer
management and qualification tooling on its own infrastructure, while every
tournament, match and result still lands in one central record. Personal data
stays where the person signed up unless they, or a registration they chose,
move it.

Colour key used in every diagram and table:
🟥 written by the hub · 🟧 written by a node · 🟩 belongs to a person, lives on
their home node · ⬜ public, replicated everywhere.

Contents: [1 Shape](#1-the-shape) · [2 Entities](#2-what-exists-and-who-owns-it) ·
[3 Personal data](#3-where-personal-data-may-go) · [4 Flows](#4-the-flows) ·
[5 Change history](#5-who-sees-the-change-history) · [6 Consent moments](#6-every-moment-someone-is-asked) ·
[7 Decisions](#7-decision-history-and-open-questions)

---

## 1. The shape

One **hub**, run by RoboCup, and any number of **nodes**, each run by an
official region, super-region or RCF itself. Every node is the same software
(today's scoreboard, grown); the hub is that software in hub mode with extra
apps. Nodes trust the hub's registry of nodes and keys. Nodes do not trust each
other by default, but they do talk directly when a person's registration
requires it, so European data can move inside Europe without touching the hub.

```mermaid
flowchart TB
  Hub["Hub · RoboCup<br/>node registry · regions & leagues · team identities<br/>event log of every tournament · qualification · Cvent adapter"]
  SR["Super-regional node<br/>e.g. EMEA, run by its committee<br/>tournaments · volunteers · people"]
  R["Regional node<br/>e.g. Germany, own containers<br/>tournaments · volunteers · people"]
  I["RCF or shared-infra node<br/>regions that prefer hosted<br/>same software, same rules"]
  P1(["people: teams, mentors, volunteers"])
  P2(["people: teams, mentors, volunteers"])
  P3(["people: teams, mentors, volunteers"])

  SR -- "results, audit events, tournaments,<br/>team identities, artifacts, certificate records" --> Hub
  R -- "same" --> Hub
  I -- "same" --> Hub
  Hub -. "regions, leagues & rulesets, templates,<br/>endorsements, public team identities" .-> SR
  Hub -. "same" .-> R
  Hub -. "same" .-> I
  R == "member data on registration, direct" ==> SR
  P1 --- SR
  P2 --- R
  P3 --- I

  classDef hub fill:#f5e8e8,stroke:#4d0b18,color:#2c1a10
  classDef node fill:#fdf2f0,stroke:#f26223,color:#2c1a10
  classDef person fill:#e7f4ea,stroke:#15803d,color:#2c1a10
  class Hub hub
  class SR,R,I node
  class P1,P2,P3 person
```

Solid arrows go up, dashed come down, the thick arrow goes sideways. The hub
never holds a member's or volunteer's profile unless that person opted in. It
holds one recovery email per team and nothing else about people.

> Settled: hub-and-spoke, star trust · nodes only for official region
> operators · node-to-node transfer only on a person's registration.

## 2. What exists and who owns it

Every record has exactly one writer. The hub writes registries; nodes write
everything that happens at an event; people own their profile. Nothing is ever
edited by two parties, so nothing ever has to be merged.

```mermaid
erDiagram
  Node ||--o{ Tournament : hosts
  Node ||--o{ Person : "is home to"
  Region ||--o{ TeamIdentity : "mints prefix for"
  Region ||--o{ Tournament : "in"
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

  Node {
    uuid node_id PK
    string base_url
    string public_key
    string jurisdiction
    string status
  }
  TeamIdentity {
    string team_gid PK "germany-000123-7"
    string name
    string home_node
    string recovery_email "the only email on the hub"
    json public_profile
  }
  TeamRoster {
    string team_gid FK
    json members "pid, home_node, role"
  }
  Person {
    uuid pid PK
    string email
    string legal_name
    string display_name
    string home_node
  }
  TournamentLeague {
    string level "local, regional, superregional, international"
  }
  Endorsement {
    string level
    string authority
    string season
    string signature
  }
  Qualification {
    string status "nominated, intent, accepted, registered"
  }
  Certificate {
    uuid cert_id PK
    string issuer_node
    string signature
    string payload_hash "no name on the hub"
  }
  AuditEvent {
    uuid event_id PK
    string record
    int version
    uuid actor_pid "name only if known to the hub"
  }
```

The two chains that make something "count" are visible: a team's path through
`Qualification` between tournament leagues, and a tournament league's
`Endorsement` by the authority of its level.

| Record | Written by | Lives on | Replicated to |
|---|---|---|---|
| Node registry, Region, SuperRegion, Authority | 🟥 hub | hub | every node (reference data) |
| League, LeagueRuleset | 🟧 creating node or 🟥 hub | origin | hub, then every node |
| LeagueRecognition, Endorsement | 🟥 authority admins on the hub | hub | the endorsed node |
| TeamIdentity (incl. recovery email, public profile) | 🟥 hub, on request from any node | hub | every node ⬜ |
| TeamRoster, TeamGuardian | 🟧 team's home node | home node | nothing; points to people by `pid` |
| Person, Consent, RecipientsLedger | 🟩 the person (and staff notes) | home node | hub only if the person opted in; a host node only after the person agreed |
| Tournament, TournamentLeague, Stage, StageEntry, Match, Result, Venue | 🟧 hosting node | hosting node | hub, every version, whether or not endorsed |
| AuditEvent | 🟧 hosting node | hosting node and hub | hub keeps all; names only where the actor is known to the hub |
| Qualification, QualificationQuota | 🟥 hub, driven by both tournaments and the team | hub | both tournaments' nodes |
| VolunteerApplication and its support, accommodation, attendance records | 🟧 hosting node | hosting node | hub only for opted-in volunteers |
| TeamArtifact (robot photos, engineering journals) | 🟧 team's home node | home node and hub | hub stores content and hash ⬜ |
| Certificate | 🟧 issuing node | issuing node | hub, without the name |

> Team identifiers are minted by the hub: `<region-slug>-<6 digits>-<check digit>`.
> The prefix is the minting region and never changes, even if the team later
> moves; the league is deliberately not in it. Nodes hold a pre-allocated block
> so registration works while the hub is unreachable.

## 3. Where personal data may go

Three destinations, three triggers. Everything to the right of the home node
requires an act by the person (or their guardian) at the moment it becomes
necessary, phrased as what it is: "this is needed for you to take part in X".

```mermaid
flowchart LR
  subgraph HOME["🟩 Stays on the home node — default for everyone, always"]
    direction TB
    h1["full profile, email, legal name"]
    h2["team roster, guardians"]
    h3["consents, per purpose and version"]
    h4["volunteer applications, support cases"]
    h5["staff notes"]
    h6["recipients ledger: who got what, when, why"]
  end
  subgraph HOST["🟧 Goes to a host node, directly, never via the hub"]
    direction TB
    o1["what that event needs: legal name,<br/>birth year, roles, dietary, T-shirt size"]
    o2["display name and roles for sign-in"]
    o3["full audit trail incl. names, to the<br/>tournament a team can qualify into"]
  end
  subgraph HUB["🟥 Reaches the hub — no email list, no roles, no consent flags"]
    direction TB
    u1["one recovery email per team"]
    u2["full profile, only for people who ticked<br/>'put me on the central node'"]
    u3["actor pseudonyms (pid) on every audit event,<br/>names only if known"]
    u4["certificate records without names"]
  end
  HOME -- "when the team registers or the volunteer applies:<br/>each member confirms, a guardian confirms for minors" --> HOST
  HOST -- "only what is listed on the right" --> HUB

  classDef hub fill:#f5e8e8,stroke:#4d0b18,color:#2c1a10
  classDef node fill:#fdf2f0,stroke:#f26223,color:#2c1a10
  classDef person fill:#e7f4ea,stroke:#15803d,color:#2c1a10
  class h1,h2,h3,h4,h5,h6 person
  class o1,o2,o3 node
  class u1,u2,u3,u4 hub
```

**Minors.** Members below the digital-consent age cannot agree to the middle
column themselves; an adult mentor or guardian registered on the team confirms
for them, and by default receives a copy of every email about the team so
nothing is missed.

> Settled: no per-person list on the hub · regional → super-regional transfer
> stays inside the region's jurisdiction · display name separate from legal name.

## 4. The flows

Each flow shows who talks to whom, in order, with a table of exactly what
crosses a boundary and why. If a step is missing from the table, no data
crosses in that step.

### Flow 1 · A node joins and gets its first tournament endorsed

```mermaid
sequenceDiagram
  autonumber
  participant Op as Region operator
  participant N as New node
  participant H as Hub
  participant A as Authority admins (region, super-region, RCF)
  Op->>N: deploy containers from the stable release channel
  N->>N: generate signing keypair
  N->>H: register (base URL, public key, operator contact, jurisdiction, regions served)
  H->>A: approval request
  A-->>H: approve
  H-->>N: node certificate, reference data (regions, leagues and rulesets, templates, team identities)
  Op->>N: create tournament, pick leagues, set level per league (local, regional, superregional, international)
  N->>H: tournament replicated (level claimed, not yet endorsed)
  H->>A: endorsement request for each (tournament, league) above local
  A-->>H: endorse for this season (requires the authority to recognise the league)
  H-->>N: endorsements
  Note over H,A: reminders 90 and 30 days before a season ends. When the parent tournament is endorsed for the next season, the authorities below are prompted to renew in one step.
```

Nodes auto-update from a release channel (stable or dev), so protocol and
consent purposes can evolve without coordinating every region by hand. Every
exchange carries a protocol version; a lagging node fails loudly.

| Step | What crosses | From → to | Purpose |
|---|---|---|---|
| 3 | operator contact, jurisdiction, public key | node → hub | registry entry; lets the hub verify every later signature |
| 6 | regions, leagues, rulesets, templates, public team identities | hub → node | reference data so the node speaks the same vocabulary |
| 8–11 | tournament, levels, endorsements | node ↔ hub | "held at regional level" is a verifiable chain to the authority, not a self-declared flag |

### Flow 2 · A team is created

```mermaid
sequenceDiagram
  autonumber
  participant O as Team owner (mentor)
  participant N as Home node
  participant H as Hub
  participant All as Every other node
  O->>N: create team (name, region, league, recovery email, members to invite)
  N->>H: mint identity (name, region, league, home node, recovery email)
  H-->>N: team_gid, e.g. germany-000123-7
  Note over N: roster (owner, mentors, guardians, members by pid) is written here and only here
  N->>H: public profile (logo, blurb, links)
  H-->>All: TeamIdentity replicated
  Note over H: hub holds identity, public profile and the recovery email. No member data.
```

Why central: one identifier per team across every event it ever attends, and
a recovery path if its home node disappears. If the hub is unreachable the
node mints from its pre-allocated block and reconciles later.

| Step | What crosses | From → to | Purpose |
|---|---|---|---|
| 2 | team name, region, league, home node, **recovery email** | node → hub | identity and the only way to prove ownership after node loss; collected with that purpose stated |
| 4–5 | public profile | node → hub → all nodes | public team page everywhere; member names only if the team opts in |

### Flow 3 · A team enters a tournament hosted on another node

```mermaid
sequenceDiagram
  autonumber
  participant O as Team owner
  participant Home as Home node (e.g. Germany)
  participant M as Each member (or guardian)
  participant Host as Host node (e.g. EMEA)
  participant H as Hub
  O->>Home: enter team in tournament T
  Home->>Host: StageEntry(team_gid), no personal data
  Host->>H: entry replicated (team_gid only)
  Home->>M: "T needs your name and birth year for check-in. Allow the EMEA node to access them?"
  M-->>Home: confirm (a guardian confirms for minors, opted-in people are not asked again)
  Home->>Host: member profile fields T asked for, directly, inside the EU
  Home->>Home: recipients ledger: EMEA node received X on date, basis: registration for T
  Note over Host: until a member confirms, the host sees a roster slot marked pending, with no profile
```

The hub sees that the team is entered, never who is on it. The host node
receives only the fields that tournament declared it needs.

| Step | What crosses | From → to | Purpose |
|---|---|---|---|
| 2–3 | `team_gid` | home → host → hub | participation record and results |
| 6 | the fields the tournament declared (typically legal name, birth year, dietary, T-shirt) | home → host, direct | check-in, badges, catering; basis is the member's confirmation at step 5 |

### Flow 4 · Signing in from any node

People follow an event link, so most sign-ins land on the right node. When
they don't, the node finds the home node without anyone having to know it,
and without a central email list.

```mermaid
sequenceDiagram
  autonumber
  participant U as Person
  participant A as Node A (where they typed their email)
  participant B as Node B (their home node)
  participant X as Other nodes and hub
  U->>A: email address
  A->>A: one of mine? no. In my cache from an earlier sign-in? no.
  par blinded check against every node, in parallel
    A->>B: blinded email
    B-->>A: evaluated under B's private key
    A->>A: unblind, check against B's published filter: match
  and
    A->>X: blinded email
    X-->>A: evaluated
    A->>A: no match
  end
  A->>U: redirect to Node B
  U->>B: prove the email (one-time link)
  B->>U: "Share your display name and roles with Node A?"
  U-->>B: yes
  B-->>A: signed assertion, verified against B's key in the hub registry
  A->>A: cache: this email lives on B
  Note over A,X: a node that does not hold the email learns nothing from the check. B learns nothing either until the person arrives.
```

Blinded check (RFC 9497 OPRF): Node A locks the email in a box only A can
open, B stamps the box with its key, A opens it and compares with B's
published list of stamped addresses. Each node only ever confirms its *own*
users. A 2000-user node will never see ten of these a minute.

| Step | What crosses | From → to | Purpose |
|---|---|---|---|
| 3–9 | a blinded value nobody can reverse | A → every node | find the home node |
| 14 | display name, roles; anything else only if the person agreed | B → A | let A show the person their own things and ask them for what the event needs |

### Flow 5 · Qualification

Mirrors how slot-manager assigns slots today: quotas per region and league,
slots assigned to teams, teams register. Both tournaments confirm; the
destination can auto-accept up to its quota.

```mermaid
sequenceDiagram
  autonumber
  participant From as Qualifying tournament (regional)
  participant H as Hub
  participant T as Team owner
  participant To as Destination tournament (super-regional)
  participant Home as Team's home node
  participant Host as Destination host node
  From->>H: nominate team_gid for To
  opt only if the destination requires it
    H->>T: "Would you attend if accepted?"
    T-->>H: yes
  end
  H->>To: acceptance (automatic within the per-league quota, manual beyond)
  To-->>H: accepted
  H->>T: "You have a place at To. Register your members by date D."
  T->>Home: register members
  Home->>Host: member data, directly (as in Flow 3)
  Home-->>H: registered
  Note over H: declined, forfeited or expired frees the place and the waitlist is promoted
  Note over H: the hub keeps the qualification record with team_gid, states and dates only
```

The optional intent step only changes when a place is consumed. It matters
for the world event, where travel cost makes declines common, and hardly at
all for regional → super-regional, so it is a per-destination setting, off by
default.

| Step | What crosses | From → to | Purpose |
|---|---|---|---|
| 1–6 | `team_gid`, states, dates | tournaments ↔ hub | who may go where; quota enforcement |
| 8 | member data the destination declared | home → host, direct | registration at the destination; never via the hub |
| — | registrations and payments | hub → Cvent, hub-side only, for the international event | Cvent stays a required adapter; nodes never talk to it |

### Flow 6 · Running the competition and keeping the record

Nothing about running a tournament depends on the hub being reachable. Every
change is a signed event in a local outbox; a worker pushes it when it can.

```mermaid
sequenceDiagram
  autonumber
  participant Ref as Referee / organiser
  participant N as Hosting node
  participant Out as Outbox
  participant H as Hub
  participant Pub as Public
  participant Up as Parent tournament and authority
  Ref->>N: schedule, run matches, enter result 3–1
  N->>Out: event: Match v1 (signed, actor pid)
  Ref->>N: correct result to 3–2
  N->>Out: event: Match v2 (signed, actor pid)
  Out->>H: push events in order, idempotent, whenever connected
  H->>H: append to event log, update projection
  H-->>Pub: current result 3–2, no history
  H-->>Up: full history, actor as pid, name only if that person is known to the hub
  Note over N: everyone with any volunteering role at the tournament sees the full history with names, on the node
  Note over H: the hub is the system of record for results, for every team, including teams whose members never appear on the hub
```

One writer per record. The hub never edits what nodes send; it stores every
version. This is what replaces conflict resolution.

| Step | What crosses | From → to | Purpose |
|---|---|---|---|
| 5 | every version of tournament, stage, entry, match, result, venue; actor `pid`; node signature | node → hub | the official record and its audit trail |
| 7 | current values only | hub → public | live and archived results |
| 8 | history, pseudonymised | hub → tournaments above | oversight without exposing who at the lower event made a correction |
| — | history with names | node → the tournament this one qualifies into | covered by the mandatory acknowledgement every volunteer gives when joining (section 6) |

### Flow 7 · A volunteer applies to an event on another node

```mermaid
sequenceDiagram
  autonumber
  participant V as Volunteer (home: Germany node)
  participant G as Germany node
  participant E as EMEA node (hosting the super-regional)
  participant H as Hub
  E->>H: call for volunteers: everyone with the "other events" opt-in
  H->>G: deliver to persons with role volunteer and that consent (no names, no addresses)
  G->>V: email with the call
  V->>E: open application
  E->>G: sign-in redirect (Flow 4)
  G->>V: "EMEA needs your profile and availability to consider you. Share?"
  V-->>G: yes
  G-->>E: profile fields the event declared
  V->>E: complete application, tick the mandatory acknowledgement about audit data sharing
  Note over E: application, selection, support cases, accommodation, check-in all live on the EMEA node
  Note over H: nothing, unless this volunteer also opted in to be on the hub
```

Every node has the full volunteer manager (ported from today's Supabase app,
all of it). The only federated parts are the call, the sign-in and the one
consent.

| Step | What crosses | From → to | Purpose |
|---|---|---|---|
| 1–2 | a targeting rule, not people | EMEA → hub → Germany | reach opted-in volunteers without anyone handing over addresses |
| 8 | the profile fields the event declared | Germany → EMEA, direct | consider and place the volunteer; basis is step 7 |

### Flow 8 · Messaging groups without addresses

The hub never needs people, only rules that nodes evaluate against data they
already hold.

```mermaid
sequenceDiagram
  autonumber
  participant S as Sender (e.g. super-region exec on the hub)
  participant H as Hub
  participant N as Each team's home node
  participant O as Other nodes (members homed elsewhere)
  participant P as People
  S->>H: "mentors of all teams qualified for EMEA 2027: schedule published"
  H->>H: resolve to team_gids and their home nodes
  H->>N: message + team_gids + roles {mentor}
  N->>N: roster → people, then check consent for this message category
  N->>P: deliver by email and in-app
  N->>O: forward for members homed elsewhere (direct, authenticated)
  N-->>H: delivered 41, skipped 3 (no consent)
  Note over H: the hub logs the campaign and counts, never an address
```

Two categories. Participation notices (your schedule changed, you have a
place) need no opt-in and always appear in-app. Announcements (calls for
volunteers elsewhere) require the consent flag. A "do what you deem
reasonable, I'll unsubscribe" blanket consent exists for people who want it.

### Flow 9 · Certificates that verify, including the name, without the hub holding it

```mermaid
sequenceDiagram
  autonumber
  participant N as Issuing node
  participant H as Hub
  participant Holder as Certificate holder
  participant V as Verifier's browser
  N->>N: payload (cert id, tournament, kind, team_gid, name, date, random nonce), signed with the node key
  N->>Holder: PDF with a QR code that carries the signed payload
  N->>H: record: cert id, issuer, kind, team_gid, date, hash of payload, no name
  Holder->>V: scan QR, open the portal verify page with the payload in the URL fragment
  Note over V: the fragment stays in the browser. It is never sent to any server.
  V->>H: fetch issuer public key and cert id status (issued / revoked)
  V->>V: verify the signature locally, then show name, tournament, kind, valid
  Note over H: the hub learns only that cert id was checked
```

Same pattern as the EU digital COVID certificate. The random nonce makes the
hash on the hub useless for guessing names. With a cached key list,
verification works offline.

### Flow 10 · A node leaves: planned move, or catastrophic loss

```mermaid
sequenceDiagram
  autonumber
  participant Old as Old node
  participant New as New node
  participant H as Hub
  participant O as Team owner
  participant M as Members
  rect rgb(231, 244, 234)
    Note over Old,New: Planned: region moves onto shared infrastructure
    Old->>New: all accounts, rosters, applications, intact
    New->>M: at next sign-in: accept the new node's terms
    Note over New: nobody re-enters anything
  end
  rect rgb(245, 232, 232)
    Note over Old,H: Catastrophic: the server is gone
    Note over H: tournaments, results, team identities, artifacts and audit log already exist here
    O->>New: "reclaim team germany-000123-7"
    New->>H: reclaim request for team_gid
    H->>O: one-time link to the team's recovery email
    O->>New: follow link, accept terms, re-establish the team
    New->>M: re-invite, members re-enter their profile
    Note over H: people who had opted in to the hub are restored from there instead
  end
```

Accepted trade-off: after a catastrophe, people who never opted in re-enter
their profile. The alternative, escrowing encrypted personal data on the hub,
was rejected.

> Settled: team reclaim is a node feature · no PII escrow on the hub.
> Open: controller-change notice for planned moves (legal review).

## 5. Who sees the change history

| Viewer | Sees |
|---|---|
| Public | current values only |
| Anyone with a volunteering role at the tournament, from administrator to referee, on the node | every change, with names |
| Hub | every change; actor as `pid` always; name only if that person is known to the hub (opted in, or has signed in there before) |
| Tournaments above, in the endorsement chain | full trails of the tournaments below, actors pseudonymised, names only where known to the hub |
| The tournament a team can qualify into | full trail of the feeding tournament league, including names |

The last row is why every volunteer, on joining a tournament, ticks an
acknowledgement: "I accept that this is necessary." Nothing mandatory is
buried in general terms.

## 6. Every moment someone is asked

| Moment | Who is asked | For what | Kind |
|---|---|---|---|
| Creating a team | owner | recovery email held by the hub | required, purpose stated |
| Team enters a tournament on another node | each member, or guardian | fields that tournament declared it needs | required to take part |
| Team is offered a qualification place | owner, then members | attend; register members with the destination | required to take part |
| Volunteer joins a tournament | volunteer | profile to the host; audit trail incl. name visible to the tournament above | required, acknowledged explicitly |
| Any time, in the profile | anyone | "put me on the central node" (face book, portability) | opt-in |
| Any time, in the profile | anyone | announcements, calls for volunteers elsewhere | opt-in |
| Any time, in the profile | anyone | "do what you deem reasonable, I'll cancel what I don't want" | opt-in, blanket |
| Team profile settings | owner | show member names on the public team page | opt-in |
| Guardian settings | mentor / guardian | copies of all email about the team | default on |

Consents are versioned purposes. A new purpose is on by default for
blanket-consenters and asked of everyone else. Every message carries an
unsubscribe for its purpose.

## 7. Decision history and open questions

The running design notes, with every layer spelled out, are in
[`docs/superpowers/specs/2026-10-08-federation-design.md`](../superpowers/specs/2026-10-08-federation-design.md).
Research behind the volunteer port and the Cvent adapter:
[`research-volunteer-manager-comparison.md`](research-volunteer-manager-comparison.md),
[`research-cvent-role.md`](research-cvent-role.md).

<details open>
<summary>Settled</summary>

- Hub-and-spoke; scoreboard codebase is the node software; hub is the same code in hub mode. Slot-manager's quotas, qualification and regions become hub apps. Volunteer management becomes a node feature, ported in full from the Supabase app into a new Django app; Stefan's CSV import, roles and assignments are lifted into it.
- Nodes only for official region, super-region or RCF operators. Star trust; direct node-to-node transfer only on a person's registration.
- Teams minted centrally as `region-slug-000000-c` with a Damm check digit; identity split from roster; one recovery email per team on the hub; team reclaim is a node feature; multiple mentors and guardians, copy-all-mail default on; guardians confirm for minors.
- All tournaments, every version, replicate to the hub whether endorsed or not; the hub is the system of record for results; one writer per record; team artifacts copied to the hub.
- "Official" reframed as the **level** a league is held at, endorsed per season by the authority of that level, with downward renewal cascade and early reminders; leagues recognised per authority; local leagues allowed in regional and super-regional events, not international.
- Qualification mirrors slot-manager's slot assignment; both ends confirm; auto-accept within quota; optional intent step per destination.
- No per-person list on the hub. Discovery by blinded N-way check with per-node keys and caching. Display name separate from legal name. Consent as versioned purposes with a blanket option.
- Audit visibility matrix as in section 5; mandatory acknowledgements at register/join time.
- Certificates signed by the node, hub record without the name always pushed, client-side verification via URL fragment.
- Nodes auto-update from stable or dev release channels; protocol version on every exchange.
- Cvent is required-but-steered, not the system of record; it stays a hub-side adapter.

</details>

<details>
<summary>Open</summary>

- Hub event-log retention period.
- Volunteer manager cut-over timing; whether the Supabase edge-function mailer is replaced by the node's own queue.
- How much of RSVP, questionnaires and payments the hub takes over from Cvent, and when.
- Federation agreement: hub as controller for recovery emails, opted-in profiles and artifacts; controller-change notice on planned moves; the blanket consent.
- Who cuts stable releases; how a node reports its version and channel.
- Artifact size limits, allowed types, retention.

</details>

## What it looks like

![Full rendering of proposal.html in a browser](/docs/federation/screenshots/proposal-html-full.png?raw=true)
Full page rendering of the local HTML document.

![First sequence diagram (Flow 1)](/docs/federation/screenshots/proposal-html-flow1.png?raw=true)
First sequence diagram showing "Flow 1 · A node joins".

![html-preview.github.io result for the file](/docs/federation/screenshots/html-preview-blank.png?raw=true)
html-preview.github.io shows a blank page (the service cannot access private repos).


<details>
<summary>Pinned for later</summary>

- Payment modalities for non-international events.
- Finer-grained consent purposes once the coarse set is live.
- Per-node-key discovery already removes hub-side login metadata; OPRF against a hub list was considered and dropped.

</details>
