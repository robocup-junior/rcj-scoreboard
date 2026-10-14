# Public tournament site

**Status:** proposed: open decisions (draft PR)
**Date:** 2026-10-14
**Source:** 2026-10-13 soccer + rescue walkthrough, "Rankings and the public view" (44:44–51:52) and the team portal part (1:21–1:28); decisions D-PUB-00-1, D-PUB-00-2, D-PUB-01-1, D-PUB-03-1, D-PUB-03-2, D-PUB-05-1, D-PUB-06-1, D-PUB-08-1, D-SETUP-09-1; issue drafts PUB-00 to PUB-08, PUB-10, PUB-11 (PUB-09 was merged into AUTH-10), SETUP-09 (visibility part only)
**Related specs:** [`2026-04-15-rcj-scoreboard-design.md`](2026-04-15-rcj-scoreboard-design.md) §11 (the binary `is_public` model this spec extends), [`2026-09-30-league-scoped-access-navigation-design.md`](2026-09-30-league-scoped-access-navigation-design.md) (its non-goals leave public pages to this spec), federation proposal on branch `docs/federation-proposal` (`docs/superpowers/specs/2026-10-08-federation-design.md`: public team profiles, "public sees current values only")
**Depends on / blocks:** depends on [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`) for who sees what (ACCESS-00, D-ACCESS-00-3 = D-PUB-03-3). Coordinates with [2026-10-14-navigation-tree-design.md](2026-10-14-navigation-tree-design.md) (`docs/spec-navigation-tree`; what members see at `/t/<slug>/`), [2026-10-14-tournament-setup-league-catalog-design.md](2026-10-14-tournament-setup-league-catalog-design.md) (`docs/spec-setup-catalog`; SETUP-03 checklist, SETUP-09), [2026-10-14-rescue-competition-model-design.md](2026-10-14-rescue-competition-model-design.md) (`docs/spec-rescue-competition-model`; D-RES-12-2 round scope, RES-08 draft maps), [2026-10-14-team-facing-features-design.md](2026-10-14-team-facing-features-design.md) (`docs/spec-team-facing-features`; Reservations removal, the tournament-wide team portal of D-RDOC-08-1; interview models themselves come from #173/#174) and [2026-10-14-accounts-cms-integration-design.md](2026-10-14-accounts-cms-integration-design.md) (`docs/spec-accounts-cms`; AUTH-10 portal link and sign-in).

> **Security fixes that need no decision.** PUB-01 and PUB-02 are leaks on `main` today. Anyone can download every rescue map of a stage as a PDF or JSON, **drafts included**, and anyone can list every run with its map and score, **even when the ranking is not disclosed**. Teams can use this to pre-map, which the rules forbid. These fixes do not depend on anything in this spec. They should go in a **separate small PR now**, before any tournament is made public in production. See [Implementation plan](#implementation-plan), item 1.

## Summary

A public tournament today shows the host UI with the write buttons refused. Nobody designed what the public sees. As a result, some pages leak (rescue maps including drafts, the run list with maps and scores, the schedule generator), some pages are Forbidden although the public should read them (technical challenge scores), and some pages show internal settings ("Visibility", "Soccer third place"). The meeting agreed not to patch host pages one by one. Instead, both sports get a purpose-made public site: a landing page, schedule, scores, rankings, a "where do I need to be" page per team, and a rotating display with a QR code that replaces the rescue PowerPoint and the CatiGoal screen.

This spec settles: how the public pages are built (separate views, or host pages with controls hidden), what the host switches on, what rescue "Disclose publicly" means and how finely it can be set, how many display URLs a tournament has, whether per-team pages are public, what to do with the unused document "public" checkbox, and where going public fits in setup. It does **not** define roles. Who may see what inside the organization is in [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`).

## Decisions

