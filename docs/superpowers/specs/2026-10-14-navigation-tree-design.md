# Navigation tree and information architecture

**Status:** proposed: open decisions (draft PR)
**Date:** 2026-10-14
**Source:** 2026-10-13 soccer + rescue walkthrough (decisions D-NAV-01-1, D-NAV-02-1, D-NAV-02-2, D-NAV-03-1, D-NAV-10-1, D-NAV-12-1, D-SETUP-03-2); issue drafts NAV-00, NAV-01, NAV-02, NAV-03, NAV-04, NAV-05, NAV-06, NAV-07, NAV-08, NAV-09, NAV-10, NAV-11, NAV-12, NAV-13, NAV-14, and the filter part of SETUP-03
**Related specs:** [`2026-04-23-sidebar-ia-phase1-wiring-design.md`](2026-04-23-sidebar-ia-phase1-wiring-design.md) and [`../plans/2026-04-23-sidebar-alignment.md`](../plans/2026-04-23-sidebar-alignment.md) (the current sidebar, #50); [`2026-09-30-league-scoped-access-navigation-design.md`](2026-09-30-league-scoped-access-navigation-design.md) (nav filtering by discipline and league grants); [`2026-04-17-scopes-permissions-design.md`](2026-04-17-scopes-permissions-design.md) (`core/scopes.py` as the single source of truth)
**Depends on / blocks:** depends on [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`; who may open what), [2026-10-14-rescue-competition-model-design.md](2026-10-14-rescue-competition-model-design.md) (`docs/spec-rescue-competition-model`; D-RES-12-2 rounds and fields scope), [2026-10-14-team-facing-features-design.md](2026-10-14-team-facing-features-design.md) (`docs/spec-team-facing-features`; D-RDOC-08-1 surveys/cabinet, D-RDOC-09-1 reservations, "My reviews"). Blocks the dashboard checklist filter in [2026-10-14-tournament-setup-league-catalog-design.md](2026-10-14-tournament-setup-league-catalog-design.md) (`docs/spec-setup-catalog`; SETUP-03) and the placement of every new menu item in the other specs.

## Summary

The sidebar grew in two halves: the core/soccer list and the rescue CMS "Rescue" hub that PR #219 ported in. A rescue league now has three different "home" pages, none of them complete. The "▸" in front of each league is plain text. Breadcrumbs change shape per app, and setup items sit between day-of items. In the meeting (1:34–1:43) both sports agreed to fix navigation first, so that soccer and rescue build on one structure: a collapsible Sport → league → stage tree, setup kept apart from gameplay, quick access at the top, personal pins, and a way to say "I'm doing rescue now".

This spec settles where every current menu item goes (the 40-row mapping below), which page is a league's home, how the sport focus and pins are stored, and in what order to build it. Who may *open* each item is not decided here: that is [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`) and the 2026-09-30 spec. This spec only says the tree renders what those rules allow.

## Decisions

| ID | Question | Options | Meeting leaning | Suggested default | Decided by | Unblocks |
|---|---|---|---|---|---|---|
| D-NAV-01-1 | Where do the Soccer/Rescue roots live in the sidebar? | A) tree nodes below quick access, both sports visible · B) top-level entries; clicking one shows only that sport's leagues | none: A at (04:46, 1:35:32), B at (1:35:53, 1:39:31) | **A**, with B's "only this sport" delivered by the sport focus (D-NAV-10-1) | all (soccer + rescue + maintainers) | NAV-01, NAV-02, NAV-04, NAV-10, NAV-14 |
| D-NAV-02-1 | Where does Mail go? | A) quick access at the top · B) under "Tournament setup" | none: A at (1:36:51), B at (1:38:08) | **B**; anyone who mails a lot pins it (NAV-12) | all | NAV-02 |
| D-NAV-02-2 | Fixed default sections first, or pinning instead? | A) default sections now, pins later · B) pins first, minimal default | mixed (1:37:34 vs 1:38:08–1:39:05) | **A** | maintainers | NAV-02, NAV-12 |
| D-NAV-03-1 | Which page is a league's one home page? | A) core `league_detail` with rescue panels · B) sport-specific page per sport · C) new shared page | none; "everything… from the league page" (33:57) | **A** | maintainers + rescue | NAV-03, NAV-04, NAV-07, NAV-14 |
| D-NAV-10-1 | How is a user's sport focus set? | A) user picks · B) derived from role · C) role sets the default, user can change | mixed (1:40:38 vs 1:41:42) | **C**, as a view preference only, never a permission | all, with [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`) | NAV-10, SETUP-03 filter |
| D-NAV-12-1 | What scope do pins have? | A) per user per tournament · B) per user across tournaments · C) both | none | **A**, stored so C can be added later | maintainers | NAV-12 |
| D-SETUP-03-2 | Is the checklist's "filter by league" its own control or the sport focus? | A) checklist-local filter · B) reuse the sport focus | none on the mechanism (17:41, 1:40:48) | **B** | maintainers, with the navigation topic | SETUP-03 (filter part) |

Two navigation decisions are owned by other specs and only consumed here: **D-NAV-03-2 = D-RES-12-2** (rescue rounds and fields tournament-wide or per league; [2026-10-14-rescue-competition-model-design.md](2026-10-14-rescue-competition-model-design.md) (`docs/spec-rescue-competition-model`)) and **D-NAV-14-1 / D-NAV-14-2 = D-RDOC-09-1 / D-RDOC-08-1** (Reservations; Surveys and Cabinet; [2026-10-14-team-facing-features-design.md](2026-10-14-team-facing-features-design.md) (`docs/spec-team-facing-features`)).

All "suggested defaults" below are the spec author's proposals for the PR discussion. None of them was decided in the meeting.

### D-NAV-01-1: Where do the Soccer/Rescue roots live in the sidebar?

