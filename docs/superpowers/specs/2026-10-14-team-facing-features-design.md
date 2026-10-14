# Team-facing features: documents and reviews, surveys, cabinet, reservations and interviews

**Status:** proposed: open decisions (draft PR)
**Date:** 2026-10-14
**Source:** 2026-10-13 soccer + rescue walkthrough (decisions D-RDOC-01-1, D-RDOC-02-1, D-RDOC-03-1, D-RDOC-07-1, D-AUTH-07-2, D-RDOC-08-1, D-RDOC-09-1); issue drafts RDOC-01 to RDOC-10, AUTH-07 (reviewer sourcing), SOC-08 (soccer's interview needs). RDOC-06 absorbs AUTH-06.
**Related specs:** [`2026-09-30-league-scoped-access-navigation-design.md`](2026-09-30-league-scoped-access-navigation-design.md) (keeps document-reviewer grants as a narrower permission), [`2026-04-17-scopes-permissions-design.md`](2026-04-17-scopes-permissions-design.md), federation proposal on branch `docs/federation-proposal` (`docs/superpowers/specs/2026-10-08-federation-design.md`, §9 Volunteers)
**Depends on / blocks:** depends on [2026-10-14-tournament-setup-league-catalog-design.md](2026-10-14-tournament-setup-league-catalog-design.md) (`docs/spec-setup-catalog`; D-RDOC-01-2 rubric template storage, D-SETUP-05-1 shared deadline), [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`; reviewer permission, D-AUTH-07-1, ACCESS-04), [2026-10-14-accounts-cms-integration-design.md](2026-10-14-accounts-cms-integration-design.md) (`docs/spec-accounts-cms`; team portal sign-in D-AUTH-10-1, volunteers D-AUTH-11-*), [2026-10-14-rescue-competition-model-design.md](2026-10-14-rescue-competition-model-design.md) (`docs/spec-rescue-competition-model`; D-RES-13-2: doc review and interviews as stages). Feeds [2026-10-14-navigation-tree-design.md](2026-10-14-navigation-tree-design.md) (`docs/spec-navigation-tree`; NAV-14 places Surveys, Cabinet and Reservations per D-RDOC-08-1 and D-RDOC-09-1) and the interview design in #173.

Code pointers are `path:line` on `origin/main` 727d055.

## Summary

The Rescue CMS port (#219) brought document submission, document review, surveys, a file cabinet and reservations into the scoreboard. In the meeting the core flows worked ("in principle a lot of the functionality actually made it", 1:07:58). The gaps fall into three groups.

1. **Setup is per league and by hand.** Each of the five Rescue leagues has its own submission form, rubric, reviewers and assignments. The deadline's time zone and the meaning of "Max length" are unclear.
2. **The reviewer path has rough edges.** Reviewers can't find their queue, an overwrite happens without asking, and anyone who should review has to be added as a referee first.
3. **Some features sit in the wrong place.** Soccer wants surveys. The Cabinet and the team portal are labelled Rescue but are mostly sport-neutral already. Reservations hasn't been used since about 2021, and interview scheduling already has its own design track (#152, #173 to #180).

This spec settles seven decisions, lists the work that needs no decision (RDOC-04, RDOC-05, RDOC-06, and RDOC-07 except the dynamic team selection), and sets out where this spec sits relative to the interview design. **It does not design interview scheduling.**

## Decisions

| ID | Question | Options | Meeting leaning | Suggested default | Decided by | Unblocks |
|---|---|---|---|---|---|---|
| D-RDOC-01-1 | Share one document/review config across the Rescue leagues, or copy it per league? | A) shared · B) per-league copy from a template · C) shared base + overrides | Avoid configuring it "two or three times" (54:16) | **B** plus an "apply to other leagues" action | rescue (with D-SETUP-05-1) | RDOC-01 (copy part) |
| D-RDOC-02-1 | Document deadlines in the competition time zone or anywhere-on-Earth? | A) competition tz · B) AoE · C) toggle + default | Toggle, one speaker (54:09) | **C**, default competition tz | rescue | RDOC-02 |
| D-RDOC-03-1 | What does the league-level "Max length" mean? | A) per-answer default · B) total cap · C) both fields | Speakers assumed a total exists (54:48) | **C** | rescue | RDOC-03 |
| D-RDOC-07-1 | Which "dynamic per-league team selection" should come back? | A) league-grouped targeting · B) own-league `teamVote` · C) both | none (1:17:59 only describes the CMS) | **none**; needs the rescue people | rescue | RDOC-07 (dynamic part only) |
| D-AUTH-07-2 | Where do reviewers come from? | A) as now · B) add by email · C) from the volunteers' reviewer role | C in the long run (1:00:46) | **B** now, C as the target | rescue | AUTH-07 (add-reviewer part) |
| D-RDOC-08-1 | Surveys and Cabinet: Rescue-only or tournament-wide? (also D-NAV-14-2) | A) Rescue-only · B) global now + global team portal · C) global host side now, soccer access after AUTH-10 | Soccer wants it instead of a Google Form (1:15:33) | **B**, link-only portal for every team | soccer + rescue + maintainers | RDOC-08, RDOC-10 scope, NAV-14, where RDOC-07 is built |
| D-RDOC-09-1 | Reservations: remove, or move to a global feature? (also D-NAV-14-1) | A) remove, design interviews fresh · B) move to global · C) hide now, remove later | A: "Probably, yeah." (1:20:46) | **A** | rescue + maintainers (soccer to confirm) | RDOC-09, NAV-14 |

Every "suggested default" is a proposal by the spec author, to be accepted or rejected in review. None of them is decided.

### D-RDOC-01-1: Share one document/review config across the Rescue leagues, or copy it per league?

**Context.** David built the submission form and then the review rubric by hand for one league (51:52–59:14). The reactions:

> "I think we also need to standardize that, or have the template already created based on the rubrics, right?" (52:34)
>
> "ideally we would not have the document submission thing two or three times for the different leagues, right? That's the point." (54:16)

And at 59:08: "I never had to do this setup in the CMS, because with the rescue CMS it was copy-paste." The issue draft notes that nobody addressed whether the rubrics actually differ per sub-league.

Today everything is per league. Each card below has its own Config, Reviewers, Review config, Assignments and Status:

![before: the Documents hub with five separately configured Rescue leagues](../../design-review-2026-10/team-facing-features/rdoc-before-document-admin.png)

In the code:

- `rescue/documents.py:245`: `RescueDocumentConfig`, with `league = OneToOneField` (`:253`) holding `blocks`, `default_deadline` and `max_length`.
- `rescue/review.py:73,89`: `RescueReviewBlock` has a `league` FK. Its `client_key` is unique per league (`:104-107`).
- `rescue/documents.py:437`: `RescueDocumentReviewer(user, league)`. A reviewer who covers all five leagues needs five grants.
- `rescue/review.py:154-213`: `RescueReviewAssignment.clean` requires the reviewer's league to match the block's league.
- `rescue/review.py:1225` `compute_document_scores(league)` and `rescue/ranking.py:115` (`_document_scores(stage.league)`): scores are per league.
- `rescue/review.py:292` `sync_review_blocks(league, payload)` already writes a whole rubric tree from JSON. Copying a rubric to another league needs only this function.

Where the templates live (in the repo, uploaded, or edited in the app) is **D-RDOC-01-2, decided in [2026-10-14-tournament-setup-league-catalog-design.md](2026-10-14-tournament-setup-league-catalog-design.md) (`docs/spec-setup-catalog`)**. This decision is only about what happens after a template is loaded.

**Options.**

- **A) One shared config.** *Data:* several leagues point to one config row (OneToOne becomes FK, or a new group model). Review blocks hang off the group. Reviewer grants and assignments either move to the group or stay per league, and then `RescueReviewAssignment.clean` needs rework. *UI:* one Documents page for all Rescue leagues. *Migration:* existing rows must be merged or put in groups of one. Every `_require_rescue_league` call site changes. *Effort:* L. *Risk:* if one league's rubric must differ, the host has to "un-share" it.
- **B) Per-league copy from a template, plus "apply to other leagues".** *Data:* no schema change. *UI:* the submission config and review config pages each get "Apply to other leagues…", which opens a checklist of Rescue leagues (all pre-ticked). The action copies `blocks`, the settings and the rubric (through `sync_review_blocks`) into each chosen league. It warns, per league, if that league already has submissions or reviews. *Migration:* none. *Effort:* S–M. *Risk:* copies drift apart if the host edits one league later. Re-running the action fixes that.
- **C) Shared base plus per-league overrides.** *Data:* base config plus a per-league record of which blocks or questions were overridden. *UI:* the builder has to show what is inherited and what is overridden. *Migration:* as in A. *Effort:* L. It's also the hardest for a host to understand.

**Suggested default:** **B**. It needs no migration, keeps per-league scoring and reviewer grants as they are, and meets "not two or three times" with one click. If rescue confirms that the rubrics are always identical, A can still be built later on top of B. *(Proposal, not decided.)*

Decide together with **D-SETUP-05-1** (one rescue document deadline for all leagues?, in [2026-10-14-tournament-setup-league-catalog-design.md](2026-10-14-tournament-setup-league-catalog-design.md) (`docs/spec-setup-catalog`)). Under B, "one deadline" is just "apply to all leagues" for the deadline field, with no schema change.

**Outcome:** _pending_

### D-RDOC-02-1: Document deadlines in the competition time zone or anywhere-on-Earth?

**Context.** (53:26–54:09):

> "For these deadlines, would we want the competition time zone, or do we do this 'anywhere on Earth' thing, where you can submit as long as it is still February 1st anywhere on Earth?"
>
> "I would argue for a toggle switch to decide it."

Nobody objected, and nobody chose a default. Today the deadline is entered and shown in the tournament zone (note the "Time zone: Europe/Berlin" line under "Default deadline"):

![before: RL document config with deadline, max length and the builder](../../design-review-2026-10/team-facing-features/rdoc-before-document-config.png)

- `rescue/forms.py:75-90`: `localize_datetime_fields` parses and labels in the tournament zone. It's used for `default_deadline` (`:1001`) and the per-team `deadline` (`:1038`).
- `rescue/documents.py:310-319`: `effective_deadline` / `is_editable` compare the stored instant to `now()`. This doesn't change in any option.
- `templates/rescue/document_portal.html:16-18`: the team sees "Deadline: … (Europe/Berlin)".

**Options.**

- **A) Always the competition time zone** (today). *Effort:* none.
- **B) Always AoE (UTC−12).** *Data:* none. Instants are still stored, but the form parses in `Etc/GMT+12` (POSIX sign: this *is* UTC−12). *UI:* the portal shows "1 Feb 2027 23:59 AoE". *Migration:* existing deadlines keep their instant, but their displayed wall-clock time shifts. For example, 23:59 Berlin shows as 10:59 AoE. A host has to re-check them. *Effort:* S.
- **C) A toggle on the document config, with a default.** *Data:* `RescueDocumentConfig.deadline_mode` (`tournament` | `aoe`). Per-team overrides follow the config's mode. *UI:* a radio next to the deadline. In AoE mode the portal shows both, e.g. "1 Feb 2027 23:59 AoE (2 Feb 12:59 Europe/Berlin)". *Migration:* one `AddField` with a default. *Effort:* S.

**Suggested default:** **C, defaulting to the competition time zone**. The toggle is the only position anyone took. With today's behaviour as the default, existing configs don't move. If rescue says international deadlines are always AoE, flipping the default is a one-line change. *(Proposal.)* The same toggle for survey `opens_at`/`deadline` (`rescue/forms.py:1204`) was not discussed and is left out.

**Outcome:** _pending_

### D-RDOC-03-1: What does the league-level "Max length" mean?

**Context.** (54:32–55:13): "What does this 'max length' thing do?" / "It's character length, so teams don't put in too much." / "technically the max length for the total is also optional." / "our character length is 35,000 characters." The speakers took the settings field (the empty "Max length" box in the screenshot above) to be a cap on the total. It isn't:

- `rescue/documents.py:258`: `max_length` has no label or help text.
- `rescue/documents.py:867-868`: `max_len = question.get("max_length") or config.max_length`. It is a per-answer fallback and never applies to a sum. Answers are counted as visible text (`strip_tags`, `:855`).
- `templates/rescue/document_config.html:35`: the label is just "Max length".
- `templates/rescue/document_portal.html:65`: the team sees only `question.max_length`, never the fallback.

**Options.**

- **A) Per-answer default (today's meaning).** *Data:* add a `verbose_name`/`help_text` ("Default max length per answer"). *UI:* the portal shows the limit that applies to each answer. *Effort:* XS.
- **B) Total cap.** *Data:* the meaning of the existing field changes. Existing values were per-answer fallbacks, so reinterpreting them silently tightens or loosens limits. *UI:* a running total in the portal and a server-side check on save. *Effort:* S.
- **C) Both, as two fields.** *Data:* relabel `max_length` as in A, and add `max_total_length` (nullable). The server sums the visible length of all written answers on save. *UI:* each answer shows its limit, and a "12,345 / 35,000 characters" counter sits at the top of the form. *Migration:* one `AddField`. *Effort:* S.

**Suggested default:** **C**. Existing data keeps its meaning, and C adds the total cap the speakers expected to find. *(Proposal.)* The actual number is a fact to look up in the Rescue rules, not a design choice. 35,000 was mentioned without certainty (55:08). It goes into the templates ([2026-10-14-tournament-setup-league-catalog-design.md](2026-10-14-tournament-setup-league-catalog-design.md) (`docs/spec-setup-catalog`)).

**Outcome:** _pending_

### D-RDOC-07-1: Which "dynamic per-league team selection" should come back?

**Context.** Looking at the survey editor's league and team checkboxes (1:17:59):

> "what we used it for, for example, was that in each league you got a selection of teams that were from your league, and that was kind of dynamic. So you had a single configuration where you had a preloaded team selection field where you could activate teams. And I think this is a mix-up of that functionality with the simplicity of the new system."

The remark can be read two ways: targeting (which teams get the survey) or a `teamVote` question (which teams you can vote for, e.g. the community award, 1:15:04).

![before: survey editor; raw JSON, flat league and team checkboxes, small error line](../../design-review-2026-10/team-facing-features/rdoc-before-survey-invalid-json.png)

- `rescue/surveys.py:209-210, 246-273`: targeting is `leagues` + `teams`. Both empty means the whole tournament.
- `rescue/forms.py:1215-1219`: the builder lists every Rescue team in one flat checkbox list.
- `rescue/surveys.py:530-540`: `_teamvote_candidates` offers the teams of a **static** `teamvote_leagues` list (or every team).
- **Finding:** the module docstring (`rescue/surveys.py:46-52`) quotes the CMS source's own filter, `q.teamVote.league.includes(t.league)`. That is also a static league list. So an "own league" vote would be **new behaviour, not a port**. The "dynamic" part the speaker remembers may have been in the CMS's builder UI. This hasn't been checked against the CMS UI.

**Options.**

- **A) League-grouped targeting.** The builder groups teams under their league, with a per-league "select all". *Data:* none. *Effort:* S. Most of this is already in RDOC-07's ready-now list (select all, league grouping).
- **B) Own-league `teamVote`.** The `teamVote` question JSON gets `"teamvote_scope": "own_league"`, validated in `validate_questions_shape`. `_teamvote_candidates` then filters to `league_id = team.league_id`. One survey then serves every league. *Data:* JSON only, no migration. *Effort:* S.
- **C) Both.** *Effort:* S + S.

**Suggested default:** no suggestion; needs the rescue people to say what the CMS actually did. Because A's UI ships with the ready-now rework anyway, the real question is "do we also need B?".

**Outcome:** _pending_

### D-AUTH-07-2: Where do reviewers come from?

**Context.** To get a reviewer into the roster, David had to create a Referee with a login email first (57:47–1:03:03). The roster help text says "Every host/editor of this tournament and every referee with a linked login account is listed below", and the grant checkbox has no label:

![before: Reviewers screen; roster of members + linked referees, unlabelled checkbox](../../design-review-2026-10/team-facing-features/rdoc-before-reviewers.png)

> "we just hardcode some roles, and then you assign the roles to the volunteers, and then the volunteers are automatically added." (1:00:46)
>
> "Somehow there should be some sort of workflow that does not require you to find all the options in the right order." (1:03:19)

- `rescue/review.py:498-541`: `_roster` builds the pool from `TournamentMembership` and `Referee`s with a linked user, plus grants for anyone outside both pools.
- `rescue/review.py:424-428`: the docstring records an earlier request for this screen: "I dont want to enter email manually again", so there is no free-text grant.
- `rescue/review.py:655-670`: the assignment CSV import (`ReviewerEmail`, `BlockTitle`, `TeamName`) only matches reviewers who are already granted.
- #189: "Rescue roles may include document reviewer; reviewer-only volunteers provide pre-event review availability". The federation proposal (§9) lists "Rescue-CMS reviewer handoff" as a gap in the current volunteer manager.

Who appears in the roster (the creator and site/region admins) is **D-AUTH-07-1**, and what a reviewer may see is **D-ACCESS-00-3**. Both are in [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`).

**Options.**

- **A) As now** (members and linked referees), plus AUTH-07's UI fixes (label, ordered steps). *Data:* none. Non-members still take the detour through the Referees screen. *Effort:* XS.
- **B) Add by email on the Reviewers screen.** An "Add reviewer by email" field (one or several addresses) shows a preview ("2 new accounts, 1 existing"). On confirm it calls `_get_or_create_user` (`core/views/auth.py:48`), creates `RescueDocumentReviewer` rows, and can send a sign-in link (`_send_login_link`, `:65`). The checkbox roster stays for people already known, so the earlier "don't re-enter emails" request still holds. *Data:* none. *Effort:* S. *Risk:* a typo creates a stray user, which the preview step catches.
- **C) Volunteers with a "document reviewer" role are granted automatically.** *Depends on* volunteer records in the scoreboard (D-AUTH-11-1/2, [2026-10-14-accounts-cms-integration-design.md](2026-10-14-accounts-cms-integration-design.md) (`docs/spec-accounts-cms`)) and on how volunteer roles map to permissions (D-AUTH-02-2, [2026-10-14-accounts-cms-integration-design.md](2026-10-14-accounts-cms-integration-design.md) (`docs/spec-accounts-cms`)). *Data:* a league-scoped volunteer role that writes the reviewer grant (or its successor in the role registry of [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`)). *Effort:* M, and it can't start yet.

**Suggested default:** **B now, C as the target**. B removes the detour with no schema change. C can't start until volunteers exist in the scoreboard, and C writes the same grant B does, so B isn't wasted work. *(Proposal.)*

**Outcome:** _pending_

### D-RDOC-08-1: Surveys and Cabinet: Rescue-only or tournament-wide?

**Context.** (1:15:04–1:15:36):

> "We used it for something like the community award, where you can create a question thing."
>
> "We would probably like to use that for soccer, then. It probably beats our Google Form."
>
> "that's basically our questionnaire thing, which we also use for uploading the robot files for Sim and all that."

The Cabinet wasn't discussed as a scope question. It goes with the team portal (1:21:02–1:22:33), so it's included here. This also answers D-NAV-14-2 (where [2026-10-14-navigation-tree-design.md](2026-10-14-navigation-tree-design.md) (`docs/spec-navigation-tree`) places Surveys and Cabinet).

**Finding: most of the plumbing is already sport-neutral.** The Rescue-only gates are in a few host-side places:

| Piece | Sport-neutral today? | Pointer |
|---|---|---|
| `Survey` model | yes: FKs to `core.League`/`core.Team`. An untargeted survey already targets *every* tournament team, soccer included | `rescue/surveys.py:200-217, 246-256` |
| Survey builder choices | **no**: Rescue leagues and teams only | `rescue/forms.py:1211-1218` |
| Team portal token | yes: `RescueTeamProfile` is one-to-one with any `core.Team` | `rescue/models.py:56-80` |
| Portal access check | yes: token only, no league-type check | `rescue/portal.py:43-64` |
| Portal link in Mail | yes: `${portal_url}` resolves for any team | `core/mail_views.py:144-157` |
| Host "Open / Copy link" | **no**: only on Documents → Team access (Rescue teams) | `rescue/documents.py:766`, `templates/rescue/document_teams.html:74-75` |
| Cabinet browse | yes: lists all leagues and teams, soccer included | `rescue/cabinet.py:199-212` |
| URLs | **labelled Rescue**: `/t/<slug>/rescue/surveys/`, `/rescue/cabinet/`, `/rescue/team/<pk>/<token>/` | `rescue/urls.py:120, 125-152, 174-198` |

So a soccer team that gets a Mail with `${portal_url}` can already open a working portal today. It just can't be targeted by a survey on purpose.

**Options.**

- **A) Keep them Rescue-only.** Close the leaks: an untargeted survey targets Rescue teams only, and Cabinet browse shows Rescue leagues only. *Effort:* S. Soccer keeps its Google Form.
- **B) Global now, with a global team portal.** Move the routes to sport-neutral paths: `/t/<slug>/surveys/`, `/t/<slug>/cabinet/` and `/t/<slug>/team/<pk>/<token>/`, with redirects from the old paths so links already mailed keep working. Widen the builder choices to every league. Give every team an "Open portal / Copy link" action. Teams use the link only, as decided in the meeting ("It should work with just the link", 1:24:58). Email sign-in comes later and separately, under D-AUTH-10-1 ([2026-10-14-accounts-cms-integration-design.md](2026-10-14-accounts-cms-integration-design.md) (`docs/spec-accounts-cms`)). *Data:* none at first. The models stay in the `rescue` app with their table names. A later move to a neutral app is optional (`SeparateDatabaseAndState`, keeping `db_table`). *Effort:* M.
- **C) Host side global now; soccer teams get access after the AUTH-10 portal.** The same host-side changes as B, but no portal links for soccer until [2026-10-14-accounts-cms-integration-design.md](2026-10-14-accounts-cms-integration-design.md) (`docs/spec-accounts-cms`) lands. *Effort:* M. Soccer can't use it until then.

The portal would look the same for every team. The Document card already hides itself when the league has no enabled config (`templates/rescue/_portal_document_card.html:1`):

![mockup: team portal with Documents, Surveys, Cabinet (and a schedule card that depends on D-PUB-06-1)](../../design-review-2026-10/team-facing-features/pub-after-portal.png)

(The mockup comes from [2026-10-14-public-tournament-site-design.md](2026-10-14-public-tournament-site-design.md) (`docs/spec-public-site`). Its "Your schedule" card depends on D-PUB-06-1 there, not on this decision.)

**Suggested default:** **B**. Link-only access is what Rescue teams use today, and the meeting kept it. Most of the plumbing is already neutral, and waiting for sign-in (C) gains nothing, because sign-in can be added later without changing anything here. *(Proposal; needs soccer, rescue and maintainers together.)*

**Outcome:** _pending_

### D-RDOC-09-1: Reservations: remove, or move to a global feature?

**Context.** (1:19:04–1:20:52):

> "this Reservations thing?" / "We never used that. I think that was for the rooms, to manage interviews."
>
> "So I would say let's maybe not remove it, but move it out of the rescue section into a global thing." (1:19:42)
>
> "It's a functionality that we haven't used at all in the last few years." / "Okay, so we remove it, and then come up with something new for the actual interview scheduling." / "Probably, yeah." (1:20:46)

Reservations is a team **self-booking** feature: capacity-limited time slots that teams pick from their portal (`rescue/reservations.py:1-10`).

- Code footprint: `rescue/reservations.py` (617 lines), `rescue/tests/test_reservations.py` (628), five `templates/rescue/reservation_*.html` files plus `_portal_reservation_card.html` and `rescue/templatetags/reservation_tags.py` (about 380 lines). Also six routes (`rescue/urls.py:199-228`), the landing card (`templates/rescue/landing.html:33-37`), the portal include (`templates/rescue/portal_home.html:23`), the model re-export (`rescue/models.py:380-387`) and the tables in `rescue/migrations/0001_initial.py`.
- Data: the CMS importer never imports reservations (`rescue/management/commands/import_cms.py`, `_SKIPPED_COLLECTIONS["reservations"]`). The only rows that could exist are ones created in the scoreboard since #219 merged.

**How this relates to the interview design.** Interview scheduling is designed in #173 (app placement, room model, slot vs. appointment shape, interviewer entity, relationship to `Stage`) and built in #174 to #180. Its model is OC-assigned slots with an auto-scheduler (#177), constraints (#176) and drift repair (#180), which is a different shape from team self-booking.

**Options.**

- **A) Remove it now, and design interviews fresh in #173.** Delete the models (with a `DeleteModel` migration), views, URLs, templates, cards, template tag and tests. Record "teams self-book a slot" on #173 as a requirement to accept or reject. *Effort:* S. First check production for rows.
- **B) Move it to a global feature.** Relocate it out of `rescue/` and widen its choices (`rescue/reservations.py:286-293`). *Effort:* M. It would pre-empt #173's decisions 1, 2 and 4 with a 2021 design the meeting said nobody uses, and two interview mechanisms would exist side by side.
- **C) Hide it now, remove it when #174/#175 land.** Remove the landing and portal cards and keep the code. *Effort:* XS now, S later. About 1,600 lines would have to keep passing tests through the portal move (D-RDOC-08-1).

**Suggested default:** **A**. It matches the leaning, there's no CMS data to keep, and #173 is already the agreed home for interview scheduling. C is the fallback if soccer wants to look at it first. *(Proposal; soccer to confirm, because the replacement is shared, SOC-08.)*

**Outcome:** _pending_

## Already decided in the meeting

Not up for re-discussion in this PR:

- **Confirm before overwriting a submitted review** (RDOC-04): "Should hitting the Submit Review button trigger a double confirmation…?" / "Yeah, makes sense, I think." (1:07:12–1:07:49)
- **"My Reviews" next to "My Matches"** (RDOC-06, absorbs AUTH-06): "It should probably just have a My Reviews section next to the My Matches section, right?" / "Definitely." (1:05:57)
- **The survey editor gets a rework** (RDOC-07): "I think this screen definitely needs a rework as well." (1:18:36) / "So the survey editor is on the to-do list as well." (1:18:57)
- **Errors must be visible at the top of the page**: "All of the error messages should at least show up red at the top" (1:16:48). The shared error summary is NAV-05 in [2026-10-14-navigation-tree-design.md](2026-10-14-navigation-tree-design.md) (`docs/spec-navigation-tree`).
- **The team portal link keeps working as access**: "It should work with just the link." (1:24:58). Sign-in on top of it is D-AUTH-10-1 in [2026-10-14-accounts-cms-integration-design.md](2026-10-14-accounts-cms-integration-design.md) (`docs/spec-accounts-cms`).
- **The rich-text editor for document answers is accepted** (demoed at 55:59, no gap raised). The module docstrings `rescue/documents.py:33-36` and `rescue/surveys.py:28-30` still say rich text was dropped, which is now stale for documents.
- **The rescue document deadline is about three weeks before the event and is set during setup** (17:11–17:35). That's SETUP-05 in [2026-10-14-tournament-setup-league-catalog-design.md](2026-10-14-tournament-setup-league-catalog-design.md) (`docs/spec-setup-catalog`).

## Proposed design

This assumes the suggested defaults. Inline markers show where a part depends on a decision.

### 1. Document submission and review setup (RDOC-01, RDOC-02, RDOC-03)

**Data model** (all on `RescueDocumentConfig`, `rescue/documents.py:245`):

```python
class RescueDocumentConfig(models.Model):
    # existing: tournament, league (OneToOne), enabled, default_deadline, blocks
    max_length = models.PositiveIntegerField(
        null=True, blank=True,
        verbose_name="Default max length per answer (characters)",
        help_text="Used for written answers that have no limit of their own.",
    )                                                          # relabel (D-RDOC-03-1 = A or C)
    max_total_length = models.PositiveIntegerField(
        null=True, blank=True,
        verbose_name="Max total length (characters, all written answers)",
    )                                                          # new (if D-RDOC-03-1 = B or C)
    class DeadlineMode(models.TextChoices):
        TOURNAMENT = "tournament", "Competition time zone"
        AOE = "aoe", "Anywhere on Earth (UTC−12)"
    deadline_mode = models.CharField(
        max_length=16, choices=DeadlineMode.choices, default=DeadlineMode.TOURNAMENT,
    )                                                          # new (if D-RDOC-02-1 = C)
```

No change to the review models (if D-RDOC-01-1 = B).

**Deadline handling** (if D-RDOC-02-1 = C). `localize_datetime_fields` (`rescue/forms.py:75`) gets an optional `tz` argument. The config form and the per-team document form pass `ZoneInfo("Etc/GMT+12")` when the config is in AoE mode. When a host switches the mode, the form re-saves the deadline in the new zone, so the wall-clock date stays as typed. Per-team overrides are converted in the same transaction. The portal (`templates/rescue/document_portal.html:16-18`) shows "… AoE (… Europe/Berlin)" in AoE mode. If D-SETUP-05-1 = A ([2026-10-14-tournament-setup-league-catalog-design.md](2026-10-14-tournament-setup-league-catalog-design.md) (`docs/spec-setup-catalog`)), the first deadline is written to every Rescue league by the setup league step there; later changes to the deadline and its mode reach all leagues through the copy action below.

**Length limits** (if D-RDOC-03-1 = C). Per answer: `question.max_length or config.max_length`, as today (`rescue/documents.py:868`). The portal placeholder shows that effective value, not just `question.max_length` (`templates/rescue/document_portal.html:65`). Total: after the per-answer loop, sum the visible length of every `input` answer and reject the save with a form-level error naming the total. A small JS counter shows "n / limit" at the top of the form. The server check is the one that counts.

**Templates, copying and export** (RDOC-01):

- **Export** (ready now): "Download JSON" on both builders. It returns the same JSON that "Edit as JSON" shows (`static/js/rescue_document_builder.js:263-306`, `static/js/rescue_review_builder.js`), so next year's template can come from this year's config.
- **Load template** (needs D-RDOC-01-2, [2026-10-14-tournament-setup-league-catalog-design.md](2026-10-14-tournament-setup-league-catalog-design.md) (`docs/spec-setup-catalog`); built as item 8 of that spec's implementation plan): "Load template…" on both builders reads from wherever that spec stores rubric templates. It fills the builder without saving, so the host reviews it and then saves.
- **Apply to other leagues** (if D-RDOC-01-1 = B): on both config pages. A checklist of the tournament's other Rescue leagues, all pre-ticked. Each row says "no submissions yet" or "⚠ 3 submissions / 2 reviews: questions removed by this copy lose their answers". The action copies `blocks`, `max_length`, `max_total_length` and `deadline_mode` (and `default_deadline` if ticked) for submissions. For the rubric it runs `sync_review_blocks(target, payload)` (`rescue/review.py:292`). An optional tick "also grant the same reviewers" copies `RescueDocumentReviewer` rows (assignments are not copied, because blocks map by `client_key` but team-scoped rows don't carry over).

### 2. The reviewer path (RDOC-04, RDOC-05, RDOC-06, AUTH-07)

![before: after "Submit review", a green flash plus a red-looking overwrite notice](../../design-review-2026-10/team-facing-features/rdoc-before-review-submitted-messages.png)

**Review form** (`templates/rescue/document_review_form.html`), ready now:

- RDOC-04: when `review.submitted_at` is set, the "Submit review" button asks for confirmation ("You already submitted this review on 2026-10-14 12:28. Overwrite your scores?") using the repo's existing inline `confirm()` pattern (e.g. `templates/rescue/rounds.html:39`), attached to that button only. "Save draft" and a first submission never prompt. The "submitted on …" line also appears next to the buttons (`:115-118`).
- RDOC-05: the overwrite notice (`:19`) uses neutral styling instead of `alert-info`, which in this theme looks like `alert-danger` (`static/css/rcj-theme.css:553-556`). Changing `.alert-info` theme-wide is NAV's call. Each score input shows its range next to the box ("1–6", "0–42", taken from `scale_least`/`scale_most`, `:99-106`).

**"My reviews"** (RDOC-06), ready now:

![before: the reviewer's sidebar has "My matches" and no reviews entry](../../design-review-2026-10/team-facing-features/access-before-reviewer-sidebar.png)

- URL: `/t/<slug>/rescue/my-reviews/`, name `rescue:my_reviews` (it moves with the other routes if D-RDOC-08-1 also neutralizes review routes. It doesn't need to, because review stays Rescue-only unless D-RES-13-2 = D, [2026-10-14-rescue-competition-model-design.md](2026-10-14-rescue-competition-model-design.md) (`docs/spec-rescue-competition-model`)).
- View: for every league where the user holds a `RescueDocumentReviewer` grant, it lists the teams they have to review (from `_assigned_block_ids`, `rescue/review.py:931`). Each row shows a state (not started / draft / submitted) and a "Review" link to the existing form. It's the per-league queues (`rescue/review.py:979`) merged into one table, grouped by league.
- Access: the same reviewer-aware visibility as `_ReviewerOrHostRequiredMixin._is_visible` (`rescue/review.py:904`), so the page works by direct link even on a private tournament. On a private tournament the *dashboard* still 404s for a reviewer without a membership. That's D-ACCESS-03-1 ([2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`)), not this spec.
- Sidebar: `nav_my_reviews_url` is set when the user has any grant in the tournament, and rendered next to "My matches" (`templates/_sidebar.html:43-46`). Suggestion: compute it in a small `rescue` context processor rather than adding another per-league import to `core/context_processors.py:88-96`. The final placement in the tree is decided in [2026-10-14-navigation-tree-design.md](2026-10-14-navigation-tree-design.md) (`docs/spec-navigation-tree`).
- Entry points: a "Review documents" link per league on the Rescue landing and league pages for reviewers. Host-only cards are hidden for non-hosts, under the general rule "links follow capabilities" (ACCESS-04, [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`)). The unassigned-reviewer message (`templates/rescue/document_review_queue.html:28-31`) says "ask a host to assign you" and no longer links a host-only page.

**Reviewer setup** (AUTH-07):

- Ready now: the grant column gets a header ("Reviewer") and each checkbox gets an `aria-label` with the email (`templates/rescue/document_reviewers.html:36,42`). The four sibling screens become numbered steps (1 Rubric → 2 Reviewers → 3 Assignments → 4 Status), each with a done marker and a "next" link (`:14-19`).
- If D-AUTH-07-2 = B: an "Add reviewers by email" box above the roster, with preview then confirm, as described under Options. The assignment CSV import's error "no granted reviewer with email …" (`rescue/review.py:670`) links to that box.
- The roster help text matches whoever is actually listed, per D-AUTH-07-1 ([2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`)).

