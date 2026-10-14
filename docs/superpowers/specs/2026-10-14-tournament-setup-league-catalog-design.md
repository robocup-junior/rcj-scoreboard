# Tournament setup, league catalog and templates

**Status:** proposed: open decisions (draft PR)
**Date:** 2026-10-14
**Source:** 2026-10-13 soccer + rescue walkthrough (decisions D-SETUP-01-1, D-SETUP-01-2, D-SETUP-02-1 to D-SETUP-02-5, D-SETUP-03-1, D-SETUP-04-1, D-SETUP-04-2, D-SETUP-05-1, D-SETUP-06-1, D-SETUP-10-1, D-RDOC-01-2); issue drafts SETUP-01, SETUP-02 (absorbs SOC-10), SETUP-03, SETUP-04, SETUP-05, SETUP-09, SETUP-10, RES-05 (absorbs SETUP-06), the template part of RDOC-01
**Related specs:** [`2026-09-30-league-scoped-access-navigation-design.md`](2026-09-30-league-scoped-access-navigation-design.md), `2026-10-08-federation-design.md` (branch `docs/federation-proposal`)
**Depends on / blocks:** depends on [2026-10-14-rescue-competition-model-design.md](2026-10-14-rescue-competition-model-design.md) (`docs/spec-rescue-competition-model`; D-RES-10-1, SuperTeam league or stage, decides the `SIRST` row; D-RES-12-2 and D-RES-03-1 shape the rescue checklist items) and [2026-10-14-navigation-tree-design.md](2026-10-14-navigation-tree-design.md) (`docs/spec-navigation-tree`; where the league list lives; D-SETUP-03-2, the checklist filter). Coordinates with [2026-10-14-team-facing-features-design.md](2026-10-14-team-facing-features-design.md) (`docs/spec-team-facing-features`; D-RDOC-01-1, shared document config) and [2026-10-14-public-tournament-site-design.md](2026-10-14-public-tournament-site-design.md) (`docs/spec-public-site`; D-SETUP-09-1, visibility in setup). Settles #229.

## Summary

In the meeting, David set up a test tournament by typing every league by hand: five
rescue leagues plus `SIR` and `SIRST`. Along the way he hit free-text abbreviations,
a validator that rejects dashes, no league step after creating the tournament, and
rescue defaults (ranking mode, document deadline) that had to be found in several
submenus. The group wants a new tournament to start mostly pre-filled: the standard
RCJ leagues as pre-ticked checkboxes with fixed codes, defaults from a template, and a
dashboard list of what is still missing.

This spec defines four building blocks for that: a **league catalog** (a code-defined
table of the standard RCJ leagues), a **league picker** (a host page listing the catalog
as checkboxes), a **setup checklist** (a dashboard panel of what is still missing) and a
**tournament daily time window**. It settles **one standard table of league names and
codes** (the main decision), where the picker sits, and what a template is and where it
lives.

## Decisions