| ID | Question | Options | Meeting leaning | Suggested default | Decided by | Unblocks |
|---|---|---|---|---|---|---|
| [D-PUB-00-1](#d-pub-00-1-separate-public-pages-or-role-aware-host-pages) | Separate public pages, or host pages with controls hidden per role? | A) separate namespace · B) role-aware host pages · C) hybrid | A or C (50:30, 1:27:15) | **C**: new public views under `/t/<slug>/`, host pages member-only | maintainers | PUB-04, PUB-05, PUB-06, PUB-10 |
| [D-PUB-00-2](#d-pub-00-2-what-controls-what-a-public-tournament-shows) | What controls what a public tournament shows, the same in both sports? (also D-ACCESS-05-2) | A) `is_public` only · B) `is_public` + per-section switches · C) per-stage disclose in both · D) status quo | B (50:33) | **B**, with rescue's per-stage publication kept as a second gate for rescue scores | all (soccer + rescue) | PUB-03, PUB-04, PUB-05, PUB-10, PUB-11, ACCESS-05 |
| [D-PUB-01-1](#d-pub-01-1-may-a-rescue-map-become-public-after-it-has-been-played) | May a rescue map become public after all its runs are played? | A) never · B) automatically · C) host switch | none on "after"; pre-mapping not allowed (47:58) | **A** for now; C later if rescue wants it | rescue | PUB-04, PUB-06 |
| [D-PUB-03-1](#d-pub-03-1-what-does-disclosed-cover) | What does rescue "disclosed" cover? | A) ranking only · B) ranking + run scores · C) all public score output of the stage | none (45:16 unanswered) | **C** | rescue | PUB-03, PUB-04, PUB-05, PUB-11 |
| [D-PUB-03-2](#d-pub-03-2-how-finely-is-disclosure-set) | How finely is disclosure set? | A) per stage · B) per day/round · C) per stage + "up to round N" | B or C (50:43) | **B, per round** (a set of published rounds per stage) | rescue | PUB-03, PUB-04, PUB-11 |
| [D-PUB-05-1](#d-pub-05-1-how-many-display-urls-does-a-tournament-have) | How many display URLs per tournament? | A) one · B) one per league · C) host-configured screens | none; singular "a URL" (51:00) | **A**, plus an optional league filter | all | PUB-05, PUB-11 |
| [D-PUB-06-1](#d-pub-06-1-is-the-per-team-page-public-or-private) | Is the per-team "where do I need to be" page public? | A) public · B) portal only · C) both | A (50:43) | **C**, built as A first | all | PUB-05, PUB-06, PUB-10 |
| [D-PUB-08-1](#d-pub-08-1-what-should-the-document-public-flag-do) | What should the per-team document "public" flag do? | A) remove · B) public document page · C) keep hidden | none (1:26:02) | **A** remove | rescue | PUB-08 |
| [D-SETUP-09-1](#d-setup-09-1-is-visibility-part-of-setup) | Is visibility part of setup? | A) create form · B) wizard step · C) checklist item · D) Edit only | none (46:02) | **C** "Go public" checklist item, linking to the Public page settings | maintainers | SETUP-09 (visibility), PUB-11 |

Every "suggested default" is a proposal to accept or reject in review. None of them is decided.

### D-PUB-00-1: Separate public pages, or role-aware host pages?

**Context.** David made the test tournament public and opened it in an incognito tab (44:44 onward). (46:31) "I think the whole public side needs to be checked." (49:54) "we will need to remodel all the public-facing backend logic." (50:30) "it probably just needs to be a new thing that specifically has a nice layout that makes sense for scores". Later, about team documents: (1:27:15) "that is part of the public-facing overview interface that is still to be created, because you already established that this is not going to be the final public-facing interface."

Today one mixin decides everything: `PublicOrMemberMixin` (`core/mixins.py:94`) lets anyone through when `is_public=True`. 26 tournament routes use it. The v1 spec chose this on purpose (§11: "a single `PublicOrMemberMixin` on tournament-scoped read views. No special-casing"). The rescue port then put the same mixin on host pages and only checked the POST, which produced the leaks (PUB-01, PUB-02).

| Before (desktop) | Before (phone, 390 px) |
|---|---|
| ![before: tournament dashboard as an anonymous visitor](../../design-review-2026-10/public-tournament-site/pub-before-dashboard.png) | ![before: the same page on a phone](../../design-review-2026-10/public-tournament-site/pub-before-landing-mobile.png) |

**Options.**

- **A) Separate public namespace**, for example `/p/<slug>/…`, with its own views and templates.
  - Data model: none.
  - UI: a clean public layout. One URL prefix means "public", which is easy to audit.
  - Migration: the pages that are public today (`soccer:stage_standings`, `soccer:next_matches`, `tournament:team_list_all`, and `soccer:schedule` from PR #217) either move, and need redirects so printed links keep working, or exist twice.
  - Effort: M–L. Every public concept gets two URLs (host and public).
- **B) Keep the `/t/<slug>/…` host pages and hide controls per role.**
  - Data model: none.
  - UI: spectators keep seeing host layouts (Properties panel, stage hubs, run filters), which is what the meeting rejected.
  - Migration: none.
  - Effort: S at first, then permanent. Every host page needs a role audit, now and for every page added later. This is the pattern that caused PUB-01 and PUB-02.
- **C) Hybrid.** New, purpose-made public views live under the existing `/t/<slug>/` prefix (landing, schedule, scores, rankings, team page, display). All host pages are locked to members.
  - Data model: none.
  - UI: one public layout (no sidebar, phone-first) shared by soccer and rescue. Existing public URLs keep working.
  - Migration: the existing public soccer pages are restyled into the public layout and keep their URLs. The rescue host pages switch from `PublicOrMemberMixin` to a role mixin.
  - Effort: M. The rule is simple to state and test: a view is either a public view (in one module, reading only published data through one helper) or member-only.

**Suggested default:** **C.** It keeps every URL that is public today (including the soccer `/display/` pages and PR #217's `/schedule/`), it is what the meeting described ("a new thing… a nice layout"), and the security fix (item 1 below) is already the "lock host pages" half of it. _Proposal; not decided._

**Outcome:** _pending_

### D-PUB-00-2: What controls what a public tournament shows?

**Context.** (50:33) "We were also thinking about a rotating content thing, where we can just enable stuff to be public". (51:19) about CatiGoal's screen: "It doesn't publish absolutely everything". Today there are two switches. `Tournament.is_public` (`core/models.py:142`) is everything or nothing. `RescueRankingConfig.disclose` (`rescue/models.py:351`) is per rescue stage. Soccer standings have no switch; they are public whenever the tournament is. The `is_public` help text (`core/forms/tournament.py:86-91`) promises "the schedule, standings and results", which was neither complete nor accurate (maps and the generator were also public). This is the same question as D-ACCESS-05-2 in [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`).

![after: host "Public page" settings (mockup)](../../design-review-2026-10/public-tournament-site/pub-after-public-settings.png)

**Options.**

- **A) `is_public` only.** Everything on the public pages appears at once.
  - Data model: none.
  - UI: one checkbox. The host cannot publish the schedule before the rankings, or hide per-team pages.
  - Migration: none. Effort: S.
- **B) `is_public` plus host-chosen per-section switches** (schedule, scores per day, rankings, interviews, per-team pages, display panels), the same for soccer and rescue.
  - Data model: one settings row per tournament (sketch in [Proposed design](#data-model)).
  - UI: the "Public page" settings screen above.
  - Migration: soccer standings stop being implicitly public. For tournaments that are already public, a data migration turns on "schedule" and "rankings", so nothing that is visible today disappears without a host noticing.
  - Effort: M.
- **C) `is_public` plus a per-stage "disclose" switch in both sports** (soccer gets rescue's switch).
  - Data model: `disclose` on soccer stages too.
  - UI: one more checkbox per stage. There is still no switch for the schedule, interviews or team pages.
  - Effort: S–M.
- **D) Status quo.** Soccer standings are always public, rescue has per-stage disclose only. Effort: none. The two sports keep behaving differently, which the meeting did not want ("Same for soccer", 51:19).

**Suggested default:** **B**, with rescue's per-stage publication (D-PUB-03-1/2) kept as a *second* gate for rescue scores and rankings. A rescue stage's scores appear only when the "Scores" or "Rankings" section is on **and** the stage has published them. Soccer needs no per-stage gate because its standings are meant to be live. This is the meeting's leaning, and the mockups already assume it. _Proposal; not decided._

**Outcome:** _pending_

### D-PUB-01-1: May a rescue map become public after it has been played?

**Context.** (47:16) "I can download a PDF of the maps, though. I'm not sure if that's on purpose." (47:47–47:55) "The fact that you can see the schedule, that you can see the maps, it shouldn't be in the public-facing interface." / "participants are not able to download tomorrow's map". (47:58) "Why not?" / "pre-mapping is still not allowed". (48:40) "I also like how the download includes the draft map." Before play, maps are host-only; that part is decided. This decision is only about **after** play.

| Maps list (anonymous) | PDF, including the draft map | Map editor (anonymous) |
|---|---|---|
| ![before: maps list as an anonymous visitor](../../design-review-2026-10/public-tournament-site/pub-before-maps-list.png) | ![before: maps PDF with a draft map](../../design-review-2026-10/public-tournament-site/pub-before-maps-pdf.png) | ![before: map editor as an anonymous visitor](../../design-review-2026-10/public-tournament-site/pub-before-map-editor.png) |

**Options.**

- **A) Never.** Maps stay host-only.
  - Data model: none. UI: no map names or images on any public page.
  - Effort: none beyond the security fix, which ships exactly this.
- **B) Automatically, once no unplayed run uses the map.**
  - Data model: none; it is computed from `RescueRun.status`.
  - Risk: schedules are often generated round by round. A map with no unplayed runs at 18:00 can be assigned to tomorrow's round at 20:00, and by then it has already been public. "No unplayed run" is not the same as "never used again".
  - Effort: S–M.
- **C) A host switch per map or per stage** ("publish played maps").
  - Data model: a boolean on `RescueMap` (`rescue/models.py:166`) or on the stage's publication settings.
  - UI: a toggle on the maps list. A host who publishes too early is the only risk.
  - Effort: S–M.

**Suggested default:** **A for now.** It is what the security fix ships anyway, and nobody at the meeting asked for maps to be public after play. If rescue wants to publish maps after the event, add C later; it fits on top of A without migration trouble. B is not recommended because of the re-scheduling risk above. _Proposal; this one is for the rescue people._

**Outcome:** _pending_

### D-PUB-03-1: What does "disclosed" cover?

**Context.** (45:16) "What does this 'disclose publicly' do?" / "I'm not sure. Maybe there's a public backend." Nobody answered. In the code, an unticked box makes the stage ranking and its print view return 404 to anyone who is not a member or host (`rescue/views.py:1145` `_can_view_ranking`, used by `RescueRankingView` at `:1158` and `RescueRankingPrintView` at `:1209`). The box does not hide scores: the run overview shows every run's score to the public whatever the setting is (PUB-02). The checkbox has no help text (`templates/rescue/ranking.html:35`). In the CMS it was a league-level setting; the port moved it to the stage (`rescue/models.py:319-322`).

![before: ranking settings with the bare "Disclose publicly" checkbox](../../design-review-2026-10/public-tournament-site/pub-before-ranking-disclose.png)

**Options.**

- **A) The ranking table only** (current behaviour, once PUB-02 closes the run-overview bypass).
  - Per-run scores and technical challenge scores need some other rule.
- **B) The ranking plus per-run scores.**
  - Technical challenge scores and the display panels still need their own rule.
- **C) The master switch for all public rescue score output of the stage:** ranking, per-run scores, technical challenge scores and display panels.
  - Data model: the technical challenge stage has no `RescueRankingConfig` today (`RUN_STAGE_TYPES`, `rescue/models.py:33-39`). It either gets a publication row of its own or follows its league's run stage. The first is simpler to explain.
  - UI: one switch per stage, with help text saying "nothing scored in this stage is public until you publish it".

**Suggested default:** **C.** Hosts get one switch to understand, and every public number about a stage passes through the same gate, so no other page can bypass it the way the run overview does today. The label should change from "Disclose publicly" to something like "Publish results" with help text. For the ranking modes that blend in document review and technical challenge scores (`rescue/models.py:336-344`), the public ranking shows them only as part of the total unless rescue asks otherwise. _Proposal; for the rescue people._

**Outcome:** _pending_

### D-PUB-03-2: How finely is disclosure set?

**Context.** (50:43) "these are the scores for the first four runs, like the first day, and then ranking tables". The host wants to publish day 1 while day 2 is still running. Data today: `RescueRun` has `round`, `start_time` and `status` (`rescue/models.py:206-244`). `RescueRound` is tournament-wide, has only a name and is ordered by name (`rescue/models.py:120-133`). Whether rounds stay tournament-wide is D-RES-12-2 in [2026-10-14-rescue-competition-model-design.md](2026-10-14-rescue-competition-model-design.md) (`docs/spec-rescue-competition-model`).

![after: rescue scores per day, R1 published and R2 not yet (mockup)](../../design-review-2026-10/public-tournament-site/pub-after-scores-day.png)

**Options.**

- **A) Per stage** (current). Everything or nothing. To show day 1, the host has to publish day 2's partial results too.
- **B) Per day or per round.** The host ticks which rounds of the stage are published.
  - Data model: a set of published rounds per stage (many-to-many to `RescueRound`). It works without a round order, and it survives D-RES-12-2 whichever way that goes. Per *day* could be derived from `start_time` in the tournament time zone instead, but organizers think in rounds (R1…R8), and a round can cross midnight.
  - UI: a row of round checkboxes on the stage's publication setting.
  - Effort: M.
