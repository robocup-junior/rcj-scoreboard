# Interviews: rubric scoring by interviewers (design)

Status: approved approach B (2026-11-18). The user asked for no design review before building and will check the result. Calls marked *(my call)* were made without the user.

## Intent
- Teams in soccer and rescue are interviewed. Interviewers score each team on a rubric and add comments. The committee and hosts read the comments, and the scores feed each sport's Ranking page.
- Today the soccer interview score is typed in by hand on the Ranking page, and rescue has no interview part at all.
- Interviews behave like documents (#536), minus the team hand-in: templates with a rubric, switched on per league, scored by role holders, comments for organizers.
- Tracking issue: #550 (redesign on top of team events). Scheduling is out of scope here (see Non-goals).

## Goals
1. **Interview templates.** A tournament library of interview templates (name, rubric, default settings), copied from a site library, as with document templates.
2. **Interview per league.** A league gets an interview from a template. The rubric is copied and can be edited per league, like a document.
3. **Settings per interview:**
   - interviewers per team (default 2)
   - interview length in minutes (default 15)
   - teams per interview (1 to 4; with 2 or more, the teams talk to each other and each team is still scored on its own)
   - whether one interview may mix leagues of the same sport
   - buffer before a match or run, and buffer after the interview before the team's next match or run (minutes)
   - whether the interview counts toward the ranking

   Length, teams per interview, mixing and buffers are stored and shown for now. Scheduling uses them later.
4. **Interviewer role per sport:** `soccer.interviewer` and `rescue.interviewer`, holding the new `Cap.INTERVIEW_SCORE`.
5. **Assigning interviewers.** The organizer assigns interviewers to teams. "Assign" spreads the sport's interviewers so each team gets *interviewers per team*, using the documents `auto_assign.plan()`. Single assignments can be added and removed by hand.
6. **My interviews.** A sidebar entry for interviewers lists their assigned teams per interview, each with its state (not started, in progress, submitted). It links to the score form.
7. **Score form.** The rubric pane of the document review form: scores per question, a comment per block and an overall comment, autosave, submit, and declaring a conflict of interest. Comments are visible only to organizers.
8. **Organizer view.** Per team, every interviewer's scores and comments, plus reopening a submitted score and clearing a declared conflict. Visible to committee and hosts (`Cap.INTERVIEWS_CONFIGURE`). Site admins and region admins hold every cap.
9. **Ranking:**
   - **Soccer:** the Overall "interview" part is computed from the interview score, scaled to the part's maximum. A hand-entered value still overrides it, and clearing the cell returns to the computed value.
   - **Rescue:** Overall gains an "Interviews" part next to Documents, default 0%. It appears only when an interview counts in that league.
   - **Both:** an **Interviews** tab on the Ranking page shows the per-team interview result.
10. **Setup copy, to-do and demo:**
    - "Copy from a previous tournament" copies templates and league interviews (rubric and settings), never assignments or scores.
    - To-do items: no rubric, no interviewers, teams without enough interviewers.
    - A `seed_interviews_demo` command.

## Non-goals
- No scheduling: no time slots, no interview groups, no calendar entries, no clash checks against matches or runs. That comes later together with the calendar and a unified run design (#550, #176–#180).
- Nothing faces teams: no portal tab, no team notification, nothing public.
- No mail or notifications to interviewers.
- No OnStage *(my call: OnStage has no Ranking page; its role can be added later in one line)*.

## Anti-goals
- The documents app must not grow "except interviews" branches.
- Interview scores and comments must never be copied into a new tournament, shown publicly, or shown to teams.

## Approaches
- **A. Inside documents** (a hand-in type "interview" with an empty submission per team). Rejected: documents assumes hand-ins everywhere (deadline, late, missing, portal, resubmission mail).
- **B. Own `interviews` app that imports the documents rubric** (chosen). It mirrors the submission-bound parts and imports the generic parts.
- **C. Pull out a shared rubric core first.** Rejected for now: it means a large refactor of the documents app merged on 2026-11-17.

## Design

### Models (`interviews/models.py`, one `0001_initial` migration)
- **`InterviewTemplate`**
  - `tournament` (null for the site library); `source` (FK to self, the site template it was copied from, `SET_NULL`)
  - `audience` ("" or a league type); `name`; `description`
  - `rubric` (JSON in the `sync_review_blocks` payload shape)
  - the setting defaults listed under `Interview`
  - It mirrors `documents.DocumentType`.
- **`Interview`**: several per league since Round 2 (a `ForeignKey`, names unique per league in any case); Round 1 had one per league.
  - `league` (FK); `template` (FK, `SET_NULL`); `name`; `description`
  - `interviewers_per_team` (1–10, default 2)
  - `duration_minutes` (default 15)
  - `teams_per_interview` (1–4, default 1)
  - `mix_leagues` (bool)
  - `buffer_before_minutes` and `buffer_after_minutes` (default 0)
  - `counts_toward_ranking` (default True)
- **`InterviewBlock`** and **`InterviewQuestion`**: the same fields, ordering, client-key uniqueness and `related_name="questions"` as `ReviewBlock`/`ReviewQuestion`. The FK is `interview` with `related_name="review_blocks"`, so the duck-typed documents helpers (`rubric_seed`, `_rubric_questions`, `document_max_points`) work unchanged.
- **`InterviewAssignment`**: `interview`, `team`, `interviewer` (User), and `conflict_confirmed`. Unique on (interview, team, interviewer). The team must be in the interview's league.
- **`InterviewScore`**: `interview`, `team`, `interviewer`, `scores` JSON, `comments` JSON (`{block id: text, "overall": text}`), `submitted_at`, `conflict_declared_at`, `conflict_reason`, `reopened_at`, `reopen_requested_at`, `updated_at`. Unique on (interview, team, interviewer).
  - A score **counts** when it is submitted, has no declared conflict, and its assignment still exists.
- **Audit:** all models are audit-registered, with tournament paths. Site-library templates are unscoped. Every model gets an activity tag (`core/activity_tags.py`).

### Roles and caps (`core/roles.py`)
- `Cap.INTERVIEWS_CONFIGURE = "interviews.configure"`: hub, editors, assignments, organizer views, reopen.
- `Cap.INTERVIEW_SCORE = "interviews.score"`: My interviews and the score form.
- Committees receive both automatically through the per-sport "all caps" sets.
- Roles: `rescue.interviewer` and `soccer.interviewer`, labelled "Interviewer", holding `{INTERVIEW_SCORE}`, with no per-league rows *(my call, following the inspector role)*. They are in the committee-grantable set (`core/default_roles.py`, as for inspector and reviewer).
- An interviewer sees only the teams assigned to them, in leagues of the sports they hold the role for.

### Reuse from documents
- **Imported as-is:**
  - `validate_review_blocks_payload`, `PostedRubric`, `rubric_seed`, `points_line`
  - `rubric_signature`, `level_ranges`, `allowed_scores`, `question_top`, `payload_max_points`, `check_weights`
  - `save_editor`, `settings_of`, `parse_amount`
  - `auto_assign.plan` / `Candidate`
  - `conflicts.conflict_reasons` / `active_rules` (interviews share the tournament's conflict switches with documents *(my call)*)
  - `review_todo.next_unfinished` / `neighbours`, `ReviewRejected`, `COMMENT_MAX_LENGTH`
  - the `document_tags` filters
  - the `_review_builder.html` partial and `builder_common.js`, `review_builder.js`, `review_form.js`, `review_layout.js`, `autosave.js`, `dialogs.js`
- **Small refactors in documents, behaviour unchanged, covered by the existing documents tests:**
  - `sync_rubric(owner, block_model, question_model, owner_field)` becomes the generic core of `sync_review_blocks`.
  - `save_review_item` checks comment keys against `allowed_block_ids`, with no `config` lookup.
  - `missing_required(review, rows)` is split out of `submit_review`.
  - `_question_average` is renamed to public `question_average`; the old name is not kept.
  - The scores pane of `review_form.html` moves to the partial `documents/_review_scores.html`, which takes `save_url` and `submit_url`.

### Pages (namespace `interviews`, under `t/<slug>/interviews/`, sport in `?sport=` as in inspection)

| Page | Who | What |
|---|---|---|
| Hub, tab **Interviews** | `INTERVIEWS_CONFIGURE` | A card per league: the interview (or "Add interview" from a template), a settings summary, and progress (submitted / expected scores). |
| Tab **Interviewers** | same | Per league: teams × assigned interviewers, an "Assign" button (auto-spread), manual add and remove, and a conflict warning with confirm. |
| Tab **Status** | same | Teams × interviewers: score state and total, and a link to the team page. |
| Tab **Templates** | same | The tournament template list, plus copy and update from the site library. |
| Interview editor | same | Tabs General (name, description, settings) and Rubric (`_review_builder.html`). |
| Template editor | same | The same editor for a template. |
| Team page | same | Every interviewer's scores and comments for one team, plus reopen and clear conflict. |
| Site library | site admin | Site templates: list, create, edit, delete, as `inspection:library`. |
| **My interviews** | `INTERVIEW_SCORE` | Cards per interview, one row per assigned team with state and total. |
| Score form | the assigned interviewer | The rubric pane with save, submit, declare conflict, ask to reopen, and previous/next. |

- **Filters and tables** follow `docs/DESIGN.md`: the saved league filter per sport, PickList multi-selects, and `count_label`.
- **Archive:** every write is under `@locks_tournament`, and an archived tournament is read-only.
- **Navigation:**
  - The "Interviews" tool goes in `core/sports.py` for soccer and rescue (`?sport=`), next to Inspection.
  - The "My interviews" sidebar item is shown to holders who don't configure that sport, like My inspections.
  - Add `Section`s in `core/nav_sections.py`, the tab views in `core/crumbs.py`, and `INTERVIEW_TABS` in `interviews/nav.py`.

### Scoring and ranking (`interviews/scoring.py`, `interviews/ranking.py`)
- **Team score:**
  - Each question is averaged over the counting scores with `question_average`.
  - That average is capped at the question's top value.
  - The capped averages are summed, then capped at the rubric maximum.
  - There is no penalty.
  - Result: `compute_interview_scores(interview) -> {team_id: {"score", "scored", "max_points"}}`.
- **`interview_values(league) -> {team_id: Decimal 0..100}`:** each counting interview's score as a share of its rubric maximum, averaged over all the league's counting interviews; a counting interview the team has no score in gives 0. Only teams with at least one counting score are included. `interview_counts(league) -> bool` is true when any of the league's interviews counts toward the ranking and has a rubric maximum above 0.
- **Soccer** (`soccer/award_ranking.py`, `soccer/ranking_page.py`, `templates/soccer/ranking_page/overall.html`):
  - computed interview points = value / 100 × the `interview` maximum
  - an `AwardScore(interview)` row overrides the computed points
  - `AwardRow` gains `computed_interview` and `interview_overridden`
  - the team is incomplete when the interview counts and the team has neither a score nor an override
  - the cell shows "computed X" next to the input
- **Rescue** (`rescue/ranking_overall.py`):
  - an `INTERVIEWS` part, weight key `interviews`, default 0; it is added when `interview_counts(league)`, or while its stored weight is above 0 (then shown "not counting": value 0 for every team, never incomplete)
  - its values come from `interview_values`
  - incomplete when weight > 0, the interview counts and the team has no score; message "no interview score"
  - weights still add up to 100
- **Interviews tab:** `interviews/ranking_page.py:InterviewsTabMixin(RankingPageMixin)` and `templates/ranking/interviews.html`. Each sport adds a TABS entry, a URL and a view.
- **Spec addendum:** in `2026-11-17-ranking-page-design.md`, add ruling 16, amending rulings 7, 8 and 10.

### Setup copy, to-do, seed
- **`core/setup_copy.py`:** `_copy_interviews` copies tournament templates and each league's interview, with rubric and settings. Never assignments, scores or comments. Rows are saved one by one so they reach the audit log.
- **`core/todo.py`:** an interviews hook next to the documents one. Per league:
  - "interview has no rubric"
  - "no interviewers for <sport>"
  - "N teams have fewer than K interviewers"
- **`interviews/management/commands/seed_interviews_demo.py`:**
  - `--slug`, `--force`
  - refuses when DEBUG is off, and refuses archived tournaments
  - idempotent
  - creates a template, interviews for the soccer and rescue leagues, two interviewer grants per sport, assignments, and a mix of draft and submitted scores

### Cross-cutting registries to update
- **Settings and wiring:** `INSTALLED_APPS`, the root URL `NAMESPACES`, `pyproject` testpaths, `conftest` `pytest_plugins`.
- **Access and reachability:**
  - `test_access_matrix` (CAPABILITIES, EXCEPTIONS, NEEDS_HUB_SPORT, pk kinds and world objects)
  - `test_reachability` (KNOWN_GAPS caller ids for the new role callers; growing UNLINKED needs the user's OK, so avoid it)
- **Archive:** `test_archive_lock` (route rules and the namespace set), `test_archive` (COMMANDS and the app tuple).
- **Navigation and URLs:** `test_nav_sections`, `tests/test_urls` (EXPECTED_GATES).
- **Model and form registries:**
  - `test_no_db_only` (_APPS, WRITERS)
  - `test_choosers_are_picklists` (use PickList; avoid allow-list growth, which needs the user's OK)
  - `test_audit_scope` (_APPS)
  - `test_activity_tags`
- **Roles:** `test_staff_roles`, `test_default_roles` (the grantable sets).
- **Docs:** `docs/DESIGN.md` (the sport tools list), `docs/GLOSSARY.md` (Interview, Interviewer, Interview template).

## Left to the builder
- Copy text and page layout, within `docs/DESIGN.md`.
- The exact JSON shape of the save endpoints. Reuse the documents review contract: `{kind, key, value}`, and `version` is ignored.
- Seed data details.

## Round 2 (several interviews per league, scheduling)

Rulings made while the user was away (open to review):

- **Several interviews per league.** `Interview.league` is a `ForeignKey` (`related_name="interviews"`);
  the branch is not on main, so `0001_initial` was regenerated instead of adding a migration.
- **Interviews page like Documents.** Each league card is collapsible and lists its interviews;
  "+ New interview" creates an empty interview ("Interview", league defaults) and opens its editor.
  Templates stay as an optional "From template" choice next to it.
- **Pages that showed one interview per league** (Interviewers, Status, team page, to-do,
  my interviews) show one card per interview, titled "name · league".
- **Ranking with several interviews:** a team's interview value is the mean of its values in the
  league's interviews that count toward the ranking (each 0..100); an interview it has no score in
  counts 0, and a team with no score in any has no interview value.
- **Scheduling is its own tab, "Schedule"** (`interviews:schedule`), because mixing leagues spans
  interviews of several leagues. The host ticks interviews, rooms, days and a daily time window,
  presses **Preview**, sees the planned slots on a day grid plus a table of teams that could not be
  placed with the reason, then **Save as drafts**. Drafts go through the calendar's normal Publish.
- **Grouping.** Teams of one interview form groups of `teams_per_interview`. Interviews with
  `mix_leagues` of the same sport, the same length and the same teams per interview share one
  pool, so a group can hold teams of several leagues.
- **Constraints.** A slot lies inside a chosen room's open hours (`core.hours.TournamentHours`),
  the chosen days and time window; every team in it is free of its matches and runs by
  `buffer_before_minutes` before them and `buffer_after_minutes` after them, and of its other
  calendar items by the tournament transition time; the room is free; the assigned interviewers
  of its teams are not seated elsewhere at that time.
- **Interviewer seats.** Each item seats the interviewers assigned to its teams (role
  `interviewer`, label "Interviewer"). How many seats the item shows as needed comes from the
  Interview category's needs on the calendar (`EventCategory.needs`), not from
  `interviewers_per_team`, which only drives Assign.
- **Re-scheduling** deletes the interview's earlier *unpublished* draft items (`Interview.calendar_items`)
  and replaces them; published items are kept, and their teams are left out of the new plan
  ("already has a published interview item").
- **Interviewer on the people model (after merging main's #559).** `soccer.interviewer` and
  `rescue.interviewer` are plain sport permission roles of `core.roles.ROLES`, held through a
  tournament `Role` whose `permission` is the key (`core.people.held_permissions`), like the
  inspector. Unlike document reviewers they have no per-person rows, and `core/scopes.py` needs
  no special case: the role links
  the person to the tournament and is labelled with the role's own display label.
  `core/migrations/0085_interviewer_roles` gives existing tournaments the two roles (as default
  roles, like the other non-committee ones); new tournaments get them from `ROLES`.
- **Taking the role away removes the assignments.** When a person carries neither the
  interviewer nor the committee role of a sport any more (however the `RoleAssignment` goes),
  their interview assignments in that sport's leagues are deleted, in the same transaction
  (`post_delete` receiver in `interviews/models.py`); declining the person (`set_status`) or
  unlinking or re-linking their account (`set_account`, the old account's rows) does the same.
  Their scores stay stored but no longer count. A committee member assigned by hand who loses
  the committee role is still tagged "no Interviewer role" on the Interviewers tab.
- **No review-offer equivalent.** Volunteers' wishes (`review_offers`) have no interview
  counterpart; interviewers are given the role by an organizer.
- **Migration.** `interviews/0001_initial` depends on `core/0084_builtin_roles_for_existing_tournaments`
  and applies on a fresh database.

## Round 3 (user feedback 2026-11-26)

Rulings made while the user was away (open to review). They replace the Round 2 rulings on
"+ New interview" and on re-scheduling.

- **Adding an interview saves nothing until Save.** Each league card has the Documents add form,
  copied with its wording: "Add interview" (`An empty interview` or `From template: …`), Name
  ("Required for an empty interview") and the "Add interview" button. It opens the interview's
  editor on an unsaved interview (`interviews:interview_add?league=&template=&name=`, GET); only
  Save creates it and adds it to the league, Cancel leaves nothing behind. This goes beyond
  Documents, where Add document saves at once. An empty interview needs a name; a name the
  league already has (any case) is refused, on Add and on Save (also when renaming); one from a
  template is prefilled with the template's settings and rubric and named after it, made free
  ("Poster talk (2)").
- **A template deleted while the unsaved Add form is open:** Save shows the form error "The
  template was deleted; choose another or start empty." and keeps everything typed (no 404);
  saving again starts an empty interview. An archived tournament shows no Add buttons or forms.
- **Not now:** keyboard or touch dragging on the schedule (later, with the whole calendar).
- **Tab order follows Documents:** Interviews (= Documents), Status (= Status), Interviewers
  (= Reviewers), Schedule (in Answers' place: the per-team output tab with no direct
  counterpart), Templates (= Templates).
- **Interview filter** on the Interviewers and Status tabs, next to League: a pick list of
  interview names (one name may cover interviews of several leagues), saved with the tab's
  filter, a chip per name. A pick list rather than the Documents "Document" select, so the
  choosers allow-list (`test_choosers_are_picklists`) does not grow. Names are matched whole in
  the comma list, so a name with a comma works.
- **Interviewers tab:** every card is collapsible (remembered). "Add by hand" uses the drop-down
  pick lists (`PickList(popover=…, submit=False)`) for interviewers and teams, with the conflict
  tick box and Add on the same row. Each list's rows sit in one group, "Select all interviewers"
  or "Select all teams", whose tick ticks every row the search leaves shown (the pick list's own
  group tick).
- **Schedule preview on the calendar.** After Preview the planned interviews are the proposed
  layer of the small calendar (`calendar/_mini.html`, window mode, every planned day side by
  side), next to everything else on those days: the planned rooms, every room and other location,
  and the fields of the interviews' sports (empty columns draw narrow), an hour around the planned
  times. The table of planned interviews stays below it (time, room, teams, interviewers,
  checks); the old slot-per-room grid is gone.
- **Moving planned interviews.** The host drags them (time, room or another shown location, and
  the length by the bottom edge). Each drag posts the slots back (`probe=1`); the server writes
  them all in a rolled-back transaction and runs the calendar's own check
  (`core.team_events.probe_items`) on each with the others on the calendar, so moved interviews
  clash with each other too. Items turn amber or red as on the calendar; the table's Checks
  follow. **Schedule** saves the slots as posted (validated: chosen interviews, their leagues'
  teams, each team once per interview, a tournament location, start before end on one day) as
  drafts. Without JavaScript Schedule saves the plan as previewed.
- **Re-scheduling leaves scheduled interviews alone.** A team that already has a scheduled (not
  cancelled) calendar item of an interview, draft or published, is not planned again; the
  preview says how many and which. The tick box **Replace already scheduled interviews** plans
  every team again: the interviews' drafts are deleted and their published items are cancelled
  (status Cancelled, a change people see with the next Publish, like the calendar's own Cancel;
  deleting would drop them without telling anyone). With it ticked, the preview lists every
  calendar item that would be replaced, and Schedule asks for confirmation (a red confirm
  dialog). Interviews sharing an item with a chosen one are re-planned along (as before, now for
  published items too).