| ID | Question | Options | Meeting leaning | Suggested default | Decided by | Unblocks |
|---|---|---|---|---|---|---|
| [D-SETUP-02-1](#d-setup-02-1-which-abbreviation-scheme-is-the-standard) | Which abbreviation scheme is the standard? | A) meeting `RL/RLE/RM/RME/RS`, `SIR/SV(IS)/SIRST`; B) #229 `IR/VIS/E1SK/E1IR`, `LINE/LINEE/MAZE/MAZEE/SIM`, `OS` | A (02:25, 03:19) | **A**, with the full table below | all (soccer, rescue, maintainers) | SETUP-01, SETUP-02, SETUP-04, #229 |
| [D-SETUP-02-2](#d-setup-02-2-soccer-vision-sv-or-svis) | Soccer Vision: `SV` or `SVIS`? (also D-SOC-10-1) | A) `SV`; B) `SVIS` | none (03:05–03:19) | **A** `SV`, weakly | soccer | SETUP-02 catalog row |
| [D-SETUP-02-5](#d-setup-02-5-which-undiscussed-leagues-are-in-the-table) | Are soccer Entry and OnStage in the table, with which codes? (also D-SOC-10-2) | A) include, codes in the A pattern; B) leave out (custom leagues) | none | **A for OnStage (`OS`, `OSE`); no suggestion for soccer Entry** | committee (soccer for Entry, OnStage for OnStage) | SETUP-02 catalog rows |
| [D-SETUP-02-3](#d-setup-02-3-are-standard-names-and-codes-locked-or-only-pre-filled) | Are standard names and codes locked, or only pre-filled? | A) both locked; B) pre-filled, editable (#229); C) code locked, name editable | A for the code (01:57), names editable (07:18) | **C** | maintainers | SETUP-01, SETUP-02 |
| [D-SETUP-02-4](#d-setup-02-4-allow-dashes-in-abbreviations) | Allow dashes in abbreviations? | A) allow `-`; B) letters and digits only | none (02:12, 11:07) | **B**, with a clearer message | maintainers | SETUP-02 validator |
| [D-SETUP-01-1](#d-setup-01-1-where-does-the-league-picker-sit) | Where does the league picker sit? | A) create-flow step + dashboard; B) separate page, reached from the dashboard only; C) create flow only | A (09:03, 09:35) | **A** | maintainers | SETUP-01, SETUP-04 |
| [D-SETUP-01-2](#d-setup-01-2-which-catalog-leagues-are-pre-ticked) | Which catalog leagues are pre-ticked? | A) all; B) all except Entry and OnStage; C) per template | A (09:47); but RLE isn't run at internationals (04:26) | **A** (all selectable rows), **C** once copy-from-previous exists | committee (soccer, rescue) | SETUP-01 |
| [D-SETUP-04-1](#d-setup-04-1-where-does-a-new-tournaments-template-come-from) | Where does a new tournament's template come from? | A) built-in RCJ standard; B) per region; C) copy a previous tournament; D) built-in + copy | templates yes, no source named (1:34:44) | **D**, built-in first, copy second | all | SETUP-04 |
| [D-SETUP-04-2](#d-setup-04-2-where-do-templates-live-and-who-edits-them) | Where do templates live, who edits them? | A) code constants; B) JSON in the repo; C) DB rows edited by admins | none | **B** (catalog itself stays a code constant) | maintainers | SETUP-04, RDOC-01 templates |
| [D-RDOC-01-2](#d-rdoc-01-2-where-do-rubric-templates-live) | Where do rubric templates live? | A) versioned JSON in the repo; B) uploaded/pasted per tournament; C) in-app library | A-ish, "one JSON file that's easy to manage … I don't know" (52:40) | **A**, same mechanism as D-SETUP-04-2 = B | rescue + maintainers | RDOC-01 (template part) |
| [D-SETUP-05-1](#d-setup-05-1-one-rescue-document-deadline-or-one-per-league) | One rescue document deadline, or one per league? | A) one tournament-wide; B) per league with a shared default | A (16:03, 54:16) | **A in the setup UI**, stored per league as today | rescue (with D-RDOC-01-1) | SETUP-05 |
| [D-SETUP-06-1](#d-setup-06-1-which-rescue-leagues-get-the-best-7-602020-default) | Which rescue leagues get the best-7, 60/20/20 default? | A) all five; B) Line and Maze incl. Entry; C) per league in the template | none beyond Line (26:15–26:56) | **C** as the mechanism; values for Simulation: needs the rescue people | rescue | RES-05 |
| [D-SETUP-03-1](#d-setup-03-1-what-happens-to-the-checklist-once-done-or-dismissed) | What happens to the checklist once done or dismissed? | A) hides for good once the required steps are done; B) collapses, stays reachable; C) always shown | B or C (17:41) | **B** | maintainers | SETUP-03 |
| [D-SETUP-10-1](#d-setup-10-1-how-is-a-teams-origin-stored) | How is a team's origin stored? | A) restrict `country` choices; B) FK to `Region`; C) `Region` FK + keep `country` | B or C (1:28:13) | **C** | maintainers | SETUP-10 |

Code pointers are `path:line` on `origin/main` 727d055.

---

### D-SETUP-02-1: Which abbreviation scheme is the standard?

**This is the main decision of this spec.** Everything else (the picker, templates,
#229's pre-fill, match codes) reuses whatever table comes out of it.

**Context.** League codes are free text today (`core/forms/tournament.py:165`), and they
end up in URLs (`core/tournament_urls.py:149`, `leagues/<str:abbrev>/`), match codes
(`soccer/models/match.py:237`, `f"{abbrev}#{order}:{seq:02d}"`), the sidebar and every
table. At 01:15 David asked "why do we have different abbreviations that we can put here,
and different names? Those should probably get defaults based on the type of league
that you choose … otherwise you end up with capitalized, non-capitalized, different
spellings, which I made a mess with on Catigoal." The rescue side answered (02:25):
"normally we just use RLE or RL, and RM, RS, whatever." Soccer (03:05–03:19) proposed IR
for Infrared, and then "V would also be fine, but then it would have to be prefixed with
S for soccer, so it doesn't interfere with the Rs for rescue, to fit the same pattern."

Two written sources disagree, and the code and test data already contain a third set
(importer-derived codes and CatiGoal fixtures):

![The meeting's hand-made leagues on the dashboard: RL, RLE, RM, RME, RS, SIR, SIRST](../../design-review-2026-10/tournament-setup-league-catalog/nav-before-dashboard.png)

*The leagues David created by hand in the meeting, which is scheme A in practice.*

#### The two schemes side by side, and what already exists

| League | **A) Meeting** (2026-10-13) | **B) #229** (open issue) | Already in the code or data on `main` |
|---|---|---|---|
| Rescue Line | `RL` | `LINE` | `import_cms`: `LINE` (from CMS id `Line`) |
| Rescue Line Entry | `RLE` | `LINEE` | `import_cms`: `LINENL` (from `LineNL`) |
| Rescue Maze | `RM` | `MAZE` | `import_cms`: `MAZE` |
| Rescue Maze Entry | `RME` | `MAZEE` | `import_cms`: `MAZENL` |
| Rescue Simulation | `RS` | `SIM` | (not imported) |
| Soccer Infrared | `SIR` | `IR` | `League.abbrev` help text: "IR, VIS, E1SK" (`core/models.py:245`) |
| Soccer Vision | `SV` or `SVIS` (D-SETUP-02-2) | `VIS` | CatiGoal RCJ International 2025 fixture: `OPEN`, `LW` |
| Soccer Infrared SuperTeam | `SIRST` (if a league, D-RES-10-1) | none | CatiGoal 2025 fixtures: `STLW`, `STOP`, `STENT` as separate leagues |
| Soccer Entry | not discussed | `E1SK` (Entry 1:1 Standard Kit), `E1IR` (Entry 1:1 Infrared) | CatiGoal Europe 2025 fixture: `ENT`, `1LW`, `2LW` |
| OnStage | not discussed | `OS` | none |
| OnStage Entry | not discussed | none | none |
| **Discipline prefix?** | yes: `R…`, `S…` | no | no |
| **Registry?** | "This should not even be a field" (01:57) | "No … fixed registry of allowed codes"; "exact codes to be agreed in this issue" | none |

Sources: the transcript; #229's body;
`rescue/management/commands/import_cms.py:98-102,176-180`;
`soccer/tests/fixtures/catigoal/RCJI25_leagues.json` and `RCJE2025_leagues.json`. The
2026 active-teams-by-region export (the source for PR #223) still says "Soccer Open" /
"Soccer Lightweight", and the CatiGoal fixtures use `OPEN` / `LW`. The meeting said both
names have since been retired (02:49: "We had LW for Lightweight and OP or something for Open,
both of which we have renamed"). The code already uses "Soccer Vision" and "Soccer
Infrared" for inspection categories (`soccer/models/inspection.py:26-30`).

#### Options

- **A) Meeting scheme.** One letter for the discipline (`R`, `S`, later `O`), then the
  league, then `E` for Entry.
  - Data model: none. It's a catalog table change.
  - UI: codes are short and grouped by discipline in sorted lists. They don't collide
    across sports (`RS` is Rescue Simulation; there is no bare `S…` rescue code).
  - Migration: none on `main`, because no catalog exists there. `import_cms` keeps
    producing `LINE`/`LINENL` for imported events unless it is mapped (see the Proposed
    design). Imported tournaments are custom leagues either way.
  - Effort: S (edit one table).
- **B) #229's scheme.** Short sport-less codes (`IR`, `VIS`, `LINE`, `SIM`).
  - Data model: none.
  - UI: readable, but `LINE`, `MAZE` and `SIM` carry no discipline, and nothing stops a
    future soccer or OnStage code from colliding. #229 explicitly leaves the codes "to be
    agreed in this issue", so it isn't a firm counter-position.
  - Migration: none. Effort: S.

**Suggested default:** **A**, with this as the proposed full table (to accept or reject
row by row):

| Key (proposal) | Name | Code | `league_type` | Rescue sub-league | Row exists if |
|---|---|---|---|---|---|
| `rescue_line` | Rescue Line | `RL` | rescue | `line` | always |
| `rescue_line_entry` | Rescue Line Entry | `RLE` | rescue | `line_entry` | always |
| `rescue_maze` | Rescue Maze | `RM` | rescue | `maze` | always |
| `rescue_maze_entry` | Rescue Maze Entry | `RME` | rescue | `maze_entry` | always |
| `rescue_simulation` | Rescue Simulation | `RS` | rescue | `simulation` | always |
| `soccer_infrared` | Soccer Infrared | `SIR` | soccer | none | always |
| `soccer_vision` | Soccer Vision | `SV` / `SVIS` | soccer | none | always (code per D-SETUP-02-2) |
| `soccer_infrared_superteam` | Soccer Infrared SuperTeam | `SIRST` | soccer | none | while soccer runs SuperTeam as a separate league (D-RES-10-1 = B or C, or the transition under the suggested A; marked transitional) |
| `soccer_vision_superteam` | Soccer Vision SuperTeam | `SVST` / `SVISST` | soccer | none | same, and only if soccer runs one (not discussed) |
| `onstage` | OnStage | `OS` | onstage | none | if D-SETUP-02-5 = A |
| `onstage_entry` | OnStage Entry | `OSE` | onstage | none | if D-SETUP-02-5 = A |
| soccer Entry rows | (soccer to name) | `S…E…` | soccer | none | if D-SETUP-02-5 = A |

Why A: it is what the people who run the events already use (rescue: "normally we just
use RLE or RL", soccer: an S prefix "to fit the same pattern"), and it is the only scheme
with a discipline prefix, which the meeting asked for explicitly. #229's useful parts
still apply to *custom* leagues: deriving a code from the name, and adding a number on a
collision (`IR2`). The result is recorded in #229 (see Implementation plan, PR 1).

**Outcome:** _pending_

---

### D-SETUP-02-2: Soccer Vision: `SV` or `SVIS`?

**Context.** (03:05) "for Vision we just put VIS or something." / (03:12) "I think in
Incheon we used V mostly." / (03:19) "V would also be fine, but then it would have to be
prefixed with S for soccer." Also answers D-SOC-10-1.

**Options.**
- **A) `SV`**: one letter for the league, the same as the rescue pattern (`RL`, `RM`,
  `RS`), and it matches what Incheon used ("V"). The SuperTeam code is `SVST`.
- **B) `SVIS`**: matches #229's `VIS` and the old help-text example. It is
  more recognisable to someone who doesn't know the scheme. The SuperTeam code is `SVISST` (6
  characters, which still fits `max_length=10`).

Neither option affects the data model, migration or effort (one table cell). Match codes get
one or three characters longer (`SV#1:03` vs `SVIS#1:03`).

**Suggested default:** **A (`SV`)**, weakly. It is consistent with the rescue codes and
with Incheon. `SIR` keeps "IR" only because IR is itself the established abbreviation for
infrared. This is the soccer people's call.

**Outcome:** _pending_

---

### D-SETUP-02-5: Which undiscussed leagues are in the table?

**Context.** Soccer Entry and OnStage were not discussed. #229 gives `E1SK`/`E1IR` and
`OS`. Rescue Line Entry was questioned ("we don't run that at
internationals", 04:26) but stays, because the rescue CMS has it. Also answers D-SOC-10-2.

**Options.**
- **A) Include them, with codes in the A pattern.** OnStage gets `OS` and `OSE`
  (`O` + `S`tage, `E`ntry). Soccer Entry gets `S` + an Entry code that the soccer people
  name (#229 suggests `E1SK`/`E1IR`, which would become `SE1SK`/`SE1IR`; CatiGoal Europe
  2025 used `ENT`, `1LW`, `2LW`).
  - Data model: none.
  - UI: OnStage rows stay listed but disabled ("coming soon") while no OnStage app exists
    (`League.Type.ONSTAGE` exists at `core/models.py:252`, but there are no views).
  - Effort: S.
- **B) Leave them out.** Hosts add them as custom leagues with free-text codes, which is
  exactly the inconsistency the meeting wanted to avoid, but only for rarely-run leagues.

**Suggested default:** **A for OnStage** (`OS`, `OSE`). It costs nothing, keeps OnStage
visible as "coming soon", and `OS` is already #229's code. **No suggestion for soccer
Entry**: this needs the soccer people to say which Entry leagues exist in the current rules
and what they are called.

**Outcome:** _pending_

---

### D-SETUP-02-3: Are standard names and codes locked, or only pre-filled?

**Context.** (01:57) "This should not even be a field." (07:18) "And then afterwards you
can modify the names." / "Yeah, and you can modify or add more, and take some out." #229
says "The field stays editable". It also says changing an existing code "breaks links and
QR codes", which is an argument for locking it.

![Add-league form today: free-text Name and Abbrev, even after picking a rescue sub-league](../../design-review-2026-10/tournament-setup-league-catalog/setup-before-add-league.png)

**Options.**
- **A) Lock both** for catalog leagues.
  - Data model: the league needs to know it came from the catalog, so add
    `League.catalog_key` (see the Proposed design).
  - UI: the name and code are read-only on the edit form.
  - This contradicts "afterwards you can modify the names" (07:18).
- **B) Pre-fill, editable** (#229).
  - Data model: none.
  - UI: the JS pre-fill from the type or sub-league, as #229 describes.
  - Downside: the drift the meeting complained about comes back as soon as someone edits.
    A host can also change a code after QR codes and match sheets are printed.
- **C) Lock the code, keep the name editable.**
  - Data model: `League.catalog_key`, as in A.
  - UI: the edit form shows the code as text with the note "standard code, fixed".
    Custom leagues and imported leagues (`catalog_key` empty) keep free text for both.
  - Migration: an additive nullable column. Existing leagues are left as custom.
  - Effort: S–M.

**Suggested default:** **C**. It matches both quotes: the code "should not even be a
field", while names can be edited afterwards. It also protects URLs and match codes. A host
who really needs a different code (two pools of the same league, say) creates a custom
league. The meeting doubted anyone would ("I don't really know why you would have
multiple").

**Outcome:** _pending_

---

### D-SETUP-02-4: Allow dashes in abbreviations?

**Context.** David typed "R-LE" (02:12) and "SIR-ST" (11:07). Both were rejected by
`core/models.py:244` (`^[A-Z0-9]+$`) and `core/forms/tournament.py:228-232`.

![Abbreviation "RL-E" rejected: "Use uppercase letters and digits only."](../../design-review-2026-10/tournament-setup-league-catalog/setup-before-add-league-dash-rejected.png)

**Options.**
- **A) Allow `-`.**
  - Data model: change the regex on the model and the form. The `Upper(abbrev)` unique
    index is unaffected.
  - Risk: codes appear in `leagues/<str:abbrev>/` URLs (fine) and in match codes
    `SIR-ST#1:03`. The Jump-to resolver (PR #212) and CatiGoal mapping would need to be
    checked to see whether they parse codes.
  - Effort: S, plus the checks.
- **B) Letters and digits only.** Keep the rule. Fix the message to say why ("no dashes
  or spaces: the code is used in URLs and match codes") and update the help-text examples
  to the agreed table.
  - Effort: XS.

**Suggested default:** **B**. The agreed scheme has no dashes (`RLE`, `SIRST`), and with
catalog codes pre-filled and locked (D-SETUP-02-3) hosts rarely type one. Optional extra:
when the input contains a dash, suggest the code without it ("Did you mean RLE?").

**Outcome:** _pending_

---

### D-SETUP-01-1: Where does the league picker sit?

**Context.** (00:44) "ideally it should offer the default leagues and you can just put
check marks and hit 'add those'". (09:03) "If it can be in the dashboard already, where you
can just say 'I want to create these leagues'…" / "True. This is strictly doubling up."
(09:35) "it could be part of this new tournament flow, right? Where it asks you which of
these leagues you would like to add immediately."

Today, `TournamentCreateView` redirects straight to the dashboard (`core/views/tournament.py:83`),
whose Leagues panel only offers "+ New league" (`templates/tournament/dashboard.html:83-105`).
The league picker this spec defines is a host page at `/t/<slug>/leagues/select/`, with
"Choose leagues" as the dashboard's primary league button (see
[League picker](#league-picker)). The question is whether a host also lands on it straight
after creating the tournament.

![Create-tournament form today: single step, no league step after it](../../design-review-2026-10/tournament-setup-league-catalog/setup-before-create-tournament-required.png)

**Options.**
- **A) A step in the create flow, and reachable from the dashboard.** After "Create
  tournament", redirect to the picker (the same view) instead of the dashboard.
  - Data model: none.
  - UI: one page, two entry points.
  - Effort: XS on top of the picker: change the redirect target and add a "Skip for now" link.
- **B) A separate page only**, reached from the dashboard's "Choose leagues" button after
  the tournament exists. Hosts must find it there. It's the setup checklist's first step,
  so they probably will.
- **C) Create flow only.** Later changes go through the league list. This loses the
  "untick a league we're no longer running" path, and NAV-09 removes the league list
  anyway.

**Suggested default:** **A**. It is what the meeting described. It is nearly free once
the picker exists, because the "step" is a redirect to the same picker page, not a
multi-page form wizard. The picker must sit where NAV-09 puts the league list (the dashboard), per
[2026-10-14-navigation-tree-design.md](2026-10-14-navigation-tree-design.md) (`docs/spec-navigation-tree`).

**Outcome:** _pending_

---

### D-SETUP-01-2: Which catalog leagues are pre-ticked?

**Context.** (09:47) "By default they're all activated, and then you deselect the ones
you're not running that year." Against that: Rescue Line Entry is not run at internationals
(04:26), and the 2026 active-teams-by-region export (the PR #223 source) lists no Entry
leagues at all. Without a pre-tick rule, the picker ticks only leagues that already exist,
so a new tournament starts with every box empty.

**Options.**
- **A) All selectable rows** ticked on a tournament with no leagues yet. Rows for apps
  that don't exist (OnStage) stay unticked and disabled.
- **B) All except Entry and OnStage.** Fits internationals, not regionals that run Entry.
- **C) Whatever the template says.** With one built-in template this is the same as A or
  B. With copy-from-previous (D-SETUP-04-1), last year's leagues are ticked, which is
  exactly "basically the same leagues as last year" (00:44).

All three only change how the picker computes its initial ticks. No migration; effort XS.

**Suggested default:** **A** now, as the meeting asked; unticking is one click.
**C** once "copy from previous tournament" exists. Pre-ticking applies only while the
tournament has no leagues. After that, the picker shows what exists.

**Outcome:** _pending_

---

### D-SETUP-04-1: Where does a new tournament's template come from?

**Context.** (17:35) "It definitely makes sense to have a global pre-configuration for
stuff that needs to be set up anyway and that is predetermined." (1:34:44) "I think we
concluded that we want to have templates, so when you create a tournament you already get
a lot of stuff filled out, and you can edit it if you need to." No source was named. Today
a tournament starts empty. The only pre-filled paths are the CatiGoal import
(`core/views/catigoal_import.py`) and `import_cms` (a management command).

**Options.**
- **A) One built-in "RCJ standard" template.**
  - Data model: none, or a JSON file (see D-SETUP-04-2).
  - UI: no choice to make, or a single default option.
  - Effort: S–M.
- **B) Per-region templates.**
  - Needs an owner per region and a place to edit templates. The federation proposal
    (§11 "Content module", `ContentTemplate { scope: hub|region|node }`) is where regional
    templates would naturally live.
  - Effort: L, and it waits on the federation decisions.
- **C) Copy from a previous tournament.**
  - Data model: none; it is a copy routine. It copies leagues, rounds, rescue ranking
    settings, document and rubric configs, and the time window, but never teams, runs or
    people.
  - UI: a "Start from: [RCJ standard ▾ | <tournament you host>]" select on the create form.
  - Effort: M. It fits "the same leagues as last year".
- **D) Built-in default plus copy-from-previous.**

**Suggested default:** **D**, delivered in two steps. The built-in template comes first,
because it is all the meeting needs to stop typing leagues. Copy-from-previous follows,
because it carries over local changes (custom weights, rubrics) without anyone editing a
shared template. Per-region templates (B) wait for the federation design.

**Outcome:** _pending_

---

### D-SETUP-04-2: Where do templates live, and who edits them?

**Context.** No meeting leaning for tournament templates. For rubrics, (52:40) "we will
have templates ready, or have one JSON file that's easy to manage, put somewhere that you
can use. I don't know." This must stay compatible with D-RDOC-01-2.

**Options.**
- **A) Constants in code**, changed by pull request. This is how the league catalog is
  defined (a `CATALOG` tuple, see [League catalog](#league-catalog)).
  - Fine for the league table, which is coupled to code anyway (league types and rescue
    sub-leagues are enums).
  - Awkward for rubric question trees and per-league numbers.
- **B) JSON files in the repo**, validated by a test and loaded by a small loader.
  Changed by pull request: the committee proposes, maintainers merge.
  - Data model: none.
  - The same mechanism serves rubrics (D-RDOC-01-2 = A) and RDOC-01's "export as JSON"
    (this year's export becomes next year's template).
  - Effort: S–M.
- **C) Database rows** edited by site admins and region admins.
  - Needs an admin UI, versioning and permissions.
  - Fits the federation's hub-owned reference data later.
  - Effort: L.

**Suggested default:** **B** for template *content* (per-league defaults, deadline
offset, rounds, rubric and document sets). The **league catalog stays a Python constant**,
because adding a league type needs code anyway. Templates reference
catalog rows by `key`. Moving to C later is a loader change, not a format change.

**Outcome:** _pending_

---

### D-RDOC-01-2: Where do rubric templates live?

**Context.** (52:34) "I think we also need to standardize that, or have the template
already created based on the rubrics, right?" / (52:40) "one JSON file that's easy to
manage". (59:08) "with the rescue CMS it was copy-paste." Today the only reuse is pasting
JSON into each league's editor (`rescue/review.py:349`, "Edit as JSON" in
`static/js/rescue_document_builder.js:263-306`). `RescueDocumentConfig` (`rescue/documents.py:245`)
and `RescueReviewBlock` (`rescue/review.py:73`) are per league. RDOC-01 itself (sharing one
config across leagues, D-RDOC-01-1) is in [2026-10-14-team-facing-features-design.md](2026-10-14-team-facing-features-design.md) (`docs/spec-team-facing-features`). Only *where
templates live* is decided here, so the answer stays compatible with D-SETUP-04-2.