**Context.** Both sides want the same tree shape (decided, see below). They disagreed on where its two roots sit. Option A came first: "we could probably introduce a soccer main section and a rescue main section in the leagues tab on the left, and then underneath that you have the different sub-leagues" (04:46), then "Like a tree structure, right? Where you can basically fold rescue and soccer open and closed as you need it." (1:35:32). Option B was asked for right after: "Why do we put the root of the tree, soccer and rescue, down in the leagues and not up there where Rescue already is?" (1:35:53), and "instead of seeing Leagues all the time, you would have to click on Rescue, and then this league section basically pops up" (1:39:31). The reply for A was that roots at the top "would shift down the mail and other options… at the top there should only be tournament-related stuff". It wasn't settled.

Today (`main` 727d055):
- `templates/_sidebar.html:25-27`: a global "Rescue" item (→ `rescue:landing`), shown even when the tournament has no rescue league. Soccer has no equivalent.
- `templates/_sidebar.html:49-74`: one "Leagues" section listing every league, soccer and rescue mixed. Line 53 renders `▸ {{ league.abbrev }}` as text inside the link: there's no toggle.
- `core/context_processors.py:63-72`: `nav_tournament_leagues` is ordered by `order, name`, not grouped by `league_type`.
- `static/js/nav.js`: only the mobile drawer. There's no collapse logic.

![before: sidebar and top bar, host](../../design-review-2026-10/navigation-tree/nav-before-sidebar-host.png)
*Today, as a host: flat tournament items, a "Rescue" item, and one mixed Leagues list with a dead "▸".*

<table>
<tr><th>Option A: roots as tree nodes below quick access</th><th>Option B: roots as top-level focus entries (Rescue focused)</th></tr>
<tr>
<td><img src="../../design-review-2026-10/navigation-tree/nav-after-roots-a.png" alt="Roots Option A mockup" width="420"></td>
<td><img src="../../design-review-2026-10/navigation-tree/nav-after-roots-b.png" alt="Roots Option B mockup" width="420"></td>
</tr>
</table>

*Mockups (PROPOSAL badge). Dashed boxes mark slots that depend on other decisions: Mail (D-NAV-02-1), rescue-wide items (D-RDOC-08-1 / D-RDOC-09-1), Rounds & fields (D-RES-12-2).*

**Option A: roots inside the tree, both sports visible.**
- Data model: none. Group `nav_tournament_leagues` by `League.league_type` in the context processor.
- UI: quick access (Dashboard, Enter results, My matches) on top, then "▾ Soccer" and "▾ Rescue" nodes with Teams, Referees and the leagues below each, then "Tournament setup". A root renders only if the tournament has a league of that type (and the viewer may see it; see "Who sees what" below).
- Migration: none. Collapse state is new client state.
- Effort: L (NAV-01). Works without the sport focus (NAV-10), so it can ship first.
- Consequence: a host who runs both sports sees both trees at once; the list gets long for big events (the mockup tournament has 7 leagues). Folding a root (decided) and the focus (NAV-10) handle that.

**Option B: roots as top-level entries; clicking one opens that sport.**
- Data model: needs somewhere to remember which sport is open: the sport focus from NAV-10, or at least per-session state.
- UI: "Soccer" and "Rescue" sit in the upper block where "Rescue" is today. The "Leagues" section shows only the selected sport.
- Migration: none beyond the focus storage.
- Effort: L, and it can't ship before NAV-10's storage, because the tree is empty until a sport is picked (or it needs an "all" state, which is Option A).
- Consequence: one click more for anyone who works in both sports; less scrolling for anyone who doesn't.

**Note (code, not discussed):** `League.Type` has a third value, `ONSTAGE` (`core/models.py:249-252`). Grouping by `league_type` gives an OnStage root if such leagues exist. Nobody at the meeting mentioned OnStage. This spec assumes "one root per league type present" in both options.

**Suggested default:** **A**, with B's "show only rescue" behaviour provided by the sport focus (D-NAV-10-1) instead of by where the root sits. Reason: A works for both single-sport and mixed users with no hidden state, ships without NAV-10, and with the focus set to Rescue it renders like B's screenshot. This is a proposal to accept or reject.

**Outcome:** _pending_

### D-NAV-02-1: Where does Mail go?

**Context.** "Mail and Enter Results should probably be at the top as well, because those are quick-access things." (1:36:51) versus "maybe move mailing completely down, to have the tournament-related stuff together." (1:38:08). Today Mail is a host-only flat item (`templates/_sidebar.html:31-37`, gated on `nav_can_edit_tournament`) between Referees and Enter results.

This choice doesn't depend on D-NAV-01-1; both root mockups above show both Mail slots.

<table>
<tr><th>Option A: Mail in quick access</th><th>Option B: Mail under "Tournament setup"</th></tr>
<tr>
<td><img src="../../design-review-2026-10/navigation-tree/nav-after-mail-a.png" alt="Mail Option A mockup" width="420"></td>
<td><img src="../../design-review-2026-10/navigation-tree/nav-after-mail-b.png" alt="Mail Option B mockup" width="420"></td>
</tr>
</table>

*The Soccer/Rescue tree is a neutral placeholder in both (roots undecided).*

**Option A: quick access at the top.**
- UI: `Dashboard · Enter results · My matches · Mail`. Mail stays visible on event day, when "Tournament setup" is folded away.
- Data model, migration: none. Effort: XS (part of NAV-02).
- Consequence: the quick-access block mixes a host-only communication tool with gameplay items that editors and referees use.

**Option B: under "Tournament setup".**
- UI: `Tournament setup › Tournament settings · Schedule · All teams · All referees · Mail`.
- Data model, migration: none. Effort: XS.
- Consequence: on event day (setup folded) Mail is two clicks away, unless pinned.

**Suggested default:** **B**. Mail is host-only and tournament-wide, which is what "Tournament setup" groups. With pinning (NAV-12), a host who mails during the event pins it to the top. Proposal; the meeting had no leaning.

**Outcome:** _pending_

### D-NAV-02-2: Fixed default sections first, or pinning instead?