- **C) Per stage plus a "published up to round N" marker.**
  - Data model: a foreign key to the last published round. It needs a round *order*, which does not exist (rounds sort by name, so "R10" comes before "R2").
  - UI: a single dropdown. Effort: S–M plus an order field.

**Suggested default:** **B, per round.** The stage setting becomes a three-way choice: *nothing* / *selected rounds* / *everything*. Existing `disclose=True` maps to *everything* and `False` to *nothing*. The public ranking is computed **only from published runs**, so an unpublished round cannot leak through the ranking total either. _Proposal; for the rescue people._

**Outcome:** _pending_

### D-PUB-05-1: How many display URLs does a tournament have?

**Context.** (50:33–51:12) "…Basically what we did with a stupid PowerPoint. We want to have a public-facing URL that we can just open up on a screen, or put on a QR code, and then they get all the information from there." (51:19–51:34) soccer uses CatiGoal's screen and has to add "the interview rooms as fields that we schedule matches on that are interviews, which is a bit clunky". The nearest building block is the soccer display: `soccer/views/display.py:61` `NextMatchesView`, refreshing every 30 s (`:13`), mounted at the tournament level (`/t/<slug>/display/`, `soccer/urls.py:106`) and per league (`/t/<slug>/leagues/<abbrev>/display/`, `soccer/urls.py:86`).