**Options.**
- **A) Versioned JSON files in the repo**, one per rescue sub-league (and per season),
  loaded into a league's config with a "Load template" button.
  - Same format as the existing `blocks_json`.
  - Effort: S.
- **B) Uploaded or pasted per tournament.** This is the workaround today, plus a file
  upload. No shared source of truth.
- **C) An in-app template library** (per season), edited by admins. Same cost as
  D-SETUP-04-2 = C.

**Suggested default:** **A**. It is the meeting's own suggestion, it reuses the existing
JSON shape, and it fits D-SETUP-04-2 = B: the tournament template points to rubric files
by path. B stays available through "Edit as JSON". The rubric *content* has to come from
the rescue committee.

**Outcome:** _pending_

---

### D-SETUP-05-1: One rescue document deadline, or one per league?

**Context.** (15:54) "the submission deadline is on a per-league basis" / (16:03)
"Technically, no." (17:07) "the rescue document submission deadline is before the
competition, right?" / "Yeah, three weeks." / "Then it needs to be set up much earlier".
(54:16) "ideally we would not have the document submission thing two or three times for
the different leagues". Today `RescueDocumentConfig.default_deadline` is per league
(`rescue/documents.py:257`), with a per-team override (`:311`). The row is created lazily
on the first visit (`rescue/documents.py:611-616`), so the setup checklist can't see it.

