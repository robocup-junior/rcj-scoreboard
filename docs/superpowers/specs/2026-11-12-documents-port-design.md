# Documents port onto main: design

Date: 2026-11-12. Branch `feat/documents-port` from `main` 7d2da780. Refs #402.

## Intent

Replace main's documents, materials, Cabinet, review, portal and survey code (spread over `rescue/` and `soccer/materials.py`, `core/urls_materials.py`) with the sport-neutral `documents` app from local branch `feat/documents-cabinet-main` (9d13ac7c, "the branch"). The branch is the behaviour reference: its spec `docs/superpowers/specs/2026-11-08-documents-cabinet-on-main.md` (Part B plus its superseding header) and `2026-11-09-review-auto-assign-design.md` on that branch. Where this document differs, this document wins.

Why: the branch is the organiser workflow the user designed (hub, editor tabs, rubric ranges, side-by-side review with autosave, auto-assign, templates library, View as team). Main's #529 materials system is superseded.

This PR covers the organiser side. Later PRs, not here: surveys become documents (then Surveys is removed), document groups (several leagues / a sport / everyone), the team portal redesign.

## Approaches

1. **Fresh copy onto main (chosen).** New branch from main; copy `documents/`, its templates and JS; adapt to main's core as it is now; delete the old code. Cost: adaptation work across core touchpoints. Gain: main's current code is the base, no conflict resolution.
2. Merge or rebase the branch onto main. The branch forked at 0bf78553 (2026-10-30); main has ~2,300 commits since, many in the same files (#529 rewrote the materials code). Conflicts in most of ~290 files. Rejected.
3. Start from closed PR #534 (closer to main) and cherry-pick the branch's later work. #534 lacks the branch's review form, auto-assign, rubric ranges and OnStage roles, and contradicts the branch on assignment. Rejected.

## Decisions (user, 2026-11-12)

### Base and data
- Copy, not merge (above). Where main and the branch both have a shared piece (affiliation, pick list `core/widgets.py` incl. `PickGroup`, `core/picklists.py`, `core/saved_filters.py`, `confirm_forms.js`, `copy_link.js`, `auto-submit.js`), **main's version wins**; add only what the documents pages lack (e.g. `sport_key`, `leagues_cleaner(within=)`, `filter_chips(carry=)` if needed, `tab_swap.js`, `select_rows.js`). The branch's code is changed to call main's versions. No duplicates.
- No production data exists. Old tables are dropped, nothing is copied. Every team gets a `TeamPortal` row (data migration). No redirects for old `rescue/…` or `materials/…` URLs.
- Delete main's old code: `rescue/{documents,materials,cabinet,surveys,review,portal,submissions,reservations,deadlines,conflicts}.py` and their templates/templatetags/JS/tests, `soccer/materials.py`, `soccer/material_templates/`, `core/urls_materials.py`. (Check each file for non-document code before deleting; e.g. `rescue/conflicts.py`, `rescue/deadlines.py` may be shared.)
- Migrations: new `documents` app migrations from scratch against main; a `rescue` migration drops the old document/cabinet/survey/review/reservation tables and the leftover `RescueTeamProfile` if nothing else uses it; core migrations remove fields that go away (see below).

### Documents
- **A document belongs to exactly one league.** Removed from the branch: wide documents (`Document.league` becomes required; `Document.sport` removed; `wide_sports`; `settings_wide`/`files_wide`/`delete_wide` routes; "shared with all teams" pills; the wide-name constraint) and "created together" (`shared_key`, `link_shared`, the "These leagues" select, "shared with …" on the hub).
- Hub: one collapsible card per league (`<details>`, as the branch).
- Documents area tabs: **Documents · Status · Reviewers · Ranking · Templates**.
- Kept as the branch: requirement/hand-in/deadline/AoE/late policy, editor (General/Blocks/Rubric, one Save), weights saved as you type, score modes, unscored/review-only, rubric ranges, versions, Team access page with **Enabled** and **Public** columns (`Submission.public` kept: meaning "team shares this hand-in with other teams"; the team-side checkbox and a shared collection come with the portal redesign), choice question + `documents:results` + team import (region/organization filters), audit registration as the branch.

### Templates
- Site library as the branch (superusers; import/export JSON; Copy to tournament; Update from library; Update from template per part). Ship `documents/library/rcj-templates.json`, merging in main's `soccer/material_templates/2026/*.json` where newer.
- A template has one **For** setting: **Everyone** (offered in every league) or one sport (offered only in that sport's leagues). This replaces the branch's `scope` (league/everyone) + `sport` pair. Committees edit templates of their sport; hosts all.
- Nothing is created or offered automatically when a league is created (main's soccer auto-offer goes).

### Reviewers
- Branch model: assignment per document with auto-assign preview/apply; no CSV import.
- Four conflict rules (mentor, recorded, organization, region) as the branch; per-tournament switch kept (branch `DocumentSettings.conflicts_off`; main's `Tournament.materials_conflicts_off` is removed in favour of it).
- **Removed:** the Review status page and its "Reviews with a conflict of interest" panel.
- OnStage roles (committee, judge, document reviewer) and volunteer fields `preferred_roles`, `review_time` come with the port.

### Ranking tab (new)
- Filter bar (saved filter convention): League pick list, Team search.
- One card per league; rows: Team, one column per counting document (normalized %), **Total** (= `league_document_score`, 0–100), sorted by Total. No weight column. Review-only/unscored documents not shown. A team with no reviews shows 0 with a muted "not reviewed". League with no counting document: "No document counts toward the ranking in this league."
- It replaces nothing. Rescue stage ranking keeps reading `league_document_score`.

### Kept main features, rewired to `documents`
- **Soccer award page** (`soccer/award_ranking.py`, `AwardScore`, `Tournament.award_scoring`): stays; its document points read the new documents/scoring.
- **Reminder messages:** main's hand-in reminder purpose, missing-hand-in recipient filter and editable reminder text stay, rewired. Hub league card "Send a reminder" and Status "Message the selected teams" open main's compose with the reminder purpose and the teams preselected (missing teams / ticked teams).
- **Remind reviewers:** one button on Status; follows the Status filter (league, document); opens compose addressed to every reviewer with unfinished reviews in scope; text lists their open reviews.
- **Removed:** the hand-in **link** message everywhere (mail purpose, default text, hub "Sent … to N teams" status, "link not sent" to-do).
- **Wizard** hand-in step and **to-do** items: kept, rewired (minus the link to-do).
- **Archive lock:** kept on every new document/cabinet/review write.
- Notifications' portal link: rewired to the new portal URL.

### Portal
- **No token link.** `TeamPortal.access_token`, Copy portal link, Regenerate link and `<token>` in portal URLs are gone.
- Teams reach the portal via main's contact sign-in (registered email, Switch team). Staff use **View as team** (branch behaviour: banner, acting allowed, audit as staff with `as_team`).
- Portal home keeps main's schedule and calendar untouched.
- Messages carry the plain portal URL; an unsigned visitor goes through contact sign-in, then back.

### Cabinet
- All four folder kinds as the branch: Everyone (hosts), All <Sport> teams (hosts + that committee), League, Team. Team sees own, league, sport, Everyone.

### Sidebar
- As the branch: tournament section Documents + Cabinet (hosts); per sport Documents, Cabinet, Surveys (filtered); site menu Document templates (superusers); My reviews (reviewers).
- Surveys stay a separate feature (moved into `documents` as the branch did) until the surveys PR.

### Removed outright
- Rescue reservations (model, views, portal card, sidebar tool, templates, tests).

## Delivery and verification
- One draft PR from `feat/documents-port`, `Refs #402`; commits: copy app → adapt to main's core → rewire each kept feature → delete old code and migrations.
- Port the branch's `documents/tests` (minus removed features); remove or rewrite main's tests of deleted code; `core/tests/test_access_matrix.py` and `tests/test_urls.py` list every new route. Full pytest, `ruff check .`, `ruff format --check .`, browser tests green before leaving draft.
- Rebuild the local `rcj-test` environment (:8001) from the branch.

## Left to the builder
- Exact module split inside `documents/`, migration numbering, which old `rescue` helpers are shared and survive, how compose is prefilled (query params vs session), test file layout.

## Calls made after the builder check (marked: builder's call, check while reading)

- **Token storage:** main already moved the portal token onto `Team.portal_token` (core 0064/0065). It is dropped, with its audit exclusion, `activity_tags` "link issued" wording and every URL builder (mail click-tracking, `core/notifications/outbox.py`, `core/templatetags/team_tags.py`). They build the plain portal URL (decision Q13).
- **No `TeamPortal` model:** without a token it holds nothing. `Submission` (and the branch's other portal FKs) point at `core.Team` directly. View as team's `as_team` audit data references the team and the staff user.
- **Every main caller of deleted `rescue.*` modules is in scope** and rewired or removed in the same commit as the deletion: `core/mail_recipients.py`, `core/mail_views.py`, `core/builtin_roles.py`, `core/context_processors.py`, `core/nav_sections.py`, `core/sports.py`, `core/richtext.py`, `core/activity_tags.py`, `core/templatetags/team_tags.py`, `core/notifications/outbox.py`, `soccer/award_ranking.py`, `soccer/todo.py`, `rescue/todo.py`, `rescue/ranking.py`, `core/wizard.py`, and their tests.
- **Conflict switch:** `DocumentSettings.conflicts_off` is added and `Tournament.materials_conflicts_off` removed in the same release; no data copy (no production data).
- **Template "For" field:** one field `audience` = `""` (Everyone) or a `League.Type` value. `rcj-templates.json` is rewritten to it (`scope`/`sport` gone); no mapping migration needed (no installed data).
- **Add document opens an unsaved editor (2026-11-26):** the hub card's add form is a GET to `leagues/<abbrev>/documents/add/?type=&name=&next=` (`DocumentAddView`), the editor of an unsaved document built by `new_document` (a template's settings and blocks, its rubric seeded in the Rubric tab). Only Save stores it, with the template's rubric; Cancel leaves nothing. Names stay unique per league, any case (the rule before this change): refused on Add (back to the hub card) and on Save (`DocumentForm.clean_name`). A template add with no name still takes `free_name`; an empty document with no name is refused on Add and on Save (back to the hub card). A hand-in mode changed before the first Save swaps in that mode's questions, as for a saved document. Team access and "Update from template" appear once saved; the Cabinet picker uses `add/files/` (the league's scope). Same pattern as interviews' `InterviewAddView` (PR #568); a shared base is a follow-up once #568 is merged.