![after: rotating display at 1920×1080 (mockup)](../../design-review-2026-10/public-tournament-site/pub-after-display.png)

**Options.**

- **A) One rotating URL per tournament, covering all leagues.**
  - Data model: a panel list on the tournament's public settings.
  - URL: it takes over `/t/<slug>/display/`. Today's "next matches" view becomes one panel, so existing bookmarks keep working.
  - Effort: M.
- **B) One per league.**
  - Data model: a panel list per league.
  - UI: rescue and soccer halls can show different screens, but the host configures one display per league (seven in the test tournament).
  - Effort: M.
- **C) Any number of host-configured "screens"**, each with its own panel list (the CatiGoal model).
  - Data model: a `DisplayScreen` model (name, slug, panels, interval).
  - UI: most flexible, and most to set up.
  - Effort: L.

**Suggested default:** **A**, plus an optional `?league=<abbrev>` filter on the same URL so a rescue-only hall can show rescue panels. That covers B's main use without a second settings screen. C can be added later without breaking A's URL: the tournament display simply becomes the first screen. _Proposal; not decided._

**Outcome:** _pending_

### D-PUB-06-1: Is the per-team page public or private?

**Context.** (50:43–51:00) "and then per team: 'These are all the places you have to be, and the times.'" It was described as part of the public rotating content. Nobody discussed the portal. The data on this page (team name, time, field, round) is already public on the public schedule (PR #217 shows team names per match). The only new item is the interview time and room, which needs the interview models from #178.

| Public team page, phone (mockup) | Team portal with a schedule card (mockup) |
|---|---|
| ![after: "where do I need to be" for one team on a phone](../../design-review-2026-10/public-tournament-site/pub-after-team-mobile.png) | ![after: team portal with a "Your schedule" card](../../design-review-2026-10/public-tournament-site/pub-after-portal.png) |

**Options.**

- **A) Public**, reached from the landing or a QR code through a team picker.
  - Data model: none. UI: the page on the left. Effort: M.
- **B) Private**, as a card in the team portal (`rescue/portal.py:67` `TeamPortalHomeView`, secret link).
  - Rescue only until the portal is made tournament-wide (D-RDOC-08-1, [2026-10-14-team-facing-features-design.md](2026-10-14-team-facing-features-design.md) (`docs/spec-team-facing-features`)). Soccer teams get no portal link from the UI today.
  - Effort: S–M.
- **C) Both.** The public page shows times and places only. The portal card reuses the same partial.
  - Effort: M + S.

**Suggested default:** **C, built as A first.** The public page is what the meeting asked for, and it reveals nothing that is not already on the public schedule. The portal card is a small follow-up that reuses the same template partial once AUTH-10 lands. The team picker could also accept several teams (`?team=12&team=15`). That would cover the schedule half of #206 (mentor view across teams) without needing a mentor identity; this is only a suggestion. _Proposal; not decided._

**Outcome:** _pending_

### D-PUB-08-1: What should the document "public" flag do?

**Context.** (1:24:28) "What does this box that says 'public' do?" / "That's a good question." (1:25:56–1:26:03) "being able to see it publicly would require some sort of URL that leads to their submission that is not their own secret URL, because that one also works for submitting." / "No, those definitely are two different use cases." (1:28:45) "ticking 'public' and saving the value to true for the team did nothing." The field is `RescueTeamDocument.public` (`rescue/documents.py:296`). Its docstring (`:289`) says it is for "the (deferred) reviewer scoring sub-slice". It is exposed by `rescue/forms.py:1028` and rendered at `templates/rescue/document_teams.html:70`. Nothing reads it.

![before: the per-team "public" column that does nothing](../../design-review-2026-10/public-tournament-site/pub-before-document-public-checkbox.png)

**Options.**

- **A) Remove it**: the model field (migration), the form field and the table column.
  - Effort: S. Nothing is lost, because nothing reads it.