**Options.**
- **A) One tournament-wide rescue deadline**, applied to every rescue league's config.
- **B) Per league, with a shared pre-filled default.**

Both can keep today's storage, because the difference is in the UI. A true single stored
value means a new field or the shared config of D-RDOC-01-1 = A.

**Suggested default:** **A in the setup UI.** One "Document deadline" input on the
league step (shown when any rescue league is ticked), pre-filled as `start_date − 21 days,
23:59` in the tournament time zone, and written to every rescue league's
`RescueDocumentConfig` at provisioning. It stays stored per league, so it can still be
changed per league on the existing page (no migration). If D-RDOC-01-1 picks one shared
config, the per-league copies collapse with it. The time zone (anywhere-on-Earth) question
is RDOC-02 and not decided here.

**Outcome:** _pending_

---

### D-SETUP-06-1: Which rescue leagues get the best-7, 60/20/20 default?

**Context.** (26:15) "Seven, we normally do, right?" (26:31) "mean of normalized best N
plus document review plus technical challenge … 60/20/20, with best of seven." (26:53)
"That should probably be the default". Only Rescue Line was on screen. Today the defaults
are `SUM_OF_BEST_N_GAMES`, N=20 (`rescue/models.py:349-350`), the same fallback applies
with no config row (`rescue/ranking.py:97-98`), and provisioning creates no ranking config
(`rescue/league_provisioning.py:69-73`).