### 3. Surveys, cabinet and the team portal (RDOC-07, RDOC-08, RDOC-10)

**Survey builder** (RDOC-07, ready now apart from the dynamic selection):

- A visual question builder with an "Edit as JSON" toggle, reusing the document builder's pattern (`static/js/rescue_document_builder.js`). It covers the six question types (`rescue/surveys.py:92-94`). A `file` question is the Sim robot-file upload.
- Client-side JSON validation before submit, plus the shared error summary at the top (NAV-05). Until NAV-05 lands, a local summary partial is used.
- Help text: "Allow re-edit: teams can change their answers after submitting", and "No leagues or teams selected = every team in the tournament" (`rescue/forms.py:1181-1190`).
- Teams are grouped under their league, with "select all / clear" per league and overall. This covers most of D-RDOC-07-1 option A.
- If D-RDOC-07-1 = B or C: the `teamVote` question editor gets a "Candidates: teams in the answering team's own league / these leagues / everyone" choice.

**Tournament-wide surveys, cabinet and portal** (if D-RDOC-08-1 = B):

| Today | Proposed | Notes |
|---|---|---|
| `/t/<slug>/rescue/surveys/…` | `/t/<slug>/surveys/…` | old paths redirect |
| `/t/<slug>/rescue/cabinet/…` | `/t/<slug>/cabinet/…` | old paths redirect |
| `/t/<slug>/rescue/team/<pk>/<token>/…` | `/t/<slug>/team/<pk>/<token>/…` | old paths redirect forever, since links have been mailed |
| Survey builder: Rescue leagues/teams | every league/team of the tournament | `rescue/forms.py:1211-1218` |
| "Open / Copy portal link": Documents → Team access only | also on the Teams page (every team) and on each cabinet team folder | RDOC-10 |
| Templates `rescue/portal_home.html`, `_portal_*_card.html` | moved to a sport-neutral template folder | Document card still self-hides for leagues without a config |