- **B) Publish that team's submitted documents** on a read-only public page with its own URL (not the portal link).
  - Data model: a public document view that never exposes the portal token.
  - Overlap: the federation proposal plans "team artifacts (robot pictures, engineering journals…) on public team pages, verifiably archived", which is the same feature at a larger scope.
  - Effort: M.
- **C) Keep it, but hide it from the UI** until reviewer scoring exists. Effort: S. It keeps a field whose purpose nobody can explain.

**Suggested default:** **A.** An unexplained checkbox that saves "Updated document access" and does nothing misleads hosts. If rescue later wants public documents, design them with the federation team-artifact pages (B), not on this flag. Open question for the rescue people: did the old CMS use this flag (1:25:10, nobody remembered)? If it did, that answer may change the suggestion. _Proposal; for the rescue people._

**Outcome:** _pending_

### D-SETUP-09-1: Is visibility part of setup?

**Context.** (46:02) "'Visibility: private.' I should be able to change that with Edit. 'Is public.' That was not in the setup, was it?" / "No, I don't think so." `TournamentCreateForm` has no `is_public` (`core/forms/tournament.py:38`). Only the update form has it (`:66-92`). The decision is listed in SETUP-09 ([2026-10-14-tournament-setup-league-catalog-design.md](2026-10-14-tournament-setup-league-catalog-design.md) (`docs/spec-setup-catalog`)), and this spec owns it because it decides where the "Go public" step points. The other parts of SETUP-09 (required-field markers, time zone, #228) stay in [2026-10-14-tournament-setup-league-catalog-design.md](2026-10-14-tournament-setup-league-catalog-design.md) (`docs/spec-setup-catalog`).

![before: "Is public" lives only on the Edit form](../../design-review-2026-10/public-tournament-site/setup-before-tournament-edit.png)

**Options.**

- **A) An `is_public` field on the create form.**
  - Effort: S. A host can make an empty tournament public at creation, before the schedule exists or the right sections are chosen.
- **B) A step in the setup wizard** (SETUP-04).
  - Effort: depends on the wizard, which does not exist yet.
- **C) A dashboard checklist item** (SETUP-03), such as "Tournament is private. Make it public when ready", linking to the Public page settings (PUB-11).
  - The setup checklist is a planned building block: a dashboard panel computed by a pure function over the tournament, listing each setup step with ✓ or a count and a link to its page. Its full definition (steps, grouping per league, collapse) is SETUP-03 in [2026-10-14-tournament-setup-league-catalog-design.md](2026-10-14-tournament-setup-league-catalog-design.md) (`docs/spec-setup-catalog`). Nothing like it is on `main` yet.
  - Effort: S once the checklist is merged; "Go public" is one more step in it.
- **D) No change.** It stays on Edit only. Effort: none. The meeting could not find it.

**Suggested default:** **C.** Going public is a "when ready" action, not a creation-time question. The switch moves to the Public page settings screen (PUB-11) with an explanation of what becomes visible. The checklist item points there, and the Edit form shows a link instead of the bare checkbox. If no checklist has merged when PUB-11 ships, a "Make public" link on the host dashboard does the same job. _Proposal; for the maintainers._

**Outcome:** _pending_

## Already decided in the meeting

These are not up for re-discussion in this PR.