![Ranking settings as David set them by hand: Games + document review + technical challenge (60/20/20), best 7](../../design-review-2026-10/tournament-setup-league-catalog/res-before-ranking-settings.png)

**Options.**
- **A) All five rescue leagues.**
- **B) Line and Maze including Entry**, Simulation keeps its own default.
- **C) Per-league values in the template** (D-SETUP-04-2). The answer becomes data, and
  the rescue people can change it without a code change.

**Suggested default:** **C** as the mechanism, with best 7 and
`GAMES_DOCUMENT_CHALLENGE` for `RL`, `RLE`, `RM`, `RME`. **Simulation: no suggestion;
needs the rescue people.** Ranking code keeps a no-config fallback, but provisioning
always creates the row, so the fallback is only for old data. `import_cms` keeps source
values. The configurable weights and the clearer mode label are also in RES-05 (see the
Implementation plan).

**Outcome:** _pending_

---

### D-SETUP-03-1: What happens to the checklist once done or dismissed?

**Context.** (17:41) "a section of not-yet-configured things on the dashboard: 'You still
need to do this.' … You don't have to do them immediately, but at least you are aware of
all the things you still need to do."

The setup checklist (see [Setup checklist](#setup-checklist)) marks each step required or
optional. This decision sets when the panel leaves the dashboard, and what a host's
"Hide" or "Collapse" does.

**Options.**
- **A) Hides for good once the required steps are done.** While a required step is open,
  the panel shows until a host clicks **Hide** (one flag per tournament, shared by all
  hosts), and a **Setup checklist** button in the dashboard actions brings it back.
  Optional steps (time window, referees, and later rescue items such as finished maps and
  ranking settings) don't keep it alive, so they would never be shown once the required
  steps are done.
- **B) Collapse to a one-line summary** ("Setup: 3 items left · Show") that stays on the
  dashboard while *any* item, required or optional, is open. It disappears only when
  everything is done.
- **C) Always shown**, only collapsible. It also stays on the dashboard during the event,
  when it is noise.

All three are a small template and view change, with one boolean per tournament
(`Tournament.setup_checklist_collapsed`) for hiding or collapsing.

**Suggested default:** **B**. It keeps "at least you are aware", without the panel
dominating the dashboard on event day. Open question for review: should the collapse be
per user rather than per tournament? With separate soccer and rescue people, one host
collapsing it hides it for the other. If NAV-11 adds per-user preferences, use those.

**Outcome:** _pending_

---

### D-SETUP-10-1: How is a team's origin stored?

**Context.** (1:28:13) "'Team 2', from Åland Islands, which I did not know was a team.
Honestly, this country thing should probably not be 'country', but instead be limited to
the RoboCupJunior regions that we actually have."

Relevant code and data:
- `Team.country = CountryField()` (`core/models.py:359`) accepts any ISO code, and so do
  `TeamForm` (`core/forms/team.py:34`) and the CSV import (`core/csv_import.py:141-145`).
- `Region.country_codes` exists (`core/models.py:102-112`) but is only used for tournament
  ownership.
- PR #223 seeds the 35 regions active in 2026. Each has one country code. The default
  "Global" region (migration 0016) has none.
- The SuperTeam raffle mixes countries (13:20, D-RES-10-3), so the country is still an
  input somewhere.

**Options.**
- **A) Keep `country`, limit the choices** to the union of `Region.country_codes`.
  - No migration, effort S.
  - Doesn't record the region, and fails on a deployment that only has "Global".
- **B) Replace it with `Team.region` (FK).**
  - Matches the meeting's wording and the federation spec's `TeamIdentity.home_region`.
  - Loses the per-team country the raffle and display use, and needs a data migration
    mapping countries to regions.
  - Effort: M.
- **C) Add `Team.region` (nullable FK), keep `country`.**
  - The picker lists RCJ regions. Saving sets `region`, and `country` comes from the
    region's single code (left as is for multi-country regions).
  - Existing teams keep their country; a backfill maps a unique country match to a region.
  - Effort: M.

**Suggested default:** **C**. It follows the meeting (pick an RCJ region), lines up with
the federation design, and keeps the country for display and the SuperTeam raffle. When
no region other than "Global" exists, the form falls back to today's country list. That
keeps fresh installs working until PR #223 or #188 fills the regions.

**Outcome:** _pending_

---

## Already decided in the meeting

Not up for re-discussion in this PR:

- **(03:05–03:21)** Soccer codes take an `S` prefix (`SIR` for Infrared) so they don't
  collide with rescue's `R*` codes. The old Lightweight and Open league names are retired.
- **(02:25)** Rescue uses `RL`, `RLE`, `RM`, `RME`, `RS` in practice. Rescue Line Entry stays
  in the list because the rescue CMS has it (04:26).
- **(07:18)** After the standard leagues are created, names can be modified and leagues
  added or removed.
- **(09:03)** League creation belongs on the dashboard and in the new-tournament flow. The
  separate Leagues page "is strictly doubling up" (its removal is NAV-09, in
  [2026-10-14-navigation-tree-design.md](2026-10-14-navigation-tree-design.md) (`docs/spec-navigation-tree`)).
- **(17:11–17:35)** The rescue document deadline is about three weeks before the event and
  is set early, during setup. Reviewers and the rest of document setup come later.
- **(17:41)** The dashboard shows a "not yet configured" list, filterable by league, so
  soccer and rescue people see their own items.
- **(26:31–27:10)** The rescue ranking default is the normalized mean of the best 7 plus
  document review plus technical challenge, 60/20/20. The percentages should be configurable
  for local events.
