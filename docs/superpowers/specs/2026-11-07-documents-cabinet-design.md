# Documents and Cabinet: one feature for every sport

Status: design, approved approach (see "Approaches"). Branch `feat/documents-cabinet`, stacked on
`pr/2026-11-publishing` (#533). Settles D-RDOC-08-1 (#293) as "global, every team has a portal",
and the Cabinet scope item of #295.

## Why

The goal of the 2026-11 work is one common base that every league uses with one design. Team
documents, the Cabinet and the team portal already share their data between Rescue and Soccer,
but not their screens, URLs, permissions or names:

- Every page exists twice, as `rescue:document_*` / `rescue:cabinet_*` and as `materials:*`.
- Rescue's admin pages are the older one-document-per-league screens. Soccer's "Materials"
  pages (#529) have the newer features: several items per league, requirement, deadlines, late
  rules, points, Hand-ins by team, Mail texts, Reviewers, attach-from-Cabinet, award vote.
- The code lives in the `rescue` app under `Rescue*` names, though Soccer uses it too.
- Permissions are split over `RESCUE_TEAM_SERVICES`, `DOCS_CONFIGURE` and `TEAM_RESOURCES`.
- Rescue Reservations exist but are not needed (#294).
- A team's portal link exists only after someone presses "Create portal link".
- "Open as host" opens the portal with the host's staff access and says nothing about it.
- The standard item types (TDP, poster, video, journal, award vote) are hard-coded in
  `soccer/materials.py` with rubrics as JSON files in the repo; Rescue has none.

OnStage has no tools yet; it should be able to use this feature later without new code.

## Goals

1. **One feature, its own app.** Documents, reviews, Cabinet, team portal and surveys move out of
   `rescue` into a new app with sport-neutral names. UI words: **Documents** and **Cabinet**
   everywhere ("Materials" goes away).
2. **Same model for every league.** A league has any number of **documents** (deliverables:
   TDP, poster, video, Rescue's engineering document, ...). Each document has its own
   requirement, hand-in mode, deadline, late rule, points, versions, reviewers and rubric.
   Inside a document, the existing block-and-question builder shapes what the team fills in.
   Rescue's current single document becomes its league's first document.
3. **Editable document types.** A site-level library of types, kept by site admins (the yearly
   RCJ defaults, replacing the JSON files). A tournament copies the types it wants and edits its
   copies. A league adds documents from the tournament's types or as one-offs; "Reset to type"
   restores a document from its type.
4. **Rescue's design, everyone's features.** The pages keep the Rescue look (league cards,
   buttons, the per-team table). The Materials features are rebuilt inside that design. Nothing
   either side offers today is lost (checklist below).
5. **Sidebar by permission.**
   - Tournament section: **Documents** and **Cabinet**, every sport, shown only to hosts and
     site admins.
   - Each sport group: **Documents** and **Cabinet**, the same pages filtered to that sport and
     to the leagues the user has the capability in; hidden when the user has it in none.
   - Committee and reviewers see only their leagues' teams, staff and files.
6. **Every team has a portal link.** Created with the team; existing teams get one by
   migration. The "Create portal link" button and both create views go.
7. **View as team.** Replaces "Open as host". Staff see exactly the team's portal and can act in
   it (upload, submit, answer surveys). A banner says "You are viewing as Team X. Anything you
   do here is saved for Team X and recorded as you." Every write is audited with the staff user
   as actor and the team named.
8. **Sidebar "Users & roles" is back** as the label of `tournament:staff_roles` (sidebar, page
   title, nav section). "Volunteer Accounts" stays only as the setup-wizard step name. (Renamed
   in `16031192`, #389.)

## Non-goals

- Interview scheduling that replaces Reservations (#294 plans it separately).
- An OnStage committee role or OnStage-specific screens. The feature is sport-agnostic, so
  OnStage only needs a role with the three capabilities later.
- Interviews, technical challenge, presentations (#435).
- Changing review/rubric semantics, scoring, award ranking maths, or the mail system.
- The #526–#533 review findings, except where this work deletes the code they are about.

## Anti-goals (a failure even if it works)

- A team's emailed portal link stops working.
- Any submitted file, version, answer, review or Cabinet file is lost or re-assigned.
- A committee member sees another sport's or league's teams, contacts or files.
- Rescue becomes a special case again (a "single-document mode", Rescue-only branches).
- Two pages or two URL names for one thing remain.

## Constraints

- The 8 stacked draft PRs are unmerged; this branch sits on top of them and will need rebases.
  Keep the move mechanical where possible so rebases stay tractable.
- Data stays in place: model moves keep their database tables (`db_table` +
  `SeparateDatabaseAndState`); no row copying.
- Team-facing URLs that were emailed (private portal links, document and Cabinet links inside
  the portal) must keep working: permanent redirects from the old paths, token preserved.
  Staff-facing old URLs may simply go (the stack is unreleased), except those already on `main`,
  which get redirects too.
- Archive lock, audit logging, `can()` capability checks and the access/archive test matrices
  (`core/tests/test_access_matrix.py`, `test_archive_lock.py`) keep covering every route.
- Repo conventions: AGENTS.md (claim issues, link with Closes/Refs), docs/DESIGN.md,
  docs/visibility-matrix.md.

## Approaches considered

| | What | Trade-off | Picked |
|---|---|---|---|
| A | Merge duplicate pages, keep code and `Rescue*` names in `rescue` | Smallest diff, no rebase pain; names stay wrong, "Rescue" owns a shared feature | no |
| **B** | **A, plus its own app with sport-neutral names** | Clean home that OnStage can use; large mechanical diff over files the stack touches | **yes** (user) |

Deliverables inside one document:

| | What | Trade-off | Picked |
|---|---|---|---|
| A | One document per league, one block per deliverable | Fewest concepts; one deadline, requirement, review and version history for all deliverables; undoes #529 | no |
| **B** | **Documents per deliverable, blocks inside each** | Per-deliverable deadline, requirement, points, reviewers; one extra level for hosts and teams | **yes** (user) |

Where types live:

| | What | Trade-off | Picked |
|---|---|---|---|
| A | Per tournament only | Simple; every event repeats its edits | no |
| **B** | **Site library + per-tournament copies** | Yearly RCJ defaults editable without a deploy; one more screen | **yes** (user) |

Rescue UI vs Materials UI as the base: the user chose the Rescue design. Investigation showed the
Rescue admin pages lack most #529 features, so the decision is "Rescue design, both feature sets".

## Design

### App and names

New app `documents` (my call on the name; the user-facing words are Documents and Cabinet).
It owns:

| Today (`rescue`) | New | Notes |
|---|---|---|
| `RescueTeamProfile` | `TeamPortal` | token, created with the team |
| `DocumentConfig` | `Document` | one deliverable of a league (or tournament-wide / sport-wide scope as today) |
| `MaterialsSeeded` | removed or folded into type copies | see Types |
| `TeamDocument` | `Submission` | a team's hand-in for one document |
| `TeamDocumentVersion` | `SubmissionVersion` | |
| `DocumentFile`, `DocumentAnswerImage` | `SubmissionFile`, `SubmissionImage` | |
| `DocumentReviewer`, `DocumentReview`, review blocks/questions/assignments | `Reviewer`, `Review`, ... | semantics unchanged |
| `CabinetFile` | `CabinetFile` | |
| `Survey` and answers | same names | surveys become global (#293) |
| — | `DocumentType` | new, see Types |

Model names are my calls; the builder may adjust them if a name collides, keeping them
sport-neutral. Tables keep their current names via `db_table`.

URL namespaces: `documents:`, `cabinet:`, `portal:`, `surveys:` (my call). All `rescue:document_*`,
`rescue:cabinet_*`, `rescue:team_portal_*`, `rescue:survey_*` and `materials:*` names go.
Rescue Reservations are removed entirely (user): models (migration dropping the tables), views,
URLs, templates, JS/CSS, portal card, sidebar entry, tests. Everything else in `rescue` (rounds,
fields, maps, runs, schedule) stays.

### Documents per league

- The hub lists one card per league (Rescue look, `document_admin.html`), each card listing its
  documents as rows: name, requirement (inline Required/Optional/Off), hand-in mode, deadline,
  points, type origin ("from type", "changed from type" + Reset, "custom"), handed-in and late
  counts, Edit. Header line per league with what is still open (no documents, no deadline,
  rubric missing, no reviewers, links not sent), as #529 does.
- Tabs or sub-pages keep #529's: Hand-ins by team (select, mail selected), Mail texts,
  Reviewers (with conflict rules), Shared files (Cabinet). The deadline bar with its shortcuts
  stays.
- The per-team table from Rescue (`document_teams.html`: enabled, public, deadline, penalty %,
  portal link) stays, per document.
- "Add document": from a template, or empty. A template needs no name: the document is named
  after it, with " (2)", " (3)" when the league already has one of that name, and the host lands
  on its edit page. An empty document needs a name. There are no default or standard
  documents: nothing is added to a league by itself and there is no "Use the standard items"
  button (user: each league sets up its own documents, they differ per league).
  `MaterialsSeeded` goes.
- "Created together" documents (`shared_key`, "shared with X" on the hub) stay (my call: it is
  a visible Soccer feature; nothing is lost).
- Document settings page: today's shared item page (`document_config.html` + builder), with
  attach-from-Cabinet (`cabinet_picker.js`) for every sport.
- Review pages (config, assignments with CSV import, status, queue, review form with versions)
  are already shared; they move and lose their duplicate URL names.
- Migration: Rescue's `kind="document"` rows become ordinary documents. `Kind.DOCUMENT` and its
  special cases (`_KIND` ContextVar, `_is_document`, `.exclude(kind=DOCUMENT)`,
  `_require_rescue_league`) go.

### Types

- `DocumentType`: name, description, hand-in mode (file with formats and max size / link /
  form), default blocks (questions), default requirement, points, counts-toward-ranking,
  unscored flag, scope (league / everyone), default rubric, sport (blank = any sport), year,
  `tournament` (null = site library), `source` (the site type a tournament copy came from),
  no "standard" flag (no default documents).
- Site library: edited by site admins (superusers) on a site-level page. Seeded by a data
  migration from today's `CATALOGUE` + `material_templates/2026/*.json` (Soccer) as plain
  templates to pick from. Types also carry the score mode (normalized / absolute), late
  policy and penalty, deadline zone, formats and max size. `soccer/materials.py` `CATALOGUE`,
  `load_template`, `blocks_for` and the JSON files are deleted afterwards.
- Tournament types: a host copies site types into the tournament (all of a sport's, or picked
  ones, with "Copy from library") and edits the copies. Nothing is copied by itself.
- A league's document keeps a link to the tournament type it came from. "Reset to type" copies
  the type's settings and rubric back (today's "Reset to template"). The hub names the template
  ("From <template>") and, once the document differs from it, calls it "Custom (from
  <template>)". File formats count as a difference only for a file hand-in.
- Editing a type never changes existing documents, and editing a document never changes its type.
- Existing data (my call): the migration gives every tournament that has documents a copy of
  the site types those documents came from (by `template_key`, year 2026) and links the
  documents to the copies, so "from type", "changed from type" and Reset keep working.

### Cabinet

- One Cabinet page with folders Everyone, per sport, per league, per team (as today). The
  tournament-level entry shows all; a sport entry shows Everyone (read-only for non-hosts), that
  sport's folder and the leagues and teams the user has `TEAM_RESOURCES` in.
- Every team (every sport) reaches its files through its portal, so the Cabinet scope question
  of #295 is closed: global.
- "Used by" (which documents link a file) stays.

### Team portal and View as team

- `TeamPortal` is created in the same transaction as the team (every creation path: forms, CSV
  import, CatiGoal import, factories). A data migration creates one for every existing team
  without one. Archived tournaments get none created.
- Portal actions on team pages, Cabinet folders and the documents team table: **View as team**,
  **Copy portal link**, **Regenerate link** (hosts only). No Create.
- View as team uses the existing account route (no token handed out). For staff who are not a
  contact of that team the portal renders as for the team, plus a banner (see Goals 7) with a
  "Back to <page>" link. A contact of the team sees no banner. A signed-in user opening the
  private token link is treated as the team, no banner (my calls). Writes are allowed. Audit
  entries carry the staff user as actor plus `additional_data`
  `{"source": "portal", "team": <pk>, "as_team": true}`.
- Surveys: no behaviour change beyond the move (they are already tournament-level with league
  and team targeting); each sport group keeps its Surveys entry (my call).
- Who may view as team: hosts, site admins, and anyone with `TEAM_RESOURCES` or
  `DOCS_CONFIGURE` in the team's league. Reviewers alone may not.
- Old portal URLs under `rescue/` and `materials/` redirect (308) to the new ones, token kept.

### Permissions

| Capability | Covers | Held by default |
|---|---|---|
| `DOCS_CONFIGURE` | documents, types (tournament), review setup, mail texts, team table | hosts, each sport's committee |
| `DOCS_REVIEW` | reviewing assigned submissions | reviewers, committees |
| `TEAM_RESOURCES` | Cabinet, surveys, portal links, View as team | hosts, each sport's committee |
| site admin (superuser) | the site type library | site admins |

- `RESCUE_TEAM_SERVICES` is removed with Reservations; its portal-link duties move to
  `TEAM_RESOURCES`. Role and access-matrix entries are updated.
- All three checks are per league (`can(user, tournament, cap, league=...)`); lists filter to
  leagues where the user holds the cap. Tournament-wide (Everyone / sport-wide) documents and
  folders: edit needs the cap in every league they reach, or host (today's rule for wide items).
- Committee roles keep their current cap sets; no role gains access to another sport.

### Sidebar

- Tournament section (hosts and site admins only): Documents, Cabinet.
- Sport groups: Documents, Cabinet, Surveys, each pointing at the same pages with the sport
  filter, shown when the user holds the cap in any league of that sport. Soccer's "Materials"
  entry is renamed Documents.
- Site menu (site admins): Document types (library).
- "Users & roles" label restored (Goal 8).

### Feature checklist (nothing lost)

From Rescue: league cards and buttons, per-team table (enabled, public, deadline, penalty,
portal link), surveys, review config/assignments (CSV import)/status/queue/form with versions,
block-and-question builder, portal document card.
From Materials (#529): several documents per league, add from type / empty,
reset to type, requirement Required/Optional/Off, hand-in file/link/form with formats and size,
scope (league/everyone/sport), deadline bar and shortcuts, deadline zone, late policy and
penalty, points and counts-toward-ranking, Hand-ins by team with mail selected, Mail texts,
Reviewers tab with conflict rules, Shared files / attach from Cabinet, community award vote and
results, award ranking input, header warnings and to-do items, delete/reset confirmations,
portal cards per document.

### Tests

- Tests move with the code; duplicate tests that exist once per URL namespace become one.
- The access and archive matrices list the new route names; removed names leave them.
- New behaviour gets tests: portal created with every team and by migration; View as team
  banner, writes allowed and audit fields; sidebar visibility per role (host, committee of
  each sport, reviewer, none); per-league filtering of lists; type copy and reset; old team
  URLs redirect with token kept; migrated Rescue document behaves as a normal document.

## Decisions from the review round

1. **Weights per document** (user): in each league, the documents that count toward the
   ranking each get a weight in percent; the weights add up to 100%, and the host sets them
   (the hub shows the sum and refuses to save a set that does not add up to 100%; a single
   counting document is 100%). The league's document score is the weighted sum of the
   documents' normalized scores (0–100). How much the document score is worth in the league's
   overall ranking stays a league setting: Rescue keeps its 20% of the stage ranking; Soccer's
   award ranking gets "documents are worth N points" with N = today's sum of `ranking_points`
   (13 for TDP 7, poster 5, video 1), and the migration sets each Soccer document's weight to
   its points share (my call: this gives exactly today's award totals). The migrated Rescue
   document counts with 100%.
2. **Late hand-ins in View as team** (proposal, not objected): staff keep today's bypass of
   deadline, disabled and closed-survey gates. A hand-in is still marked late by the clock and
   late penalties apply as for the team. The banner adds "Closed for teams since <time>".
3. **No default documents** (user). Each league sets up its own documents; there is no
   standard type for any sport. Migrated Rescue documents stay ordinary documents of their
   league (name kept, no type link); enabled ones become Required, disabled ones Off.
4. **Missing hand-ins are not a host to-do, in every league** (user). The "Required materials
   still missing" to-do items and panel (`soccer/todo.py` `_item_rows`, `rescue/materials.py`
   `materials_todo` / `TODO_GROUPS`) go. Missing hand-ins appear only in the mail filter "Still
   has to hand in". Setup to-dos (no deadline, rubric missing, no reviewers, links not sent)
   stay.

## Left to the builder

- Exact model and URL names within the rules above, migration splitting and order.
- Page layout details inside the Rescue design (tabs vs sub-pages for Hand-ins, Mail texts,
  Reviewers, Shared files).
- Removing dead code that the move makes obsolete (classic duplicates, `materials` wrappers).