**Context.** "This whole discussion comes down to one point: all of those should be elements somewhere, and like in Outlook or whatever, you could bookmark them, pin them at the top of the list, and make it personal." / "Exactly, exactly." (1:37:34–1:37:43). The same speaker went on: "in the standard configuration you should differentiate between tournament setup… and then the league-related stuff" (1:38:08), and the group then agreed on collapsible setup and gameplay sections (1:38:43–1:39:05). So both were asked for. The question is the build order.

![event-day view: setup collapsed](../../design-review-2026-10/navigation-tree/nav-after-setup-collapsed.png)
*Default sections, event-day view: Tournament setup folded, gameplay on top.*

**Option A: ship the default sections now, pins later.**
- Data model: none for the sections (collapse state can start client-side, as NAV-01 suggests).
- UI: quick access → sport tree → Tournament setup (folded) → Account. Pins arrive later as a "Pinned" block on top.
- Effort: M for NAV-02, then M for NAV-12.
- Consequence: everyone, including a first-time user with no pins, gets a sensible order. The default order must be written down (`docs/DESIGN.md`, per NAV-02).

**Option B: build pinning first, keep a minimal default.**
- Data model: needs the per-user store first (there is none: `User` at `core/models.py:80-99` has only `external_ref`; no preference model exists).
- UI: a short fixed list plus "Pinned".
- Effort: M for the store and pins before any reordering ships.
- Consequence: new users still see today's mixed list until they pin things; the default-order discussion comes back anyway.

**Suggested default:** **A**. A default order is needed regardless, it carries the parts the meeting did agree on (setup apart, collapsible), and it doesn't wait for the preference store. Pins follow as a separate PR. Proposal.

**Outcome:** _pending_

### D-NAV-03-1: Which page is a league's one home page?

**Context.** A rescue league has three entry pages and none has everything (NAV-03):
1. Core league page, `tournament:league_detail` at `/t/<slug>/leagues/<abbrev>/` (`core/tournament_urls.py:93,149`): Teams, Venues, stages with "Open Rescue" (`templates/league/detail.html:30-31,117-119`). No link to the rescue league page.
2. Rescue league page, `rescue:league` at `/t/<slug>/leagues/<abbrev>/rescue/` (`rescue/urls.py:49-53`, `RescueLeagueLandingView` at `rescue/views.py:227`): Document submission, Surveys, New Rescue stage (`templates/rescue/league.html:15-21`). No link back, no teams, rounds or fields.
3. Rescue stage hub, `rescue:stage` ("Open Rescue"): Maps, Schedule, Runs, Ranking; no rounds or fields.

"When I click this heading, I don't get to the same place I get to when I go to this Rescue Line menu and click Open Rescue… So this is also incomplete, which is worse than duplicate." (27:26–28:11). "I should be able to get to everything I need for the league from the league page there." (33:57).

<table>
<tr><th>Before: core league page (RL)</th><th>Before: rescue league page (RL)</th><th>Before: stage hub</th></tr>
<tr>
<td><img src="../../design-review-2026-10/navigation-tree/nav-before-league-rescue.png" alt="core league page for RL with More open" width="280"></td>
<td><img src="../../design-review-2026-10/navigation-tree/nav-before-rescue-league.png" alt="rescue:league page for RL" width="280"></td>
<td><img src="../../design-review-2026-10/navigation-tree/nav-before-rescue-stage.png" alt="rescue stage hub" width="280"></td>
</tr>
</table>

![after: one league page for RL](../../design-review-2026-10/navigation-tree/nav-after-league-rescue.png)
*Mockup: one RL page with stages (Maps / Schedule / Runs / Ranking, Scores), teams, documents & reviews, rounds & fields, surveys; no Venues or "Teams & fixtures". The content is the same whichever URL wins.*

**Option A: the core page, with rescue panels embedded.**
- Data model: none.
- URLs: `/t/<slug>/leagues/<abbrev>/` is the home for every sport. `rescue:league` redirects there. The hub heading (`templates/rescue/landing.html:55`) and the rescue "RL" crumb point there.
- UI: `league/detail.html` keeps the shared parts (header, Edit/Delete, teams) and includes a per-sport panel partial. The rescue partial takes over `RescueLeagueLandingView`'s context (stage type labels) and adds Documents & reviews, Rounds & fields, Surveys.
- Effort: M. The sidebar (`templates/_sidebar.html:52-53`) and the dashboard (`templates/tournament/dashboard.html:91-92`) already link here, so no link changes outside rescue.

**Option B: a sport-specific page per sport.**
- URLs: `rescue:league` is the rescue home; `league_detail` redirects to it for rescue leagues.
- UI: the rescue page must gain Teams, Import CSV, New team, Edit/Delete league and stage rows, which exist today only on the core page. Two league pages keep evolving separately.
- Effort: M–L. Every generic "league" link costs a redirect hop for rescue leagues.

**Option C: a new shared page with sport-specific panels.**
- URLs: a new route; both old pages redirect.
- Effort: L. In practice it's Option A at a new address, with more redirects and test churn.