The models stay where they are for now (`rescue.Survey`, `rescue.CabinetFile`, `rescue.RescueTeamProfile`). Renaming `RescueTeamProfile` and moving the models to a neutral app is an optional follow-up. The Cabinet's "league files are visible to every team in the tournament" quirk (`rescue/cabinet.py:364-376`, kept from the CMS on purpose) then applies to soccer teams too. That should be confirmed in review rather than discovered later.

If D-RDOC-08-1 = A, only the RDOC-10 portal-link actions and the RDOC-07 rework happen, and the two leaks (untargeted survey, Cabinet browse) are narrowed to Rescue.

**Cabinet** (RDOC-10), ready now: team folders and the league folder's team list get "Open team portal" and "Copy portal link" (`templates/rescue/cabinet_folder.html`, `cabinet_browse.html:32`), reusing `team_portal_url` (`rescue/portal.py:26`).

### 4. Reservations and interview scheduling (RDOC-09, SOC-08)

If D-RDOC-09-1 = A: remove Reservations in one PR (see the footprint above), including the portal card include and the landing card. Before merging, check production for `RescueReservation` rows.

**What this spec does and doesn't do for interviews.** #173 decides app placement, rooms, slot shape, interviewers and the relationship to `Stage`. #174 to #180 build it. This spec only:

1. clears the old mechanism out of the way (D-RDOC-09-1);
2. provides a sport-neutral team portal (D-RDOC-08-1 = B). #178 asks for the per-team interview view to be "folded into the existing team-facing pages rather than a new destination", and the portal is that page (compare the "Your schedule" card in the mockup above, owned by [2026-10-14-public-tournament-site-design.md](2026-10-14-public-tournament-site-design.md) (`docs/spec-public-site`));
3. lists the meeting's points for #173, to post as a comment there (SOC-08 and RDOC-09):
   - Soccer schedules interviews today as fake matches on fake fields in CatiGoal: "we end up adding the interview rooms as fields that we schedule matches on that are interviews, which is a bit clunky, but it does work" (51:19–51:34). Interviews must appear next to matches on public and per-team screens.
   - One mechanism for all leagues. The old reservation model was Rescue-only (`rescue/reservations.py:286-293`).
   - #173 decision 2 (reuse `core.Venue` for rooms?): with PR #231 (Venue → Field rename) open, reusing it brings back the "interview room = field" confusion soccer has today.
   - Team self-booking existed (Reservations, last used around 2021) and was dropped. #173 should state whether teams ever pick their own slot.
   - The CatiGoal importer skips `Interview*` stages (`soccer/catigoal/stages.py:8, 29-30`). #173 already lists mapping them as a follow-up.