- **(34:25)** Rescue rounds are named `R1`, `R2`, `R3`… (RES-11).
- **(1:34:44)** New tournaments are created from templates and edited where they differ.
  Soccer and rescue agree on one creation flow before building more (this spec).

## Proposed design

This section assumes the suggested defaults. Where a part depends on a decision, the
decision is marked inline.

### Flow

```
 /tournaments/new/                     /t/<slug>/leagues/select/?setup=1          /t/<slug>/
┌──────────────────────────────┐      ┌────────────────────────────────────────┐   ┌──────────────────────────────┐
│ Create tournament            │      │ Which leagues are you running?         │   │ Dashboard                    │
│                              │      │                                        │   │ ┌──────────────────────────┐ │
│ Start from [RCJ standard ▾]  │ ───► │ Rescue                                 │──►│ │ Get set up · 4 of 11     │ │
│   (D-SETUP-04-1 = D, step 2) │      │  [x] RL   Rescue Line                  │   │ │ [Rescue ▾] (D-SETUP-03-2)│ │
│ Name *          [         ]  │      │  [x] RLE  Rescue Line Entry            │   │ │ RL  ✓ ranking  ✓ deadline│ │
│ Slug *          [         ]  │      │  [x] RM   Rescue Maze                  │   │ │     ✗ finished map       │ │
│ Region *        [ ▾       ]  │      │  [x] RME  Rescue Maze Entry            │   │ │ Rescue: ✗ fields ✗ rounds│ │
│ Start date *    [         ]  │      │  [x] RS   Rescue Simulation            │   │ │ SIR ✗ venues ✗ teams     │ │
│ End date *      [         ]  │      │ Soccer                                 │   │ │                [Collapse]│ │
│ Time zone *     [Europe/… ▾] │      │  [x] SIR  Soccer Infrared              │   │ └──────────────────────────┘ │
│   (browser default, #228)    │      │  [x] SV   Soccer Vision  (D-02-2)      │   │ Leagues · 7                  │
│ Daily hours     [  ]–[  ]    │      │  [x] SIRST SuperTeam (per D-RES-10-1)  │   │ [Choose leagues] [+ Custom]  │
│ Description     [         ]  │      │ OnStage (coming soon)                  │   │ RL  Rescue Line              │
│                              │      │  [ ] OS   OnStage          disabled    │   │ …                            │
│ * required                   │      │                                        │   └──────────────────────────────┘
│ [Create tournament] [Cancel] │      │ Rescue defaults (shown if any R ticked)│
└──────────────────────────────┘      │  Document deadline [2027-03-12 23:59]  │
                                      │   start − 3 weeks, tournament time     │
                                      │  Ranking: best 7, docs + TC 60/20/20   │
                                      │   (from template; change per stage)    │
                                      │                                        │
                                      │ [Add these leagues]   Skip for now     │
                                      └────────────────────────────────────────┘
```