**Suggested default:** **A** (also the issue draft's suggestion). The URL is already sport-neutral and already the target of the sidebar, dashboard and breadcrumbs, so it moves the least. Proposal; needs the rescue people's agreement.

**Outcome:** _pending_

### D-NAV-10-1: How is a user's sport focus set?

**Context.** Two statements a minute apart: "you should also be able to put yourself into the role of 'I'm doing rescue now', and then only see all the rescue-related stuff, without getting distracted by additional data from the soccer world." (1:40:38) and "I think we should hardcode the roles, in the sense that when you assign someone a role, that someone then only sees specific stuff." (1:41:42). The first is a choice the user makes, the second follows from the role.

How this relates to existing specs:
- The 2026-09-30 spec already hides what a user *can't operate*: "Rescue appears only when the caller can read an applicable Rescue surface or has an operational grant", "Empty discipline workspaces are not rendered", and "Navigation predicates and view predicates must derive from the same scope helpers". It also says: "No single 'primary discipline' field is introduced" for permissions.
- The role model itself (sport-scoped committee roles, AUTH-02, D-ACCESS-00-2) is [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`).

So the focus is a second, separate layer: among the sports a user may see, which ones does the sidebar show right now. It hides; it never grants, and hidden is not forbidden ("Treating hidden navigation as an authorization control" is a non-goal of the 2026-09-30 spec).

**Option A: the user picks.**
- Data model: a per-user, per-tournament preference (`all` | `soccer` | `rescue` | …).
- UI: a small focus switch in the tournament block (in Option B of D-NAV-01-1, clicking the root is the switch).
- Consequence: a rescue committee member who may also *read* soccer pages sees soccer until they switch.

**Option B: derived from the role.**
- Data model: none of its own; computed from the user's grants ([2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`)).
- UI: no switch. A host who works only on rescue can't narrow the view.
- Consequence: overlaps with the permission filtering above; if implemented as a stored field on the membership it becomes the "primary discipline" the 2026-09-30 spec rules out.

**Option C: the role sets the default, the user can change it.**
- Data model: the preference from A. When there's no stored value, the default is computed: if every operational grant the user holds is in one sport, focus on that sport; otherwise `all`.
- UI: the switch from A, pre-set.
- Effort: M (NAV-10), +S for the default rule once the grant helpers of [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`) exist.

**Suggested default:** **C**, as a view preference stored per user and tournament, never on a membership and never consulted by a permission check. Until sport-scoped grants exist ([2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`)), C behaves exactly like A. Proposal; decided together with the access spec.

**Outcome:** _pending_

### D-NAV-12-1: What scope do pins have?

**Context.** Pins were agreed (1:37:34–1:37:43); their scope wasn't discussed. Today every sidebar item is hard-coded in `templates/_sidebar.html` with no per-user layer, and `core.context_processors.nav` (`core/context_processors.py:103-114`) is where pins would be loaded.

![after: pinned section](../../design-review-2026-10/navigation-tree/nav-after-pinned.png)
*Mockup: a personal "Pinned" block with Enter results and RL › Runs, on the RL runs page.*

**Option A: per user per tournament.**
- Data model: preference rows keyed by (user, tournament).
- Consequence: league and stage pins ("RL › Runs") only exist inside one tournament anyway, so they fit. A user pins "Enter results" again in next year's tournament.

**Option B: per user across tournaments.**
- Data model: keyed by user only.
- Consequence: works for generic items (Enter results, Mail), but a pin to "RL › Main competition › Runs" has to be re-resolved by league abbreviation and stage name in every tournament, and silently disappears when they differ.

**Option C: both.**
- Data model: same rows with a nullable tournament; global pins hold only generic items.
- UI: one Pinned block merging both, with a way to say "pin everywhere".
- Effort: M+S on top of A.

**Suggested default:** **A**, with the tournament column nullable so C can be added later without a migration of existing rows. Proposal.

**Outcome:** _pending_

### D-SETUP-03-2: Is the checklist's "filter by league" its own control or the sport focus?

**Context.** SETUP-03 (owned by [2026-10-14-tournament-setup-league-catalog-design.md](2026-10-14-tournament-setup-league-catalog-design.md) (`docs/spec-setup-catalog`)) puts a "still to configure" list on the dashboard: "And that should probably filter by league, so the soccer people can do soccer things and the rescue people can do rescue things." (17:41). Later the meeting asked to keep the sport scope apart from ordinary list filters: "I think we shouldn't mix the general filter for the overall sections with the league sections. Keep them apart." (1:41:29). The setup checklist is planned as a dashboard panel computed by a pure function over the whole tournament, so it needs a scope rule to show only some leagues.

**Option A: a checklist-local filter.**
- Data model: none, or one more NAV-11 list-filter key.
- UI: a Soccer / Rescue / All control on the checklist panel.
- Consequence: a third mechanism next to the sport focus and list filters. A rescue person who focused the sidebar on rescue still sees soccer items on the dashboard until they filter again.

**Option B: reuse the sport focus.**
- Data model: none; reads the NAV-10 preference.
- UI: no control on the checklist. Items are always grouped per league; with focus `rescue` only rescue leagues' groups render. A host on `all` sees everything.
- Consequence: SETUP-03 can ship before NAV-10, grouped per league with no filter, and picks up the focus when it lands.

**Suggested default:** **B**. The purpose quoted at 17:41 (soccer people see soccer things) is the sport scope, not a per-list filter, so 1:41:29 argues for reusing the scope rather than adding a list filter. Proposal; maintainers decide with [2026-10-14-tournament-setup-league-catalog-design.md](2026-10-14-tournament-setup-league-catalog-design.md) (`docs/spec-setup-catalog`).

**Outcome:** _pending_

## Already decided in the meeting

Not up for re-discussion in this PR:

- **Tree shape** (1:35:32–1:35:53): Sport → sub-league → stage, collapsible, and "the arrow that currently has no functionality at all will be part of the tree".
- **Setup apart from gameplay, collapsible sections** (1:38:43–1:39:05): "if you're in the middle of the tournament, you don't need all the tournament stuff."
- **Personal pinning exists** (1:37:34–1:37:43). Only its scope (D-NAV-12-1) and order of delivery (D-NAV-02-2) are open.
- **List filters are personal and persistent** (1:40:25): "filters are personal and are not thrown away on reload or re-login." (NAV-11)
- **Sport scope kept apart from list filters** (1:41:29).
- **Remove the Leagues page and fold it into the dashboard** (09:03–09:25): "This is strictly doubling up." (NAV-09)
- **Save/Cancel return to where you came from; after adding a league, go back to "create more"** (06:20–08:30). (NAV-06, absorbs SETUP-07)
- **Every number is unique within a tournament**, so the jump box can resolve rescue runs later (1:13:14–1:13:17). The numbering itself is [2026-10-14-rescue-competition-model-design.md](2026-10-14-rescue-competition-model-design.md) (`docs/spec-rescue-competition-model`; RES-09, D-RES-09-1).
- **A dashboard "not yet configured" list, filterable so each sport sees its own items** (17:41). Only the filter mechanism (D-SETUP-03-2) is open here.
- **Roles are hard-coded and decide what a holder sees** (1:41:42). Owned by [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`).

## Proposed design

Assumes the suggested defaults. Dependencies are marked inline.

### 1. The tree

```text
TOP BAR
  rcj / scoreboard · <generated breadcrumb trail> · Enter results · Jump to… (Ctrl/⌘-K) · avatar · Log out

SIDEBAR
Workspace
  Home
  Short links                     superuser, outside a tournament (unchanged)
<Tournament>
  ★ Pinned                        personal, only if the user pinned something (NAV-12)
  Dashboard                       + leagues panel with reorder/edit/delete (NAV-09)
  Enter results                   (rescue equivalent: docs/spec-rescue-competition-model)
  My matches                      + "My reviews" (docs/spec-team-facing-features)
  [Mail here if D-NAV-02-1 = A]
  Focus: All · Soccer · Rescue    only if the user can see more than one sport (NAV-10)
▾ Soccer                          one root per league_type present and visible (NAV-01)
    Teams (soccer)                team overview filtered to soccer (NAV-08, NAV-10)
    Referees (soccer)             filtered by league eligibility (NAV-10)
  ▾ SIR · Soccer Infrared         → the one league page (NAV-03)
      Inspection
    ▸ Round 1                     → Progress (editor+) / Standings (others), as today
▾ Rescue
    Teams (rescue)                (+ team access, NAV-14)
    Referees (rescue)
    [Cabinet / Surveys / Reservations: placement per D-RDOC-08-1, D-RDOC-09-1]
  ▾ RL · Rescue Line              → the one league page (NAV-03)
      Documents & reviews
      Rounds & fields             per league, or a link to the shared lists (D-RES-12-2)
    ▾ Main competition            → rescue:stage
        Maps · Schedule · Runs · Ranking
    ▸ Technical Challenge
        Scores
▸ Tournament setup                folded by default during the event (NAV-02)
    Tournament settings · Schedule
    All teams · All referees
    Mail                          (if D-NAV-02-1 = B)
Account
  <name> · <role> · Sign out
```

If D-NAV-01-1 = B, the roots move up into the tournament block as focus entries and the "Focus" line disappears (the roots are the switch).

**Rules.**
- A node renders only if the viewer can open its target, using the same check as the view. The checks come from `core/scopes.py` today and from the capability registry once [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`) lands (ACCESS-04, which absorbed the former NAV-15). This spec adds no permission logic and no new template-level role checks; the 2026-09-30 spec's context keys (`nav_judgeable_rescue_leagues`, `nav_show_rescue`, …) are the intended inputs.
- Hidden is never forbidden: views keep enforcing access on direct URLs.
- The current page's branch opens automatically. Expand controls are real `<button>`s with `aria-expanded`; clicking a league or stage name still navigates (NAV-01).
- Collapse state starts per browser (client storage) and can move to the server-side store later (suggestion, not discussed).
- Query cost stays bounded and independent of the number of leagues, as the 2026-09-30 spec requires: one leagues + stages query as today (`core/context_processors.py:63-72`), plus one preference query for focus and pins.

**One tree, three consumers (suggestion).** Build the tree once per request as a list of nodes, each with a stable id (for example `league:RL`, `stage:12:runs`), a label, a URL and children, already filtered by permission and focus. The sidebar renders it; the breadcrumb (NAV-04) is the path from the root to the current node; pins (NAV-12) store node ids and render only ids that are present in the filtered tree, so "a pin the user can no longer access isn't shown" needs no extra check.

### 2. Mapping of every current item

From the NAV-00 inventory (verified against `templates/_sidebar.html`, `templates/base.html`, page templates and `*/urls.py` at 727d055).