Whether interviews and document review are *scored* stages is D-RES-13-2 ([2026-10-14-rescue-competition-model-design.md](2026-10-14-rescue-competition-model-design.md) (`docs/spec-rescue-competition-model`)). If its outcome is D ("reuse rescue doc review for soccer"), the document review part of this spec has to lift the Rescue-only gate (`rescue/documents.py:100-110`). That would be a follow-up decision here.

## Implementation plan

Ordered so that the items needing no decision go first. "Ready now" means no open decision blocks it.

| # | PR | Issues | Waits on | Size |
|---|---|---|---|---|
| 1 | Review form: overwrite confirmation, neutral notice, score ranges | RDOC-04, RDOC-05 | **ready now** | S |
| 2 | "My reviews" page and sidebar entry, reviewer links on the Rescue landing and league pages, unassigned message | RDOC-06 (absorbs AUTH-06) | **ready now** (card hiding follows ACCESS-04, [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`); tree placement follows [2026-10-14-navigation-tree-design.md](2026-10-14-navigation-tree-design.md) (`docs/spec-navigation-tree`)) | S–M |
| 3 | Reviewer setup: labelled grant column, numbered steps with done markers | AUTH-07 (UI part) | **ready now** | S |
| 4 | Survey builder rework: visual builder, JSON validation, error summary, help texts, league-grouped select all | RDOC-07 (all but the dynamic selection) | **ready now** (uses NAV-05's partial if merged) | M |
| 5 | Cabinet: "Open / Copy portal link" on team folders | RDOC-10 | **ready now** | S |
| 6 | Document config: "Download JSON" export on both builders | RDOC-01 (export) | **ready now** | S |
| 7 | Remove Reservations (models, migration, views, URLs, templates, cards, tests) | RDOC-09 | D-RDOC-09-1 (+ soccer confirmation, check production rows) | S |
| 8 | Max length: relabel, show the effective limit to teams, optional total cap with counter | RDOC-03 | D-RDOC-03-1 (+ rules lookup for the number) | S |
| 9 | Deadline mode toggle (config + per-team + portal display) | RDOC-02 | D-RDOC-02-1 | S |
| 10 | Add reviewers by email (preview → confirm, optional sign-in link) | AUTH-07 (add-reviewer part) | D-AUTH-07-2 (= B); roster membership is D-AUTH-07-1, [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`) | S |
| 11 | "Apply to other leagues" for the submission config and rubric ("Load template" is item 8 in [2026-10-14-tournament-setup-league-catalog-design.md](2026-10-14-tournament-setup-league-catalog-design.md) (`docs/spec-setup-catalog`)) | RDOC-01 | D-RDOC-01-1, D-SETUP-05-1 ([2026-10-14-tournament-setup-league-catalog-design.md](2026-10-14-tournament-setup-league-catalog-design.md) (`docs/spec-setup-catalog`)) | M |
| 12 | Tournament-wide surveys, cabinet and team portal: neutral routes + redirects, every team targetable, portal links for every team | RDOC-08, RDOC-10 (scope) | D-RDOC-08-1; navigation placement D-NAV-14-2 follows it ([2026-10-14-navigation-tree-design.md](2026-10-14-navigation-tree-design.md) (`docs/spec-navigation-tree`)) | M |
| 13 | Own-league `teamVote` candidates | RDOC-07 (dynamic part) | D-RDOC-07-1 (= B or C) | S |
| 14 | Volunteer "document reviewer" role grants review rights | AUTH-07 (option C) | D-AUTH-07-2 (= C), D-AUTH-11-1/2 and D-AUTH-02-2 ([2026-10-14-accounts-cms-integration-design.md](2026-10-14-accounts-cms-integration-design.md) (`docs/spec-accounts-cms`)) | M |

Not a code PR: post the SOC-08 and RDOC-09 points from §4 as a comment on #173 once D-RDOC-09-1 is recorded.

Order notes: PR 4 (survey rework) doesn't wait for D-RDOC-08-1. Under option B the models and code stay in `rescue/` and only routes and templates move (PR 12), so the rework moves with them. PR 7 should land before PR 12 so the portal move doesn't have to carry the reservation card.

## Out of scope / handled elsewhere

- **[2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`):** reviewer permission in the role model and capability registry; D-AUTH-07-1 (creator and admins in the roster); D-ACCESS-00-3 (what reviewers see); D-ACCESS-03-1 (how reviewers without a membership see a private tournament); ACCESS-04 (links follow capabilities).
- **[2026-10-14-navigation-tree-design.md](2026-10-14-navigation-tree-design.md) (`docs/spec-navigation-tree`):** NAV-14 (where Documents, Surveys, Cabinet and Reservations sit once the Rescue hub is retired; D-NAV-14-1 and D-NAV-14-2 follow this spec); NAV-05 (error summary partial); the theme-wide `.alert-info` colour.
- **[2026-10-14-public-tournament-site-design.md](2026-10-14-public-tournament-site-design.md) (`docs/spec-public-site`):** D-PUB-08-1 (what the per-team document "public" checkbox should do; `RescueTeamDocument.public` is stored but never read, `rescue/documents.py:296`); D-PUB-06-1 (per-team schedule page or portal card); the public interview schedule (#178).
- **[2026-10-14-tournament-setup-league-catalog-design.md](2026-10-14-tournament-setup-league-catalog-design.md) (`docs/spec-setup-catalog`):** D-RDOC-01-2 (where rubric templates live); D-SETUP-05-1 (one rescue deadline); SETUP-05 (deadline set during setup, pre-filled three weeks before); D-SETUP-04-2 (template storage).
- **[2026-10-14-rescue-competition-model-design.md](2026-10-14-rescue-competition-model-design.md) (`docs/spec-rescue-competition-model`):** D-RES-13-2 (document review and interviews as stages, both sports).
- **[2026-10-14-accounts-cms-integration-design.md](2026-10-14-accounts-cms-integration-design.md) (`docs/spec-accounts-cms`):** D-AUTH-10-1 (team portal sign-in on top of the link); AUTH-09 (several emails per team); D-AUTH-11-1/2 and AUTH-12 (volunteers and SSO), which option C of D-AUTH-07-2 needs.
- **GitHub:** #152 (interview schedules, tracking); #173 (interview design spec); #174 to #180 (interview models, manual UI, constraints, auto-scheduler, public views, notifications, drift); #189 (volunteer manager, reviewer role); #206 (mentor view across teams; needs the same team ↔ person mapping as portal sign-in); #219 (merged Rescue CMS port, the source of all features here); #231 (Venue → Field rename, relevant to #173 decision 2).
- **Not covered:** importing CMS documents, reviews or surveys (`rescue/management/commands/import_cms.py` skips them on purpose); the stale "plain text" docstrings (a one-line cleanup, not a design question).