- **Maps (including the PDF) and the schedule generator are not public before the runs that use them.** (47:47–47:55) "it shouldn't be in the public-facing interface" / "participants are not able to download tomorrow's map"; (47:58) "pre-mapping is still not allowed".
- **The public does not see the host run list.** (46:54) "Technically, you should also not be able to see these runs."
- **The public should be able to read technical challenge scores, but not write them.** (49:44) "it's good that they cannot write their own scores, but I assume they should be able to read them."
- **Build a new purpose-made public view instead of opening up host pages.** (50:30) "it probably just needs to be a new thing that specifically has a nice layout that makes sense for scores"; (1:27:15) "not going to be the final public-facing interface".
- **Soccer gets the same public view as rescue.** (51:19) "Same for soccer."
- **One public URL for screens and QR codes, with content the host chooses.** (50:33–51:12). How many URLs is D-PUB-05-1.
- **Internal settings are not for the public page.** (46:31) "It probably should not display 'visibility' as a thing… 'Soccer third place enabled' is also arguably not a setting".
- **The team list may stay public.** (50:14) "Teams is not forbidden." Mentor and member names stay hidden (`core/views/team.py:16-21`, #30).
- **The team portal stays a separate area, reached by its own link, which keeps working.** (1:24:25). Public document viewing and the secret submission link are "two different use cases" (1:26:02).

What an anonymous visitor sees today on the pages behind these points (main @ 727d055):

| Run overview: map and score of every run (PUB-02) | Schedule generator, with every map name (PUB-02) |
|---|---|
| ![before: run overview as an anonymous visitor](../../design-review-2026-10/public-tournament-site/pub-before-run-overview.png) | ![before: schedule generator as an anonymous visitor](../../design-review-2026-10/public-tournament-site/pub-before-schedule-generator.png) |
| **Technical challenge scores: a bare 403 (PUB-04)** | **League page: "Progress" leads to an editor-only page (PUB-07)** |
| ![before: technical challenge scores, signed in without a role](../../design-review-2026-10/public-tournament-site/pub-before-technical-challenge-403.png) | ![before: soccer league page as an anonymous visitor](../../design-review-2026-10/public-tournament-site/pub-before-league-detail.png) |

## Proposed design

This section assumes every suggested default above. Where a part depends on a decision, the dependency is marked inline.

### Principles

1. **Two kinds of tournament pages** (if D-PUB-00-1 = C). A *public view* is built for spectators and teams, uses the public layout, and reads data only through one helper that applies the publication rules. A *host page* requires a role. No page is both. Role names and capabilities come from [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`; ACCESS-00/01). Until that spec lands, "requires a role" means today's `EditorRequiredMixin` / `HostRequiredMixin` (`core/mixins.py:122-130`).
2. **Three gates, checked in this order:** `Tournament.is_public` (private means 404 everywhere, unchanged, `core/mixins.py:31-33`), then the section switch (D-PUB-00-2 = B), then, for rescue scores only, the stage's publication setting (D-PUB-03-1 = C, D-PUB-03-2 = B).
3. **No map names or map content on any public page** (D-PUB-01-1 = A).
4. **Phone first.** Most visitors arrive from a QR code. Every public page works at 390 px with no horizontal scroll.

### Public site map

```
/t/<slug>/                         public landing (non-members)                    [shared]  PUB-10
├── schedule/                      matches + runs by day; no maps                  [shared]  PR #217 + PUB-04
├── scores/<abbrev>/               rescue scores per day/round, technical challenge [rescue]  PUB-04
├── rankings/                      soccer standings + rescue rankings              [shared]  PUB-04
│   └── existing soccer:stage_standings keeps its URL                              [soccer]
├── teams/                         public team list (exists)                       [shared]
│   └── teams/<pk>/schedule/       "where do I need to be"                         [shared]  PUB-06 (D-PUB-06-1)
├── interviews/                    interview schedule (once #178 has models)       [shared]  #178
└── display/                       rotating kiosk; replaces next-matches view      [shared]  PUB-05 (D-PUB-05-1)

/t/<slug>/rescue/team/<pk>/<token>/   team portal (link-authenticated)             [auth]    AUTH-10
                                      (moves to /t/<slug>/team/<pk>/<token>/ if D-RDOC-08-1 = B)
Host-only: maps, map editor/PDF/export, schedule generator, run overview, judge screens,
rounds, fields, cabinet, reservations, surveys, document admin/review               [auth]    PUB-01, PUB-02
```

URL names are suggestions. If a URL clashes with a host route, the public view wins, because public URLs are the ones printed on QR codes. Today `/t/<slug>/display/` is `soccer:next_matches` (`soccer/urls.py:106`). Under D-PUB-05-1 = A it becomes the rotating display, and "next matches" becomes one of its panels.

**Members at `/t/<slug>/`.** Hosts and other members still get the host dashboard at `/t/<slug>/`, with a "View public page" link that renders exactly what an anonymous visitor sees. Where the member dashboard and its navigation sit is up to [2026-10-14-navigation-tree-design.md](2026-10-14-navigation-tree-design.md) (`docs/spec-navigation-tree`).

### Pages

**Landing (PUB-10).** It shows the name, dates, region and description, four large buttons (Find my team, Scores, Rankings, Display mode), a "Today" strip with the next matches and runs, and league tiles with soccer and rescue side by side. There is no Properties panel, no "order N" and no host links. Buttons for sections that are switched off are hidden, not disabled.

| Desktop (mockup) | Phone (mockup) |
|---|---|
| ![after: public landing](../../design-review-2026-10/public-tournament-site/pub-after-landing.png) | ![after: public landing on a phone](../../design-review-2026-10/public-tournament-site/pub-after-landing-mobile.png) |

**Schedule.** PR #217's `soccer:schedule` (`/t/<slug>/schedule/`) already lists matches by day with kickoff, teams, venue, referees and score, and has print CSS and filters. The rescue half adds runs with start time, team, round and field; it never shows the map (D-PUB-01-1 = A). The page is shown when the "Schedule" section is on (D-PUB-00-2 = B).

**Scores (rescue, PUB-04).** Day tabs, then one table per round: team, run score, time. Unpublished rounds say "not yet published" instead of disappearing (see the D-PUB-03-2 mockup). Technical challenge scores are shown read-only. They are gated by the technical challenge stage's own publication setting (D-PUB-03-1 = C).

**Rankings.** Soccer standings and rescue rankings on one page, filterable by sport. An unpublished rescue stage shows "Ranking will be published by the organizers". Today it returns a 404. The rescue ranking is computed only from published runs (D-PUB-03-2 = B).

![after: rankings with an unpublished rescue stage (mockup)](../../design-review-2026-10/public-tournament-site/pub-after-rankings.png)

**Team page (PUB-06).** Runs or matches plus interviews in time order, in the tournament's time zone, with "now / next" highlighted and no map names. Reached from "Find my team" (a team picker) or a per-team QR code. The same partial becomes a "Your schedule" card in the team portal (D-PUB-06-1 = C, second step). The interview rows wait for the #178 models.

**Display (PUB-05).** One URL per tournament (D-PUB-05-1 = A) rotating through the host's chosen panels: schedule (next matches and runs), interview schedule, scores of the day, rankings. Large type, a clock, rotation dots, and a QR code in the corner pointing to the landing. `?league=<abbrev>` limits the panels to one league. Only sections that are switched on can be chosen as panels. Interviews appear as interviews, not as fake fields (51:19–51:34), once #178's models exist. Refresh follows `soccer/views/display.py`, which reloads every 30 s today, with the interval per panel taken from the settings.

**Rescue landing for the public (PUB-07).** Only Teams and the per-league Schedule / Scores / Ranking links. No Rounds, Fields, Cabinet, Reservations, Documents or Surveys cards, and no Maps pill.

| Before (anonymous) | After (mockup) |
|---|---|
| ![before: rescue landing, six cards lead to login or Forbidden](../../design-review-2026-10/public-tournament-site/pub-before-rescue-landing.png) | ![after: rescue landing with host cards hidden](../../design-review-2026-10/public-tournament-site/pub-after-rescue-landing.png) |

**Host share panel and settings (PUB-11, PUB-05, #61).** The host dashboard gets a Share panel showing the public URL and the display URL, a QR code for each, Copy / Print / Download PNG, and a "currently public" summary. A "Public page" settings screen holds the `is_public` switch with a plain explanation, the section switches, the display panel picker with seconds per panel, and a read-only list of rescue stage publication states with links to change them (D-PUB-03-1). The QR codes reuse the shared server-side QR renderer, a planned building block (inline SVG, for example with `segno`, pure Python) that the tournament join code's QR uses too. Whichever lands first adds it. Stable printed links come from #61, which should build on the existing superuser-only short-link service (`core/shorturl.py`, `/s/<code>/`).

![after: host share panel with QR codes (mockup)](../../design-review-2026-10/public-tournament-site/pub-after-share-qr.png)

### Data model

This is a sketch for review, not final names.

```python
# core: one row per tournament (if D-PUB-00-2 = B)
class PublicPageConfig(models.Model):
    tournament = models.OneToOneField(Tournament, on_delete=models.CASCADE,
                                      related_name="public_config")
    show_schedule = models.BooleanField(default=False)
    show_scores = models.BooleanField(default=False)      # rescue run + technical challenge scores
    show_rankings = models.BooleanField(default=False)    # soccer standings + rescue rankings
    show_interviews = models.BooleanField(default=False)  # needs #178
    show_team_pages = models.BooleanField(default=False)  # D-PUB-06-1
    display_panels = models.JSONField(default=list)       # [{"panel": "schedule", "seconds": 20}, ...]
                                                          # (if D-PUB-05-1 = C: moves to a DisplayScreen model)

# rescue: replaces RescueRankingConfig.disclose (if D-PUB-03-1 = C and D-PUB-03-2 = B)
class Publish(models.TextChoices):
    NOTHING = "nothing"; ROUNDS = "rounds"; EVERYTHING = "everything"
publish = models.CharField(choices=Publish.choices, default=Publish.NOTHING)
published_rounds = models.ManyToManyField("rescue.RescueRound", blank=True)
```

- **Migration.** `disclose=True` becomes `EVERYTHING` and `False` becomes `NOTHING`. Tournaments with `is_public=True` get `show_schedule` and `show_rankings` on, which keeps today's soccer behaviour. New tournaments default to private with every section off (PUB-11).
- **Technical challenge stages** get a publication row too, using only `publish` (no rounds).
- **One read helper** for public views, for example `public.visible_runs(stage)`, returns runs whose round is published and never selects `map`. Every public view and display panel uses it, so the gate lives in one place and can be tested once.
- `RescueTeamDocument.public` is removed (D-PUB-08-1 = A).

### Tests that come with the design

- Every public view: a private tournament returns 404, and an anonymous visitor sees only published data with no host links.
- No public response contains a map name, map definition or draft map.
- A route-access test that asserts the access class (public view / member / host) of every `/t/<slug>/` route. It turns the PUB-00 inventory into a test, so a new host page cannot be public by accident. The test helper itself is ACCESS-02 in [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`).

## Implementation plan

In order. "Ready now" items wait on no decision.

1. **Ready now, do first: security fix for public map and run access (PUB-01 + PUB-02).** Size S. A separate small PR, independent of this design discussion. It should merge before any tournament is made public in production.
   - Switch these six views from `PublicOrMemberMixin` to `EditorRequiredMixin`, which gives anonymous visitors a login redirect, signed-in non-editors a 403, and private tournaments a 404:
     - `RescueMapListView` (`rescue/views.py:395`)
     - `RescueMapEditorView` (`:458`); its GET has no check today, only the POST at `:485`
     - `RescueMapExportView` (`:545`)
     - `RescueStageMapsPdfView` (`:711`); `:729` selects every map, drafts included
     - `RescueScheduleView` (`:749`)
     - `RescueRunOverviewView` (`:981`)
   - Leave drafts out of the PDF by default. An "include drafts" option for editors is a suggestion, not a requirement.
   - Hide the links to these pages from viewers who cannot open them:
     - `templates/rescue/maps_list.html:36` (Download PDF) and `:54` (Edit)
     - `templates/rescue/map_editor.html:54` (Save map)
     - `templates/rescue/landing.html:61-65` (Maps and Runs pills)
     - `templates/league/detail.html:118-119` ("Open Rescue")
   - **Existing tests assert the leaky behaviour and must be inverted:** `rescue/tests/test_map_editor_polish.py:216` `test_maps_pdf_anonymous_public_tournament_allowed`, and `rescue/tests/test_views.py:1150` `test_public_anonymous_can_view_runs_but_not_delete`. Add tests for anonymous, signed-in non-member, document reviewer and editor on all six routes.
   - Every option of every decision in this spec keeps these pages member-only, so nothing here waits on review. Hosts lose nothing. Referees and reviewers who could read maps before lose that access. Whether any of them should get it back is D-ACCESS-00-3 in [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`).
2. **Ready now: public-page cleanup (PUB-07).** Size S.
   - Show the Visibility, Soccer third place and "order N" rows only to members (`templates/tournament/dashboard.html:49-58`, `:62-68`, `:95`).
   - Hide the rescue landing host cards (`templates/rescue/landing.html:18-47`) and the soccer "Progress" button (`templates/league/detail.html:122`) from viewers who cannot open them.
   - Fix the `is_public` help text (`core/forms/tournament.py:86-91`) so it matches what is public after item 1.
   - It can be folded into item 1 if the reviewer prefers. The general "hide what you cannot open" rule for navigation is ACCESS-04 in [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`).
3. **Ready now: help text for "Disclose publicly" and the dead Ranking card (PUB-03, partial).** Size S.
   - Add help text that describes today's behaviour.
   - Make the Ranking card on `templates/rescue/stage.html:53` say "not yet published" instead of leading to a 404.
   - The meaning and granularity parts wait for item 6.
   - `_can_view_ranking`'s "any membership" rule (`rescue/views.py:1155`) is replaced by a named capability check in [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`) (ACCESS-03, ready now). That fix is a prerequisite for the view-only REFEREE membership, which D-ACCESS-03-1 suggests (A + guard) as the way non-host participants see a private tournament: once such roles exist, any membership check would leak undisclosed rankings to them. Who else may see an undisclosed ranking is D-ACCESS-00-3 in the same spec.
4. **Ready now: review and merge PR #217 under #30** (public soccer schedule and print CSS). Under D-PUB-00-1 = C it stays at its URL and is restyled in item 5.
5. **Public layout and landing (PUB-10).** Size M. Waits on D-PUB-00-1 and D-PUB-00-2. It adds the shared public base template (phone first, no sidebar), the landing page, and the member "View public page" link. Coordinate the member dashboard with [2026-10-14-navigation-tree-design.md](2026-10-14-navigation-tree-design.md) (`docs/spec-navigation-tree`).
6. **Public settings and "Go public" (PUB-11, SETUP-09 visibility part).** Size M. Waits on D-PUB-00-2 and D-SETUP-09-1. Under C, the "Go public" step is added to the setup checklist, which is defined in [2026-10-14-tournament-setup-league-catalog-design.md](2026-10-14-tournament-setup-league-catalog-design.md) (`docs/spec-setup-catalog`) (SETUP-03). The display panel part waits on D-PUB-05-1.
7. **Rescue publication model and public scores and rankings (PUB-03 rest + PUB-04).** Size L; split into 7a, the model, migration, host UI and read helper (M), and 7b, the public schedule half, scores and rankings pages (M). Waits on D-PUB-03-1, D-PUB-03-2 and D-PUB-01-1. Per-round publication touches D-RES-12-2 (round scope, [2026-10-14-rescue-competition-model-design.md](2026-10-14-rescue-competition-model-design.md) (`docs/spec-rescue-competition-model`)), but a many-to-many to `RescueRound` works either way.
8. **Per-team page (PUB-06).** Size M. Waits on D-PUB-06-1. The interview rows wait on the interview models from #173/#174 (not designed in these specs; see [2026-10-14-team-facing-features-design.md](2026-10-14-team-facing-features-design.md) (`docs/spec-team-facing-features`) §4). The portal card waits on D-RDOC-08-1 ([2026-10-14-team-facing-features-design.md](2026-10-14-team-facing-features-design.md) (`docs/spec-team-facing-features`)) for soccer teams.
9. **Rotating display and QR (PUB-05).** Size L. Waits on D-PUB-05-1 and items 6–7. It uses #61 for stable short links and the shared QR renderer, and it takes over `/t/<slug>/display/` (soccer next matches becomes a panel).
10. **Document "public" flag (PUB-08).** Size S. Waits on D-PUB-08-1. Under A it is a removal with a migration.
11. **Route-access test** (PUB-00 acceptance). Size S–M. It can start once item 1 is merged; the shared helper is ACCESS-02 in [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`).

## Out of scope / handled elsewhere

- **Who may see what** (roles, capabilities, what referees, tablets and reviewers see, undisclosed rankings for members): [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`; ACCESS-00 to ACCESS-05; D-ACCESS-00-3 = D-PUB-03-3; D-ACCESS-05-2 = D-PUB-00-2 here).
- **Team portal protection, team and mentor sign-in:** AUTH-10 in [2026-10-14-accounts-cms-integration-design.md](2026-10-14-accounts-cms-integration-design.md) (`docs/spec-accounts-cms`; D-AUTH-10-1 = D-PUB-09-1). Making the portal tournament-wide (soccer teams included): D-RDOC-08-1 in [2026-10-14-team-facing-features-design.md](2026-10-14-team-facing-features-design.md) (`docs/spec-team-facing-features`). #206 (mentor view across teams) is related and linked both ways from PUB-06.
- **Draft maps in the host workflow** (scheduling and judging on a draft): RES-08 in [2026-10-14-rescue-competition-model-design.md](2026-10-14-rescue-competition-model-design.md) (`docs/spec-rescue-competition-model`). Round and field scope: D-RES-12-2, same spec.
- **Reservations, the cabinet and the team portal:** [2026-10-14-team-facing-features-design.md](2026-10-14-team-facing-features-design.md) (`docs/spec-team-facing-features`). Interview models: #173/#174; #178 for the public interview schedule and room display.
- **Required-field markers and time zone on the create form:** SETUP-09 and #228 in [2026-10-14-tournament-setup-league-catalog-design.md](2026-10-14-tournament-setup-league-catalog-design.md) (`docs/spec-setup-catalog`). The setup checklist is SETUP-03, same spec.
- **Navigation for members and dead ends in host flows:** [2026-10-14-navigation-tree-design.md](2026-10-14-navigation-tree-design.md) (`docs/spec-navigation-tree`), #77 / PR #215.
- **Existing work this spec builds on:**
  - #30 (public views; its privacy rules still apply: no mentor or member fields, referee names only, print CSS)
  - PR #217 (public soccer schedule)
  - #61 (short links and QR)
  - #178 (interviews)
  - #206 (mentor view)
  - the soccer `/display/` pages (`soccer/views/display.py`)
- **Public team profiles across tournaments and archived team artifacts:** the federation proposal (`docs/federation-proposal`). D-PUB-08-1 = B would belong there.
- **Undiscussed:** public venue availability windows (`core/views/venue.py:43-50`) and the unguessable document answer image URLs (`rescue/documents.py:1042`). Both were listed in the PUB-00 inventory as "not discussed", and this spec does not change them.