| Current location | Proposed location | Issue |
|---|---|---|
| Sidebar › Workspace › Home | unchanged | — |
| Sidebar › Workspace › Short links (superuser) | unchanged | — |
| Sidebar › Dashboard | Quick access › Dashboard; also takes over the Leagues list (reorder, edit, delete) | NAV-02, NAV-09 |
| Dashboard › Edit / Schedule / Delete / Refresh CatiGoal | stay on the Dashboard, also linked from Tournament setup › Tournament settings | NAV-02 |
| Sidebar › Leagues (`league_list`) | removed; redirects to the Dashboard leagues panel | NAV-09 |
| Sidebar › Teams (`team_list_all`) | Tournament setup › All teams, plus Teams under each sport root, filtered | NAV-08, NAV-10 |
| Sidebar › Rescue (`rescue:landing`) | the Rescue root; the hub page is retired | NAV-01, NAV-14 |
| Sidebar › Referees | Tournament setup › All referees, plus Referees under each sport root (by eligibility) | NAV-10 |
| Sidebar › Mail | Tournament setup (A: quick access) | NAV-02, D-NAV-02-1 |
| Sidebar › Enter results | Quick access | NAV-02 |
| Sidebar › My matches | Quick access | NAV-02 |
| Sidebar › Leagues › "▸ SIR" (plain-text ▸) | Soccer › SIR, with a real expand button | NAV-01 |
| Sidebar › Leagues › SIR › Inspection | Soccer › SIR › Inspection | NAV-01 |
| Sidebar › Leagues › SIR › Round 1 | Soccer › SIR › Round 1 | NAV-01 |
| Sidebar › Leagues › "▸ RL" (`league_detail`) | Rescue › RL → the one league page | NAV-01, NAV-03 |
| Sidebar › Leagues › RL › Main competition / Technical Challenge | Rescue › RL › stage node, with Maps/Schedule/Runs/Ranking or Scores as children | NAV-01, NAV-03 |
| Sidebar › Account row | unchanged | — |
| Top bar › Breadcrumbs | one generated trail on every page | NAV-04 |
| Top bar › Enter results | unchanged (rescue equivalent handed off) | NAV-02 |
| Top bar › Jump to… ⌘K | working jump box (PR #212) plus Ctrl/⌘-K | NAV-13 |
| Top bar › Avatar / Log out | unchanged | — |
| League page › Standings, Inspection, stage Progress/Standings/Advance | unchanged | — |
| League page › Teams / Import CSV / + New team | unchanged; also on the Teams overview for every league | NAV-08 |
| League page › Venues (rescue league) | replaced with a link to the fields rescue runs use | NAV-07, NAV-03 |
| League page › Edit / Delete league | unchanged; Save/Cancel return to where you came from | NAV-06 |
| League page › stage › Open Rescue | stays; leads to the stage node, which is also in the tree | NAV-03 |
| League page › More › Teams & fixtures (soccer stage) | unchanged | — |
| League page › More › Teams & fixtures (rescue stage) | removed | NAV-07 |
| Rescue hub › Common › Teams | Rescue › Teams (filtered) | NAV-08, NAV-14 |
| Rescue hub › Common › Rounds / Fields | Rescue › RL › Rounds & fields, or rescue-wide (D-RES-12-2); linked from the stage Schedule page | NAV-03, NAV-14 |
| Rescue hub › Common › Documents (hub) | Rescue › RL › Documents & reviews; Team access under Rescue › Teams | NAV-14 |
| Rescue hub › Common › Surveys / Cabinet | rescue-wide or tournament-wide (D-RDOC-08-1) | NAV-14 |
| Rescue hub › Common › Reservations | removed or tournament-wide (D-RDOC-09-1) | NAV-14 |
| Rescue hub › Leagues › "RL" heading (`rescue:league`) | merged into the one league page | NAV-03 |
| Rescue hub › Maps / Runs pills, Technical Challenge pill | children of the stage node | NAV-03 |
| `rescue:league` › Document submission / Surveys / + New Rescue stage / Open | the one league page | NAV-03, NAV-14 |
| `rescue:stage` › Maps / Schedule / Runs / Ranking / Scores | unchanged, as children of the stage node; Schedule gains Rounds/Fields links | NAV-03 |
| Hub cards and links the user can't open (403) | hidden, or shown with a one-line reason | ACCESS-04 ([2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`)) |
| (no menu) review queue for non-host reviewers | "My reviews" next to My matches | RDOC-06 ([2026-10-14-team-facing-features-design.md](2026-10-14-team-facing-features-design.md) (`docs/spec-team-facing-features`)) |
| (no menu) `soccer:next_matches` display | not discussed | [2026-10-14-public-tournament-site-design.md](2026-10-14-public-tournament-site-design.md) (`docs/spec-public-site`) |

<table>
<tr><th>Before: Rescue hub ("Common" cards, Maps/Runs pills)</th><th>Before: Leagues page duplicating the dashboard</th></tr>
<tr>
<td><img src="../../design-review-2026-10/navigation-tree/nav-before-rescue-hub.png" alt="Rescue hub" width="420"></td>
<td><img src="../../design-review-2026-10/navigation-tree/nav-before-leagues-page.png" alt="Leagues page" width="420"></td>
</tr>
</table>

### 3. League home page (if D-NAV-03-1 = A)

- `/t/<slug>/leagues/<abbrev>/` (`LeagueDetailView`, `core/views/league.py:175`) is the one home page. It renders shared parts plus a per-sport partial chosen by `league.league_type`.
- `rescue:league` (`/leagues/<abbrev>/rescue/`) redirects to it. The rescue breadcrumbs that point at `rescue:league` today (`templates/rescue/stage.html:3-9` and the other stage pages) point at the home page.
- Rescue partial: stages with Maps / Schedule / Runs / Ranking or Scores and an "Open stage" link; Teams (Import CSV, New team, portal links); Documents & reviews (config, reviewers, review config, assignments, status, queue); Rounds & fields; Surveys (placement per D-RDOC-08-1).
- Rounds & fields: if D-RES-12-2 = A (tournament-wide, today: `rescue/models.py:120-163`, `rescue/urls.py:27,33`), the panel lists the shared rounds and fields and links to their lists with `?next=` back here; if per league, it manages the league's own.
- The rescue Schedule page (`templates/rescue/schedule.html:28-33,68-73`) links to round and field management when names are missing, with a `?next=` round trip (`core/nav.py` helpers). RES-11 asks for the same link; whichever PR lands first does it once.
- Rescue leagues no longer show "Venues" (`templates/league/detail.html:31`) or "More → Teams & fixtures" (`:137-141`) (NAV-07).

### 4. Breadcrumbs (NAV-04)

![before: venue list crumb](../../design-review-2026-10/navigation-tree/nav-before-crumbs-venues.png)
*Before: the venue list trail stops at "Home / Test Tournament".*

![before: rescue runs crumb](../../design-review-2026-10/navigation-tree/nav-before-crumbs-rescue-runs.png)
*Before: rescue pages say "Rescue / RL / Main competition / Runs", where "RL" is a different page from the core "RL".*

![after: generated trail](../../design-review-2026-10/navigation-tree/nav-after-crumbs.png)
*Mockup: Tournament / Rescue / RL / Main competition / Runs, generated from the tree.*

- One shape: `Tournament / [Sport] / League / Stage / Page`, generated from the tree path instead of the hand-written `topbar_crumbs_extra` blocks (`templates/tournament/_base_tournament.html:7-12`).
- The Sport level is shown in both D-NAV-01-1 options. It is plain text (suggestion): the Rescue hub page retires, so there's no sport page to link to.
- Pages missing levels today get them: `venue/list.html`, `venue/detail.html`, `team/list.html`, `league/list.html`, `referee/list.html`, `referee/detail.html`, `crud/form.html`, `stage/form.html`.
- The in-page Bootstrap breadcrumb on forms (`templates/crud/_breadcrumbs.html`, `core/crud.py:26`) is replaced by the top-bar trail.

### 5. Sport focus (NAV-10, if D-NAV-10-1 = C)

- Stored as a per-user, per-tournament preference (§7), values `all` or one `league_type`.
- When nothing is stored: if every operational grant the user holds is in one sport, that sport; otherwise `all`. "Grant" means whatever [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`) defines (for example the 2026-09-30 `LeagueMembership` or a sport-scoped role from AUTH-02). Until such grants exist the default is always `all`.
- The switch shows only when the user can see more than one sport.
- Effect: the sidebar shows only the focused root; the dashboard leagues panel and the setup checklist (D-SETUP-03-2 = B) show only the focused sport's leagues. Teams and Referees under a root link to the tournament-wide lists with a sport filter (`?sport=rescue`, suggestion). Referees filter on `league_eligibilities__league__league_type`, already prefetched in `RefereeListView` (`core/views/referee.py:41-52`).
- The tournament-wide lists stay reachable under Tournament setup.
- The focus never enters a permission check and is never stored on a membership row.

### 6. Pins (NAV-12, if D-NAV-12-1 = A and D-NAV-02-2 = A)

- Any tree node, league or stage node can be pinned and unpinned (a small ★ on hover, as in the mockup).
- Pins render in a "Pinned" block above Dashboard, in the order pinned, and only if their node is present in the user's filtered tree.
- Stored server-side per user and tournament, so they follow the user across devices and logins.

### 7. Per-user preference store (shared by NAV-10, NAV-11, NAV-12)

NAV-11 already proposes one store for personal list filters (decided in the meeting to be personal and persistent). Suggested shape, not discussed:

```python
class UserPreference(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    tournament = models.ForeignKey(Tournament, null=True, blank=True, on_delete=models.CASCADE)
    key = models.CharField(max_length=64)   # "nav.focus", "nav.pins", "filter.referee_list", …
    value = models.JSONField(default=dict)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "tournament", "key"], name="core_userpref_unique"),
        ]