- **Step 1** is today's create form, plus required markers (`*`) in the shared
  `templates/tournament/_form_field.html:4`, so every form gets them; a browser time-zone
  default (#228); and the daily time window ([Daily time window](#daily-time-window)). The
  screenshot above shows that "Africa/Abidjan" is pre-selected only because it sorts first
  in `TIMEZONE_CHOICES` (`core/forms/__init__.py:3`). Whether "Is public" belongs here is
  D-SETUP-09-1, in
  [2026-10-14-public-tournament-site-design.md](2026-10-14-public-tournament-site-design.md) (`docs/spec-public-site`).
- **Step 2** is the league picker with `?setup=1`: rows pre-ticked (D-SETUP-01-2),
  codes shown but not editable (D-SETUP-02-3), and the rescue defaults fieldset
  (D-SETUP-05-1). "Skip for now" goes to the dashboard. The same page is reachable
  later from the dashboard's "Choose leagues" (D-SETUP-01-1 = A).
- **Step 3** is the dashboard with the per-league setup checklist (SETUP-03). Nothing else
  is a wizard step. Roles for committee members ("maybe put it into the tournament wizard",
  1:42:46) can become an extra checklist item once [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`) defines them.

The flow rests on four building blocks this spec defines: the league catalog, the league
picker, the setup checklist and the daily time window. None exists on `main` yet.

### League catalog

A code-defined table of the standard RCJ leagues, in a new module (proposed:
`core/league_catalog.py`). It stays a code constant (D-SETUP-04-2), because adding a
league type needs code anyway:

```python
@dataclass(frozen=True)
class CatalogLeague:
    key: str                      # stable id, e.g. "rescue_line"; stored on League.catalog_key
    name: str                     # "Rescue Line"
    abbrev: str                   # "RL"   (D-SETUP-02-1 / -02-2 / -02-5)
    league_type: str              # League.Type value: soccer / rescue / onstage
    rescue_subleague: str | None  # RescueLeagueConfig.Subleague value, rescue only
    inspection_category: str | None = None   # suggestion: "infrared"/"vision" for soccer rows

    @property
    def selectable(self) -> bool:
        return self.league_type in SELECTABLE_TYPES

SELECTABLE_TYPES = frozenset({"soccer", "rescue"})
CATALOG: tuple[CatalogLeague, ...] = (...)   # the rows of the table under D-SETUP-02-1
```

- **Rows:** the table under D-SETUP-02-1, in that order (rescue, soccer, OnStage). The
  `SIRST` row exists while soccer runs SuperTeam as a separate league (D-RES-10-1 = B or C,
  or the transition period under the rescue model spec's suggested A), marked transitional.
- **Selectable:** a row is selectable when its sport has a league app. Soccer and rescue
  rows are; OnStage rows are listed but disabled ("coming soon") until an OnStage app
  exists.
- **Single source:** the `League.abbrev` help text (`core/models.py:245`) and the
  `LeagueForm` pre-fill (#229) read from this table.
- Suggestion, not discussed: soccer rows could also pre-set the inspection profile category
  (`soccer/models/inspection.py:26-30`), which hosts set by hand today.

### League picker

A host page listing the catalog leagues as checkboxes.

- **URL:** `/t/<slug>/leagues/select/` (URL name `tournament:league_select`), host only.
  `?setup=1` marks the create-flow entry (D-SETUP-01-1 = A): it changes the submit label
  to "Add these leagues", shows "Skip for now", and pre-ticks rows on a tournament with no
  leagues (D-SETUP-01-2).
- **Entry points:** the dashboard's Leagues panel, where "Choose leagues" becomes the
  primary button and "+ New league" stays for custom leagues (`LeagueCreateView`); the
  create flow; and the checklist's Leagues step.
- **Rows:** one per catalog row, grouped by sport, showing code and name. A row is ticked
  when the tournament already has the league. A tournament league matches a row by
  `catalog_key`, then by code, then by name (case-insensitive). So a tournament that
  already has `LINE` "Rescue Line" (an import or an old demo) matches the `RL` row by
  name, keeps its code, and is shown as existing. Rows that aren't selectable are shown
  disabled.
- **Tick:** creates the league, appended to the league order (see
  [Applying the template](#applying-the-template)).
- **Untick:** deletes the league only when it is not in use. A league is in use when it
  has teams or stages, **ignoring empty auto-provisioned rescue stages**: the "Main
  competition" and "Technical Challenge" stages that `provision_rescue_league` creates
  count only once they have maps, runs or stage entries. Otherwise a just-created rescue
  league would be locked at once. A league in use is shown ticked and locked, with the
  reason.
- **Custom leagues** (no catalog row) keep using "+ New league".
- **Rescue defaults fieldset:** shown when any rescue row is ticked (D-SETUP-05-1, RES-05).

### Setup checklist

A dashboard panel computed by a pure function over the tournament (proposed:
`core/setup_checklist.py`):

```python
@dataclass(frozen=True)
class SetupStep:
    key: str               # "leagues", "time_window", "rl.finished_map", …
    title: str
    hint: str              # one line: what to do and why
    count: int             # done when count > 0
    url: str | None        # None while an earlier step blocks this one
    required: bool = True
    display: str = ""      # shown instead of the count, e.g. "09:00–17:00"
    league: League | None = None   # None for tournament-wide steps

def checklist(tournament) -> list[SetupStep]: ...
def is_complete(steps) -> bool:   # every required step done
```

- Shown to hosts only, as the first panel on the dashboard. Each step shows ✓ or its
  count (or `display`) and links to its page. Steps are grouped: tournament-wide first,
  then one group per league in league order.
- Unit-tested as a pure function: no request, no view.
- Collapse and hide behaviour follows D-SETUP-03-1; the filter follows D-SETUP-03-2.

| Scope | Step | Done when | Required | Links to |
|---|---|---|---|---|
| Tournament | Leagues | at least one league | yes | league picker |
| Tournament | Time window | the tournament has a time window, or every league has its own (display: the hours, or "per league") | no | tournament edit form |
| Tournament | Referees | ≥1 referee | no; yes when soccer's "Referees per match" is ≥ 1 (D-SOC-03-1, [2026-10-14-soccer-dropouts-manual-scheduling-design.md](2026-10-14-soccer-dropouts-manual-scheduling-design.md) (`docs/spec-soccer-swiss-dropouts`)) | referee list |
| Tournament | Go public | `is_public` set (only if D-SETUP-09-1 = C, as [2026-10-14-public-tournament-site-design.md](2026-10-14-public-tournament-site-design.md) (`docs/spec-public-site`) suggests) | no | public page settings |
| Soccer league | Venues | ≥1 core `Venue` for the league (PR #231 renames this to Field) | yes | venue list |
| Soccer league | Teams | ≥1 team in the league | yes | team list |
| Soccer league | Stages | ≥1 stage in the league | yes | league page |
| Rescue (tournament) | Fields, Rounds | ≥1 `RescueField` / `RescueRound` (`rescue/models.py:120-160`). Scope follows D-RES-12-2 / D-RES-03-1 | yes | rescue Fields / Rounds pages |
| Rescue league | Teams | ≥1 team in the league | yes | team list |
| Rescue league | Document deadline | `RescueDocumentConfig.enabled` and `default_deadline` set (`rescue/documents.py:256-257`) | yes | document settings |
| Rescue league | Ranking settings | a `RescueRankingConfig` row exists | no | ranking settings |
| Rescue league | Finished map | ≥1 `RescueMap.is_finished` (`rescue/models.py:184`) per Main competition stage | no | the stage's maps |

Which steps are required is a proposal for review; it matters mainly under D-SETUP-03-1
= A. Rescue leagues are not asked for core venues (if D-RES-03-1 = A, the rescue Fields
item counts core `Field` rows linked to the league instead). The filter (D-SETUP-03-2) is
decided in [2026-10-14-navigation-tree-design.md](2026-10-14-navigation-tree-design.md) (`docs/spec-navigation-tree`), which suggests reusing its per-user sport focus.
Grouping by league works with either answer.

### Daily time window

The hours play runs each day, set once per tournament and overridable per league.

- `Tournament.day_starts_at` / `day_ends_at`: nullable `TimeField`s, naive in the
  tournament time zone. Both or neither; the end must be after the start. Settable on the
  create and edit forms (as "Daily hours").
- `League.day_starts_at` / `day_ends_at`: nullable overrides with the same rule.
  `League.time_window()` resolves the inheritance, like `League.scoring()`
  (`core/models.py:296`).
- **Fill availability from time window** (host, POST) on the venue list and on the
  referee list: for each tournament day, create a `VenueAvailability` /
  `RefereeAvailability` for every venue or referee that has no window on that day yet.
  Idempotent.
- Per-day variation (for example a setup-only first day) is a follow-up.

### Data model

- `League.catalog_key = CharField(max_length=40, blank=True, default="")`, set only when a
  league is created from the catalog (if D-SETUP-02-3 = A or C). Empty means a custom or
  imported league.
  - Partial unique constraint on `(tournament, catalog_key)` where it is not empty: one of
    each standard league per tournament.
  - The edit form makes `abbrev` read-only when `catalog_key` is set.
  - Existing leagues are not backfilled. They keep working as custom leagues.
- The daily time window fields on `Tournament` and `League` (see
  [Daily time window](#daily-time-window)), and the checklist's collapse flag
  (D-SETUP-03-1).
- No new template model (D-SETUP-04-2 = B). Templates are JSON files, for example
  `core/setup_templates/rcj-standard.json` (path to be agreed):

```json
{
  "key": "rcj-standard",
  "version": 1,
  "leagues": ["rescue_line", "rescue_line_entry", "rescue_maze", "rescue_maze_entry",
              "rescue_simulation", "soccer_infrared", "soccer_vision"],
  "rescue": {
    "document_deadline_days_before_start": 21,
    "rounds": 8,
    "ranking": {
      "default": {"mode": "GAMES_DOCUMENT_CHALLENGE", "best_n": 7, "weights": [60, 20, 20]},
      "rescue_simulation": null
    },
    "rubrics": {"rescue_line": "rescue/rubric_templates/2027/line.json"}
  }
}
```

`"rounds": 8` comes from "We have eight rounds in total" (19:27). It is a suggestion,
because whether rounds are tournament-wide is D-RES-12-2. The `"rescue_simulation": null`
value means "keep the model default" until D-SETUP-06-1 is answered. The `weights` key
needs RES-05's configurable weights. Until then, only the 60/20/20 mode is selectable.

### Applying the template

One service function, called from the picker's POST in one transaction:
`apply_catalog_selection(tournament, ticked_keys, template, deadline)`.

- **Create:** for each newly ticked row, create the `League` with `league_type` and
  `catalog_key`. For rescue rows, call `provision_rescue_league(league, subleague)`
  (`rescue/league_provisioning.py:49-83`), the same as `LeagueCreateView` does
  (`core/views/league.py:166-172`). Then create the stage's `RescueRankingConfig` from
  the template (RES-05), and the league's `RescueDocumentConfig` with `default_deadline`
  (SETUP-05).
- **Untick:** delete only leagues that are not in use, per the picker's rule (empty
  auto-provisioned rescue stages don't count).
- **Match existing leagues** by `catalog_key`, then code, then name, as the picker does;
  a matched league is left unchanged.

### Team origin (SETUP-10)

`Team.region` is a nullable FK (D-SETUP-10-1 = C). `TeamForm` shows a region select
limited to regions with country codes, and falls back to `country` when there are none. The
CSV import accepts a region slug or an ISO code that maps to exactly one region, and gives
a clear error otherwise. Existing teams keep their country and still display and save.

## Implementation plan

Ordered. "Ready now" means no open decision blocks it.

**Existing work.** If an implementation of any of these building blocks (league catalog,
league picker, setup checklist, daily time window) already exists in progress, adapt it to
this spec rather than starting from scratch: keep what matches, and change the catalog
content, rescue support, pre-ticking, the checklist steps and the collapse behaviour to
what is described here. Each item below is a normal PR against `main`.

1. **Record the standard table in #229** (SETUP-02). Comment with the accepted table and
   close or retitle #229 to "pre-fill from the standard table; derive for custom
   leagues". Waits on D-SETUP-02-1, -02-2, -02-5. Size XS. No code.
2. **Abbreviation validator message and help text** (SETUP-02, D-SETUP-02-4 = B). Say why
   dashes are rejected, and update the `League.abbrev` help-text examples. **Ready now**
   for the message; the examples follow the accepted table. Size XS.
3. **Daily time window** (SETUP-09 create form). `day_starts_at` / `day_ends_at` on
   `Tournament` and `League`, `League.time_window()`, the fields on the create and edit
   forms, and "Fill availability from time window" on the venue and referee lists.
   **Ready now.** Size M.
4. **League catalog and league picker** (SETUP-01, SETUP-02, absorbs SOC-10). The catalog
   module with `key` / `league_type` / `rescue_subleague`, the picker page with soccer
   and rescue rows, rescue provisioning on tick, the untick rule that ignores empty
   auto-provisioned stages, matching existing leagues, and "Choose leagues" on the
   dashboard. **Ready now** except the catalog rows, which wait on D-SETUP-02-1, -02-2,
   -02-5 (the `SIRST` row on D-RES-10-1). Size M.
5. **Picker as a create-flow step, pre-ticked; `League.catalog_key` and the code lock**
   (SETUP-01, SETUP-02). `TournamentCreateView` redirects to the picker with `?setup=1`,
   where rows are pre-ticked on an empty tournament. Adds the migration and a read-only
   `abbrev` for catalog leagues. Waits on D-SETUP-01-1, -01-2, -02-3. Size S.
6. **Setup checklist** (SETUP-03). The pure `checklist()` function with the steps in the
   table above, the dashboard panel, and the collapse behaviour. The collapse behaviour
   waits on D-SETUP-03-1; the filter waits on D-SETUP-03-2 (navigation); the rescue field
   and round scope waits on D-RES-12-2. **Ready now:** the function, the tournament-wide,
   soccer and rescue steps, and the panel without collapse. Size M.
7. **Template file + loader + "RCJ standard" applied on create** (SETUP-04, RES-05,
   SETUP-05). JSON loader with a schema test. Provisioning creates `RescueRankingConfig`
   from the template and `RescueDocumentConfig` with the deadline. The picker gains the
   rescue defaults fieldset. The ranking fallback in `rescue/ranking.py:97-98` matches.
   Waits on D-SETUP-04-1, -04-2, -05-1, -06-1 (Simulation values). Size M.
8. **RES-05 remainder.** Rename the mode label to "Mean of normalized best N + document
   review + technical challenge". Make the weights configurable per stage (default
   60/20/20, must add up to 100), replacing the hard-coded values in
   `rescue/ranking.py:164-174`. **Ready now.** Size M. Coordinate with
   [2026-10-14-rescue-competition-model-design.md](2026-10-14-rescue-competition-model-design.md) (`docs/spec-rescue-competition-model`) in case that PR takes the ranking form.
9. **Rubric templates** (template part of RDOC-01). "Load template" on the document and
   review config pages, from repo JSON. Waits on D-RDOC-01-2, and on D-RDOC-01-1 for
   whether it loads into one shared config. Size S–M. The export button and copy-to-leagues
   are in [2026-10-14-team-facing-features-design.md](2026-10-14-team-facing-features-design.md) (`docs/spec-team-facing-features`).
10. **Create-form markers and time zone** (SETUP-09). Required markers in
    `_form_field.html`, and #228's browser time-zone default. **Ready now.** Size S. The
    visibility part waits on D-SETUP-09-1 ([2026-10-14-public-tournament-site-design.md](2026-10-14-public-tournament-site-design.md) (`docs/spec-public-site`)).
11. **Team region** (SETUP-10). Add `Team.region`, the form picker with fallback, CSV
    import validation and a backfill. Waits on D-SETUP-10-1, and on PR #223 (or #188) for
    real data. Size M.
12. **Copy from a previous tournament** (SETUP-04, second step). Waits on D-SETUP-04-1 =
    C or D. Size M.

## Out of scope / handled elsewhere

- **SuperTeam as league vs stage** (D-RES-10-1, -10-2, -10-3), **rescue rounds and fields
  scope** (D-RES-12-2), **one field model** (D-RES-03-1), **bulk-add rounds** (RES-11,
  absorbs SETUP-08): [2026-10-14-rescue-competition-model-design.md](2026-10-14-rescue-competition-model-design.md) (`docs/spec-rescue-competition-model`).
- **Removing the Leagues page** (NAV-09), **"add another league" after creating one**
  (NAV-06, absorbs SETUP-07), **checklist filter** (D-SETUP-03-2), **per-user discipline
  filter**: [2026-10-14-navigation-tree-design.md](2026-10-14-navigation-tree-design.md) (`docs/spec-navigation-tree`).
- **Visibility in setup** (D-SETUP-09-1, PUB-11 "Go public" step): [2026-10-14-public-tournament-site-design.md](2026-10-14-public-tournament-site-design.md) (`docs/spec-public-site`).
- **Shared document config across rescue leagues** (D-RDOC-01-1), **export / copy
  rubrics**, **deadline time zone** (RDOC-02): [2026-10-14-team-facing-features-design.md](2026-10-14-team-facing-features-design.md) (`docs/spec-team-facing-features`).
- **Committee-member roles in the wizard** (1:42:46): [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`).
- **Multiple contact emails per team** (AUTH-09): [2026-10-14-accounts-cms-integration-design.md](2026-10-14-accounts-cms-integration-design.md) (`docs/spec-accounts-cms`). **Team import from the
  registration system** (#188) is not designed in any of these specs; its contact rows would
  be AUTH-09's `TeamContact`.
- GitHub issues and PRs:
  - #229 (abbrev pre-fill, settled by D-SETUP-02-1)
  - #228 (slug and time zone)
  - #222 / PR #223 (seed RCJ regions)
  - #188 (sync with rcj-slot-manager)
  - #200 (soccer-only fields on `Tournament`)
  - PR #231 (Venue → Field)
  - PR #212 (Jump-to resolver, relevant if dashes were allowed)
- Federation proposal (`docs/federation-proposal`, `2026-10-08-federation-design.md`
  §2 "Leagues — federated catalog" and §11 "Content module"): the longer-term home for a
  hub-owned league catalog and region templates. This spec's catalog keys and JSON
  templates are meant to move there later without a format change.