```

A null `tournament` leaves room for global pins (D-NAV-12-1 = C) later. The nav context processor loads the user's `nav.*` rows for the current tournament in one query.

### 8. Smaller fixes covered here

- **NAV-05:** a shared error-summary partial at the top of forms ("Not saved", with links to the invalid fields); invalid POSTs return 400. The survey builder (`rescue/surveys.py:408-417`) is the first form fixed. Parent is TRACK-GEN, not NAV-00; listed here because it's general UX with no decision.
- **NAV-06:** league and team create/edit use `NextUrlMixin` (`core/nav.py:26-38`); `next` becomes success and cancel URL; "Save and add another" on league create. Today: `core/views/league.py:150-154`, `core/views/team.py` `_TeamMixin.get_success_url`.
- **NAV-08:** the Teams overview shows a panel with New team / Import CSV for every league the user may edit, including leagues with no teams (today only leagues with teams get one: `core/views/team.py:47-51`).
- **NAV-09:** reorder and Edit/Delete move into the dashboard panel (`templates/tournament/dashboard.html:78-107`); `tournament:league_list` redirects to the dashboard; references updated (`core/views/league.py:153-154`, the league delete success URL, PR #215's `team/list_all.html`). The planned league picker ("Choose leagues", owned by [2026-10-14-tournament-setup-league-catalog-design.md](2026-10-14-tournament-setup-league-catalog-design.md)) is reached from this dashboard panel only.
- **NAV-13:** Ctrl-K / ⌘K focus the jump box from any page that shows it, not inside text inputs, not clashing with the results grid's `/`. Follow-up to PR #212, which removes the ⌘K hint and adds no shortcut.

<table>
<tr><th>Before: Teams overview with no teams</th><th>Before: inert jump box</th></tr>
<tr>
<td><img src="../../design-review-2026-10/navigation-tree/nav-before-teams-overview.png" alt="Teams overview empty" width="420"></td>
<td><img src="../../design-review-2026-10/navigation-tree/nav-before-topbar-jump.png" alt="Jump to box" width="420"><br><img src="../../design-review-2026-10/navigation-tree/nav-before-rescue-schedule.png" alt="rescue schedule without rounds/fields links" width="420"><br><em>The rescue Schedule page needs rounds and fields but doesn't link to them.</em></td>
</tr>
</table>

### Who sees what

This spec doesn't define permissions. Today's behaviour (`core/context_processors.py:55-100`, `templates/base.html:75-80`) for reference:

| Viewer | Sidebar today | In the new tree |
|---|---|---|
| Anonymous (public tournament) | no sidebar | unchanged; public navigation is [2026-10-14-public-tournament-site-design.md](2026-10-14-public-tournament-site-design.md) (`docs/spec-public-site`) |
| Signed in, no membership | Dashboard, Leagues, Teams, Rescue, Referees, league/stage tree | only nodes they can open (ACCESS-04); no Rescue hub cards that 403 |
| Referee (linked `Referee` row) | + My matches (soccer only) | + My matches; rescue runs and "My reviews" per the rescue and documents specs |
| Editor | + Enter results, Inspection, stages open Progress | per the role model in [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`; D-ACCESS-00-1 decides whether EDITOR survives) |
| Host / region admin / superuser | + Mail, all edit actions | everything, plus Tournament setup |

## Implementation plan

Ordered. "Ready now" items need no open decision.

**Ready now**

1. **NAV-07: hide soccer-only Venues / Teams & fixtures on rescue leagues.** S. No decision (whether `Venue` and `RescueField` merge is D-RES-03-1, and this fix holds either way). Coordinate with PR #231 (Venue → Field rename), which touches the same template.
2. **NAV-06: Save/Cancel return to origin; "Save and add another".** S. After PR #215 merges (it adds `NextUrlMixin` to stage edit and schedule settings and the `url_back_here` tag). The league picker (a building block from the setup-catalog spec) uses the same return-to-origin pattern.
3. **NAV-08: Teams overview panels for every editable league.** S. After PR #215, folding in its empty-state links (no duplicate link sets).
4. **NAV-09: fold the Leagues page into the dashboard.** S. After PR #215 (update its `league_list` links). The league picker's "Choose leagues" link goes on the dashboard only.
5. **NAV-13: Ctrl/⌘-K for the jump box.** S. After PR #212 (closes #204). Resolving rescue runs waits on RES-09.
6. **NAV-05: error summary at the top of forms, 400 on invalid POST.** M. Independent.
7. **NAV-11 + the preference store (§7).** M. The behaviour was decided (1:40:25); the store's shape is this spec's suggestion. Teams and Referees lists get league and name filters.
8. **NAV-04, part 1: breadcrumb helper and missing levels on core pages.** M. The rescue "RL" crumb target waits for item 9.

**Waits on decisions**

9. **NAV-03: one league home page.** L. Waits on **D-NAV-03-1**; the Rounds & fields panel waits on **D-RES-12-2** ([2026-10-14-rescue-competition-model-design.md](2026-10-14-rescue-competition-model-design.md) (`docs/spec-rescue-competition-model`)), and can ship first as links to the shared lists. Includes the Schedule-page links (shared with RES-11).
10. **NAV-01 + NAV-02: the tree and its sections.** L. Waits on **D-NAV-01-1**, **D-NAV-02-1**, **D-NAV-02-2**. Consumes the filtered nav data from [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`) / the 2026-09-30 spec; until that lands, keeps today's gates (`nav_can_edit_tournament`, `nav_can_enter_results`, `nav_my_matches_url`). Updates `core/tests/test_sidebar.py` (grouping; a single-sport tournament shows one root). Records the default order in `docs/DESIGN.md`.
11. **NAV-04, part 2: generated trail from the tree, Sport level, remove `crud/_breadcrumbs.html`.** M. After items 9 and 10. A test walks the tournament URL patterns and checks each trail.
12. **NAV-14: re-home the Rescue hub and retire `rescue:landing`.** M. After 9 and 10. Rescue-wide items wait on **D-RDOC-08-1** and **D-RDOC-09-1** ([2026-10-14-team-facing-features-design.md](2026-10-14-team-facing-features-design.md) (`docs/spec-team-facing-features`)); rounds and fields on **D-RES-12-2**.
13. **NAV-10: sport focus.** M. Waits on **D-NAV-10-1**; its default rule waits on the grant model in [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`; D-ACCESS-00-2, AUTH-02). Needs items 7 and 10.
14. **NAV-12: pins.** M. Waits on **D-NAV-12-1** and comes after the default sections (**D-NAV-02-2** = A). Needs items 7 and 10.
15. **SETUP-03 filter hook.** S, inside the checklist PR from [2026-10-14-tournament-setup-league-catalog-design.md](2026-10-14-tournament-setup-league-catalog-design.md) (`docs/spec-setup-catalog`). Waits on **D-SETUP-03-2**. If B, the checklist ships grouped per league first and reads the focus once item 13 lands.

ACCESS-04 (show only what the user can open) is implemented under [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`); items 10 and 12 must use its check rather than add their own.

## Out of scope / handled elsewhere

- **Permissions, role model, ACCESS-04 (formerly NAV-15), D-ACCESS-00-1/2/3, AUTH-02:** [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`), which extends the [2026-09-30 league-scoped access spec](2026-09-30-league-scoped-access-navigation-design.md).
- **Rescue rounds/fields scope (D-RES-12-2 = D-NAV-03-2), one field model (D-RES-03-1), run numbers for the jump box (RES-09), rescue "Enter results" and rescue runs in My matches (RES-01):** [2026-10-14-rescue-competition-model-design.md](2026-10-14-rescue-competition-model-design.md) (`docs/spec-rescue-competition-model`).
- **Surveys and Cabinet (D-RDOC-08-1 = D-NAV-14-2), Reservations (D-RDOC-09-1 = D-NAV-14-1), "My reviews" (RDOC-06):** [2026-10-14-team-facing-features-design.md](2026-10-14-team-facing-features-design.md) (`docs/spec-team-facing-features`).
- **The setup checklist itself, D-SETUP-03-1, the league catalog and league picker on the dashboard:** [2026-10-14-tournament-setup-league-catalog-design.md](2026-10-14-tournament-setup-league-catalog-design.md) (`docs/spec-setup-catalog`).
- **Public navigation, `soccer:next_matches` displays:** [2026-10-14-public-tournament-site-design.md](2026-10-14-public-tournament-site-design.md) (`docs/spec-public-site`).
- **Volunteer roles feeding what a user sees:** [2026-10-14-accounts-cms-integration-design.md](2026-10-14-accounts-cms-integration-design.md) (`docs/spec-accounts-cms`), and the volunteers section of the federation proposal (`docs/superpowers/specs/2026-10-08-federation-design.md` on branch `docs/federation-proposal`, §9: `VolunteerRole` / `VolunteerAssignment` are tournament- and league-scoped).

Existing GitHub work:
- #50 (closed) and its plan built the current sidebar and left "collapse/expand memory" out of scope; the 2026-04-23 phase-1 spec kept the nested League → Stage tree unchanged. This spec replaces that structure.
- #77 / PR #215 (open): navigation dead ends. Merge first. It overlaps NAV-06 (adds `NextUrlMixin` to stage edit and schedule settings, not to league/team forms), NAV-08 (empty-state "New <abbrev> team" links, only when the tournament has no teams), NAV-09 (its `team/list_all.html` links to `league_list`) and ACCESS-04 (disabled-with-reason pattern).
- #204 / PR #212 (open): wires "Jump to" to the match-code resolver, removes the ⌘K hint and adds no shortcut. Merge first; NAV-13 is the follow-up.
- PR #219 (merged): brought in the Rescue hub that NAV-14 retires.
- PR #231 (open): Venue → Field rename; touches the league page Venues button (NAV-07).
