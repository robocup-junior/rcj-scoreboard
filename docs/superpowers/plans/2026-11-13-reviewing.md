# Reviewing redesign: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Reviewers get one to-do page (My reviews), a two-pane review page (document left, rubric right; two tabs on phones) with section links, inline PDF/video, comments, better scoring, previous/next team and drafts that autosave reliably; a team's newer version reopens the reviews on it; organisers can reopen, see comments, and see declared conflicts.

**Architecture:** Builds on `documents/review.py`, `documents/scoring.py`, `documents/submit.py` and the page components (`{% card %}`, `{% page_tabs %}`, docs/DESIGN.md). Reviews keep reading only the newest `SubmissionVersion`. New pure modules hold the logic: `documents/review_todo.py` (to-do rows, states, next/previous), `documents/review_changes.py` (changed blocks, reopen on resubmit), `documents/review_digest.py` (daily email planner). The review page saves through two new JSON endpoints and reuses `PortalForm.createAutosave` (retry/backoff) from `static/js/portal_form.js`.

**Tech Stack:** Django 6, PostgreSQL, vanilla JS, pytest, node JS tests, Playwright browser tests.

**Spec:** `docs/superpowers/specs/2026-11-13-reviewing-design.md` (authority; read the whole file).

## Global Constraints

- Reviews read only the newest **submitted** version (`Submission.submitted_version()`), never `Submission.answers`; reviewers never see other reviewers' scores or who else reviews a team (spec 11).
- Opening a review page writes nothing; `Submission`/`Review` rows are created on the first save, only for teams with a submitted version (spec 18).
- Comments are visible **only to organisers** (`Cap.DOCS_CONFIGURE`): not to other reviewers, not to teams (spec 8).
- Every write view: `@locks_tournament`; archived tournament → read-only page, saves refused (423 via the existing archive lock). Every write is audited (`Review` is `audit_register`ed; new models/fields likewise).
- Wording: "Not started / In progress (x of y scored) / Submitted / Changed"; "Start / Continue / View"; "message" never "mail" in UI copy; progress "12 of 18 scored"; "Next to review"; "Submit and next team"; "Need a change? Ask an organiser to reopen it"; "I have a conflict with this team"; "N submitted reviews will no longer count"; "Reopen review"; "Conflict declared"; "submitted late".
- Rulings (2026-11-13, spec section "Rulings after the plan check"): unassigning from a team drops that team's scores, revoking the role drops all, both warn first; organiser view "Open" per Status row; ask-to-reopen is in-app only; score hover/focus tooltip + "Show all range descriptions" switch (on by default, remembered) + chosen range always shown; a declared conflict is cleared only by an organiser.
- No full suite and no final review until the user gives the go: every task runs only its own covering tests; Task 10 ends at the "User gate: manual check", after which the full suite and the final whole-branch review run.
- Desktop layout from 992 px (the breakpoint `rcj-theme.css` already uses for `.review-split`); below: tabs Document | Scores. Divider position and last tab are per person in `localStorage` (like `static/js/cards_remember.js`).
- Notification: one email per reviewer at **23:59 tournament time**, only if any of their teams changed that day; idempotent per reviewer and day; planned by the notifier pass (`core.notifications.passes.run_pass` → registered planner).
- No reviewer deadline, no reviewer instructions text, no feedback to teams, no diff of old/new answers.
- Page components per `docs/DESIGN.md` (`{% card %}`, `.pill`, `.btn`), shared dialog `rcj.dialog` (as `static/js/portal_submit.js`).
- Tests via `LTEST_DB=<name> sh ../rcj-ltest.sh -q <files>` (repo root; `--create-db` after migrations); node tests on the Windows host (`uv run pytest <file> -p no:cacheprovider`; the Docker runner has no node). Before each commit `uv run ruff check . && uv run ruff format --check .`.
- Every new/removed route in `core/tests/test_access_matrix.py`, `tests/test_urls.py`, `core/tests/test_archive_lock.py`, `core/tests/test_reachability.py`; chooser policy `core/tests/test_choosers_are_picklists.py` (no free-typed pick: the conflict reason is free text, not a chooser).
- Commit and push after each task; one PR (#536).

## Review Focus

1. A reviewer opens a team that never submitted (URL typed) or an archived tournament: 404 / read-only and **no rows created** (Task 1 `test_get_writes_nothing`, `test_unsubmitted_team_is_404_and_no_rows`).
2. Network drop / 5xx / expired session while scoring: scores kept on the page, retried with backoff, honest status "Not saved, retrying" (Task 1 node test `review_form.cjs`).
3. Team resubmits while the reviewer has the page open, or while their review is half-done: autosave after the reopen must not 409 for a reopened review; a submitted review saved on a stale tab is refused with a message, not silently dropped (Task 7 `test_stale_tab_save_after_resubmit`).
4. Reviewer who is conflicted, removed (role revoked) or reassigned mid-review: team leaves the list, saves refused (403), scores stop counting (Task 8 `test_declared_conflict_*`, `test_revoked_reviewer_scores_do_not_count`).
5. Rubric/document titles that do not match, duplicate titles, or a question without a block link: no scroll, no error; two document blocks with the same normalised title → first one wins (Task 3 JS `normalise_title`/`find_section` tests).

---

### Task 1: Data, no-write GET, JSON saves with retry

**Files:**
- Modify: `documents/models.py` (`Review`, audit already covers it), new migration `documents/00NN_review_comments_versions.py`
- Modify: `documents/review.py` (`ReviewFormView._load` GET path; split POST into JSON views), `documents/urls.py`
- Create: `static/js/review_form.js` (replaces `static/js/review_autosave.js`, delete it), `documents/tests/js/review_form.cjs`
- Modify: `templates/documents/review_form.html` (form markup only; layout is Task 3)
- Test: `documents/tests/test_review.py` (update), new `documents/tests/test_review_saves.py`, `documents/tests/test_review_form_js.py` (node runner, pattern of `test_portal_form.py:180`)

**Interfaces (produces):**
- `Review.comments: JSONField(default=dict)` `{str(review_block.id): text, "overall": text}`; `Review.reviewed_version: FK(SubmissionVersion, null, on_delete=SET_NULL, related_name="+")`; nullable `DateTimeField`s `Review.reopened_at`, `Review.changed_at`, `Review.conflict_declared_at`, `Review.reopen_requested_at`, `Review.unassigned_at`; `Review.conflict_reason: TextField(blank=True, default="")`. (Conflict stays on `Review`: one row per reviewer × submission, same lifecycle. `changed_at` = last time a team resubmission touched this review, used by the digest, distinct from `reopened_at`, which an organiser's reopen also sets. `unassigned_at`: the reviewer no longer covers this team through assignments, so the review does not count; Task 8.)
- `POST documents:review_save` `leagues/<abbrev>/documents/<pk>/review/<team_pk>/save/` JSON `{"kind": "score"|"comment", "key": str, "value": int|str|null}` (`key` = question id for score; block id or `"overall"` for comment) → `200 {"saved": true, "scored": int, "total": int}`; `400 {"error"}` (not an allowed score; comment over 5000 chars); `409 {"error"}` when the review is submitted (message "This review was submitted. Ask an organiser to reopen it."); `403` conflicted/not assigned; `404` team has no submitted version. First successful save creates `Submission` (only if missing: a team with a version already has one) and `Review`, sets `reviewed_version` to the newest version.
- `POST documents:review_submit` `…/review/<team_pk>/submit/` → `200 {"submitted_at", "next_url": str|None}` or `400 {"missing": [{"question_id","title","block_title"}]}`; sets `submitted_at`, `reviewed_version` = newest version. `next_url` is filled in Task 4.
- Helper `documents.review.save_review_item(review, allowed_block_ids, config, kind, key, value) -> None` raising `ReviewRejected(str)`; `documents.review.submit_review(review, rows) -> list[missing]`.
- JS: `static/js/review_form.js` uses `PortalForm.createAutosave({send, getDelay: () => 1, setTimer, clearTimer, on})` with item keys `q:<id>` / `c:<block>` / `c:overall`; status text `Saving…`, `Saved`, `Not saved, retrying…`, `Not saved: sign in again` (summary keys `saving|saved|failed|auth|rejected` as in `portal_form.js`). Radio change saves at once; comment text after the delay and on blur; flush on `visibilitychange`/`pagehide`.

- [ ] **Step 1: Write the failing tests** (`test_review_saves.py`): `test_get_writes_nothing` (count `Submission`/`Review` before/after GET for a submitted team: equal; for a host and a reviewer), `test_unsubmitted_team_is_404_and_no_rows` (draft-only team and never-opened team → 404, zero new rows), `test_first_save_creates_review_with_reviewed_version`, `test_save_score_rejects_value_outside_scale`, `test_save_score_empty_removes_score`, `test_save_comment_stored_under_block_id_and_overall`, `test_save_on_submitted_review_is_409_with_reopen_message`, `test_submit_lists_missing_required_and_sets_nothing`, `test_submit_sets_submitted_at_and_reviewed_version`, `test_unassigned_reviewer_cannot_save_other_block` (403/400, scores untouched), `test_archived_tournament_refuses_saves`. Node test `review_form.cjs`: (a) 500 then 200 → retried after the delay, doubling, status `failed` then `saved`; (b) network error keeps the value and retries; (c) 401/403 → summary `auth`; (d) 409 → `refused` callback with the server message; (e) two items save independently.
- [ ] **Step 2: Run** `LTEST_DB=rv1 sh ../rcj-ltest.sh -q --create-db documents/tests/test_review_saves.py` and `uv run pytest documents/tests/test_review_form_js.py -p no:cacheprovider` → FAIL.
- [ ] **Step 3: Implement.** Add fields + migration. `ReviewFormView._load`: GET never creates (archived path already shows the pattern: `Submission.objects.filter(...).first()` + unsaved `Review(...)`); 404 unless the submission has a submitted version. Add `ReviewSaveView`/`ReviewSubmitView` (same `_ReviewerOrHostRequiredMixin`, `@locks_tournament`, `get_or_create` only here); remove the old POST path from `ReviewFormView` (`post`, `action=draft|autosave|submit`) and `static/js/review_autosave.js`. Update `test_review.py`, `test_portal_drafts.py` (lines using the form POST) to the new endpoints. Load `portal_form.js` before `review_form.js` (it exposes `window.PortalForm`, and only wires `[data-portal-form]`, so it is inert here). The "Hide range descriptions" switch stays until Task 4.
- [ ] **Step 4: Run** the new files plus `documents/tests/test_review.py documents/tests/test_documents_review.py documents/tests/test_portal_drafts.py documents/tests/test_scoring.py` → PASS; `uv run python manage.py makemigrations --check` clean.
- [ ] **Step 5: Commit** `feat(review): no-write GET, JSON saves with retry/backoff, comments and version fields`; push.

---

### Task 2: My reviews as the one to-do page, landing, home line, queue removal

**Files:**
- Create: `documents/review_todo.py`
- Modify: `documents/review.py` (`MyReviewsView`; delete `ReviewQueueView`), `documents/urls.py` (drop `review_queue`), `documents/templatetags/document_tags.py` (`review_url` pages: `team`, `file`; docstring), `templates/documents/my_reviews.html` (rewrite), delete `templates/documents/review_queue.html`
- Modify: `templates/documents/hub.html:102` (host "Review" link), `templates/documents/review_form.html` (crumb "Review queue" → "My reviews"), `core/views/auth.py` (`verify_view`), new `core/landing.py`, `core/views/tournament.py` (`HomeView`), `templates/home.html`
- Test: new `documents/tests/test_review_todo.py`; update `documents/tests/test_my_reviews.py`, `documents/tests/test_portal_drafts.py` (queue assertions at lines ~275, ~289 → My reviews), `core/tests/test_auth_views.py` (landing), new `core/tests/test_landing.py`

**Interfaces (produces):**
```python
# documents/review_todo.py
@dataclass
class ReviewRow:
    team: Team; submission: Submission; review: Review | None
    state: str            # "not_started" | "in_progress" | "submitted" | "changed"
    scored: int; total: int          # scored/total questions in this reviewer's sections
    late: bool                        # newest version late
    url: str                          # review_team page
@dataclass
class ReviewCard:
    league: League; document: Document; rows: list[ReviewRow]
    done: int; total: int            # "3 of 8 done" = rows in state submitted
def review_cards(user, tournament) -> list[ReviewCard]        # league order, document order, team name
def rows_for(user, config) -> list[ReviewRow]                 # one document, same rules
def todo_count(user, tournament) -> tuple[int, int]           # (reviews to do, of which changed)
def next_unfinished(rows, after_team_id=None) -> ReviewRow | None   # skips "submitted", wraps after `after`
def neighbours(rows, team_id) -> tuple[ReviewRow | None, ReviewRow | None]   # previous, next in order
```
State rules: `submitted` = `review.submitted_at`; `changed` = a review exists, `reviewed_version_id` ≠ newest version id (a team resubmitted since; stays until the reviewer submits again); `in_progress` = review exists with ≥1 score or comment; else `not_started`. Rows include only teams with a submitted version, not conflicted (`conflict_reasons` minus host-confirmed, as the old queue did), not `conflict_declared_at`, and covered by the reviewer's assignments (`_covers_team(_assigned_block_ids(...))`; the old queue also listed uncovered teams: they now stay off the list). Queries: a fixed number whatever the team count (assert with `django_assert_max_num_queries`).
`core.landing.post_login_url(user) -> str`: `documents:my_reviews` URL when the user's **only** role is reviewer in exactly one tournament (has `Reviewer` rows there; no `TournamentMembership`, no other `StaffGrant`, no `linked_teams`, no `referee_records`, not superuser/region admin, `can_create_tournaments` false), else `settings.LOGIN_REDIRECT_URL`. `verify_view` uses it when there is no `next`. `HomeView` ctx `review_todo`: `[{"tournament", "count", "changed", "url"}]` for tournaments where the user holds `Reviewer` rows and `count > 0`.

- [ ] **Step 1: Failing tests.** `test_review_todo.py`: `test_states_not_started_in_progress_submitted_changed`, `test_draft_only_team_is_not_listed`, `test_conflicted_team_not_listed_unless_host_confirmed`, `test_uncovered_team_not_listed`, `test_rows_order_by_league_document_team`, `test_next_unfinished_skips_submitted_and_wraps`, `test_neighbours_ends_are_none`, `test_fixed_query_count`. `test_my_reviews.py`: card per document with "3 of 8 done"; Start/Continue/View labels; "In progress (2 of 5 scored)"; `Changed` pill; "Next to review" button links to first unfinished team and is absent when all are submitted; `review_queue` raises `NoReverseMatch`. `test_landing.py`: only-reviewer lands on My reviews; reviewer + host / + team contact / + referee / reviewer in two tournaments → `/`; `next` param wins. Home: "You have 3 reviews to do" (singular "1 review") with "· 1 changed", link to My reviews; no line at 0.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement** as above; hub "Review" button for hosts goes to the Status page narrowed to the document (hosts without a `Reviewer` row get a 404 on My reviews, so they must not be sent there; they open one team's review from the Status row, Task 8 adds the link). Keep `MyReviewsView.dispatch` rules (404 for no `Reviewer` row, login redirect). Cards use `{% card title=… subtitle=… collapsible=True remember=True id=… %}`, team rows in `<table class="table table-sm">`, pills `.pill.mute|.warn|.ok|.accent`.
- [ ] **Step 4: Run** the new/updated files + `core/tests/test_auth_views.py core/tests/test_nav_sections.py` (if present) + route matrices `-k "review or documents"` → PASS.
- [ ] **Step 5: Commit** `feat(review): My reviews is the to-do page; reviewer-only landing; queue removed`; push.

---

### Task 3: Review page layout: panes, divider, phone tabs, outline, section links

**Files:**
- Modify: `templates/documents/review_form.html`, `templates/documents/_review_submission_blocks.html` (block anchors `data-block-id`, `data-block-title`), `static/css/rcj-theme.css` (replace `.review-split*` rules at ~2872-2904)
- Create: `static/js/review_layout.js` (divider, tabs, outline, linking), `documents/tests/js/review_layout.cjs`, `documents/tests/test_review_layout_js.py`
- Test: `documents/tests/test_review_page.py`

**Interfaces (produces):** pure functions exported for node (`module.exports`, same style as `portal_submit.js`):
- `normalizeTitle(text) -> str`: lower-case, strip leading numbering (`^\s*(\d+(\.\d+)*|[ivxlc]+)[.)]?\s+`, also a bare "2." prefix), drop punctuation, collapse whitespace; `"2. Robot Design!"` and `"robot  design"` → `"robot design"`.
- `findSection(rubricTitle, docBlocks: [{id, title}]) -> id | null` (first match on equal normalised title; empty normalised title → null).
- `clampDivider(px, total, min=280) -> px`.
- Template contract: `<div class="review-panes" data-review-panes>` with `[data-pane="document"]`, `[data-pane="scores"]`, `[data-divider]` (role="separator", keyboard arrows move it 16 px), outline `<nav data-outline>` listing every document block (one `<a href="#block-<id>">` each), rubric blocks carry `data-block-title`; phone tabs `[role=tablist]` with `Document` | `Scores`, sticky bottom bar `[data-review-bar]` with progress "12 of 18 scored" and the Submit button (button wired in Task 4). localStorage keys `review:divider` (px) and `review:tab`.
- Context additions in `ReviewFormView._render`: `scored`, `total_questions`, `outline` (`[{"id","title"}]` from `answer_blocks`).

- [ ] **Step 1: Failing tests.** `review_layout.cjs` assertions: `normalizeTitle("2. Robot Design!") === "robot design"`, `"  ROBOT   design "` equal, `"3.1 Testing"` → `"testing"`, `""` → `""`; `findSection("1) Robot design", [{id:"b1",title:"Robot Design"}]) === "b1"`; no match → `null`; duplicates → first id; `clampDivider(10, 1000) === 280`, `clampDivider(990, 1000) === 720`. `test_review_page.py`: `test_page_has_two_panes_divider_and_outline_entry_per_block`, `test_progress_line_reads_12_of_18_scored` (builds a review with 12 of 18 questions), `test_rubric_blocks_carry_title_for_linking`, `test_phone_tabs_and_bar_present`, `test_no_document_pane_when_unassigned_reviewer` (outline hidden, scores pane full width).
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** Desktop (≥992 px): CSS grid `grid-template-columns: var(--doc-w, 1fr) 8px 1fr`, each pane `overflow-y: auto; height: calc(100vh - 140px)`, divider drag with pointer events, width saved per person; phone: `.review-panes` becomes tabs (inactive pane `hidden`), each pane keeps its own scroll position (they are separate scroll containers, so toggle `hidden` without resetting). Section link: on `focusin` of a rubric block and on opening its details, scroll document pane to the matching block (`scrollIntoView({block:"start"})` inside the pane only) and add `.is-linked` for 2 s; no match → do nothing. The existing "Hide range descriptions" switch is replaced in Task 4 by "Show all range descriptions".
- [ ] **Step 4: Run** `uv run pytest documents/tests/test_review_layout_js.py -p no:cacheprovider` and `LTEST_DB=rv3 sh ../rcj-ltest.sh -q documents/tests/test_review_page.py documents/tests/test_review.py` → PASS.
- [ ] **Step 5: Commit** `feat(review): two-pane review page, phone tabs, outline and section links`; push.

---

### Task 4: Scoring UX: chosen-range description, number keys, Submit pop-up, Submit and next, Previous/Next

**Files:**
- Modify: `documents/review.py` (`ReviewSubmitView` returns `next_url`; `_render` context `prev_url`, `next_url`, `next_unfinished_url`), `templates/documents/review_form.html`, `static/js/review_form.js`, `static/css/rcj-theme.css` (score description line)
- Create: tests `documents/tests/js/review_form.cjs` (extend), `documents/tests/test_review_navigation.py`

**Interfaces (produces):**
- `review_submit` response `next_url` = next unfinished team's page in the same document (`review_todo.next_unfinished(rows, after_team_id=team.pk)`); when none: the My reviews URL.
- JS pure functions in `review_form.js`: `rangeFor(question, value) -> {first, last, description} | null` (from `data-levels` JSON the template emits, same ranges as `documents.scoring.level_ranges`); `keyToScore(key, scale: number[]) -> number | null` (digit key chooses that score if allowed; `0` allowed only when 0 is on the scale; multi-digit scales (≥10) take two digits within 600 ms); `submitDialog({missing, progress}) -> {title, body, lines, action, cancel, blocked}` — missing → title "Required questions are not scored", body "N required questions have no score yet.", lines `Question (Section)` with a jump link each, action "Submit" disabled, cancel "Keep scoring"; none missing → title "Submit this review?", body "An organiser can reopen it if you need a change.", action "Submit".
- Buttons: "Previous team", "Next team" (disabled at the ends), "Submit and next team" (shown when an unfinished team remains) and "Submit".
- Range descriptions (ruling 4): hovering or focusing a score button shows its range description (`title` tooltip plus `aria-describedby`); the switch "Show all range descriptions" (keep the legend list, hidden by CSS when off; `localStorage` key `review:show-ranges`, **on by default** when the key is absent, i.e. on a first visit) replaces "Hide range descriptions"; the chosen range's description under the buttons (`score-range` line) is shown regardless of the switch. Node test: `showRangesDefault(storedValue) -> boolean` (`null` → true, `"0"` → false, `"1"` → true); page test: switch label and legend list present.

- [ ] **Step 1: Failing tests.** Node: `rangeFor` returns the level range containing the value and `null` for a plain scale without descriptions; `keyToScore("3", [1..6]) === 3`, `keyToScore("9", [1..6]) === null`, `keyToScore("0", [0..5]) === 0`; `submitDialog` with 2 missing → `blocked: true`, 2 lines each naming the section, with none → `blocked: false`. Django `test_review_navigation.py`: `test_prev_next_follow_my_reviews_order`, `test_prev_next_none_at_ends`, `test_submit_and_next_skips_submitted_teams` (teams A done, B open, C open; submit from A-next… assert `next_url` of B's submit is C's page; of the last team is My reviews), `test_submit_missing_returns_400_list` (existing from Task 1, now with `block_title`), `test_chosen_range_description_in_page_data` (page emits `data-levels` for a levels question).
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** The legend list and `title` tooltips are replaced by one `<div class="score-range" aria-live="polite">` under each score bar showing the chosen range ("3–4: <description>") or nothing when unscored. Number keys act on the focused question (`keydown` on the question wrapper, ignore when typing in a comment). Submit opens `rcj.dialog` like `portal_submit.js` (read it for the call shape); the dialog's missing lines jump to the question and focus its first score. The sticky bottom bar (Task 3) holds Submit on phones.
- [ ] **Step 4: Run** `uv run pytest documents/tests/test_review_form_js.py -p no:cacheprovider` + `LTEST_DB=rv4 sh ../rcj-ltest.sh -q documents/tests/test_review_navigation.py documents/tests/test_review_saves.py documents/tests/test_review_page.py` → PASS.
- [ ] **Step 5: Commit** `feat(review): range description, number keys, Submit pop-up, previous/next/submit-and-next`; push.

---

### Task 5: Comments (organiser-only)

**Files:**
- Modify: `templates/documents/review_form.html` (per-block comment textarea "Comment (only organisers see it)", overall comment "Overall comment"), `static/js/review_form.js` (comment boxes use Task 1 `c:` keys), `documents/submissions.py` (`ReviewerProgress.comments`, `_ReviewerProgressIndex.reviews` tuple gains `comments`), `templates/documents/submissions.html` + `templates/documents/_review_line.html` neighbours (a `<details>` "Comments (n)" under a reviewer line, organisers only)
- Test: `documents/tests/test_review_comments.py`

**Interfaces:** `ReviewerProgress.comments: list[tuple[str, str]]` `[(block title or "Overall", text)]` in rubric order, empty comments omitted. The `reviews` dict in `_ReviewerProgressIndex` is `{(submission pk, user pk): (scores, submitted_at, comments)}`; fix both unpack sites in `submissions.py` (`submission_rows`, `progress`).

- [ ] **Step 1: Failing tests** (`test_review_comments.py`): `test_comment_autosaves_and_reloads_in_reviewer_page`; `test_comment_not_in_other_reviewers_page_or_html`; `test_comment_not_visible_to_team_contact` (portal pages and `portal` endpoints contain no comment text); `test_status_shows_comments_to_host_only` (host sees "Comments (2)" with block title + text and overall; a scorer without `DOCS_CONFIGURE` or a reviewer GET of Status → no text); `test_comment_survives_reopen_and_resubmit` (after Task 7 helper; skip-free: calls `reopen_reviews` directly once Task 7 exists, so this assertion is added in Task 7); `test_comment_length_limit_400` (5001 chars → 400 `{"error"}`); `test_comment_with_html_is_escaped_on_status`.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement** per Interfaces; plain text only, rendered with auto-escape and `linebreaksbr`.
- [ ] **Step 4: Run** `LTEST_DB=rv5 sh ../rcj-ltest.sh -q documents/tests/test_review_comments.py documents/tests/test_documents_submissions.py documents/tests/test_review_assignment_status.py` → PASS.
- [ ] **Step 5: Commit** `feat(review): organiser-only comments per block and overall`; push.

---

### Task 6: Inline PDF and video

**Files:**
- Modify: `documents/review.py` (`ReviewFileServeView`: `?inline=1`), `documents/templatetags/document_tags.py` (`review_url` already builds the URL; add `inline` flag handling in the template), `templates/documents/_review_submission_blocks.html`
- Test: `documents/tests/test_review_files.py`

**Interfaces:** `GET documents:review_file …?inline=1` → `Content-Disposition: inline` for `pdf` and `movie` questions only (`Content-Type` from the stored name: `application/pdf`, `video/mp4|webm|quicktime` via `mimetypes`); any other type or without `inline` → attachment as today. Supports HTTP Range for video (`FileResponse` does when given a seekable file; test it). Existing coverage/conflict/draft rules unchanged (`?version=` honoured).

- [ ] **Step 1: Failing tests:** `test_pdf_inline_disposition_and_type`, `test_movie_inline_supports_range` (`Range: bytes=0-3` → 206), `test_picture_zip_file_stay_attachment_even_with_inline`, `test_download_link_kept_for_pdf` (page has both the viewer and a "Download" link without `inline`), `test_inline_still_refuses_draft_only_team_and_conflicted_reviewer` (404/403), `test_page_embeds_pdf_in_object_and_video_in_player` (`<object data=…inline=1 type="application/pdf">`, `<video controls preload="metadata" src=…>`), `test_old_version_inline_uses_that_versions_file`.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** Viewer fallback text inside `<object>`/`<video>`: "Your browser cannot show this file here. Download it." Pane stays scrollable (`object` fixed height 70 vh).
- [ ] **Step 4: Run** `LTEST_DB=rv6 sh ../rcj-ltest.sh -q documents/tests/test_review_files.py documents/tests/test_portal_drafts.py` → PASS.
- [ ] **Step 5: Commit** `feat(review): inline PDF and video in the document pane`; push.

---

### Task 7: Auto-reopen on team resubmit, Changed marks, daily digest

**Files:**
- Create: `documents/review_changes.py`, `documents/review_digest.py`, `documents/tests/test_review_resubmit.py`, `documents/tests/test_review_digest.py`
- Modify: `documents/submit.py` (`submit()`: hook after `record_version`), `documents/review.py` (`_render`: `changed_block_ids`, "submitted late" note, `ReviewSubmitView` already sets `reviewed_version`), `templates/documents/_review_submission_blocks.html` (`Changed` pill on a block), `static/js/review_layout.js` (outline shows a dot on changed blocks), `documents/apps.py` (`ready()` registers the planner, pattern `soccer/apps.py` + `soccer.conflict_alerts.register()`), `core/mail_models.py` (`OutboundEmail.Kind.REVIEW_DIGEST`, in `NOTIFICATION_KINDS`; migration), `core/notifications/render.py` (render this kind from `payload`: read how `Kind.REMINDER` is rendered and follow it), `core/tests/test_notifications_outbox.py` (render case)

**Interfaces (produces):**
```python
# documents/review_changes.py
def changed_block_ids(config, old_version, new_version) -> set[str]
    # document block_ids with any question whose answer, or file name (SubmissionVersion.files),
    # differs; old_version None -> empty set
def reopen_reviews(submission, version, *, now=None) -> int
    # every Review of the submission whose reviewer still holds a Reviewer row of the league and
    # has no declared conflict: changed_at = now; if submitted: submitted_at = None, reopened_at = now.
    # scores, comments and reviewed_version are kept. Returns number of reviews touched.
# documents/review_digest.py
def plan_review_digest(now=None) -> int          # registered planner; returns rows queued
def digest_day(now, tz) -> date                  # local date of the latest 23:59 <= now
```
`submit()` calls `reopen_reviews(submission, version)` only when a new version was recorded (not on the no-change double click, not on the first-ever version since there are no reviews). Digest: for each non-archived tournament (no `NotificationSettings.enabled` requirement: reviewers have not opted in), once local time ≥ 23:59 plan, per reviewer, an `OutboundEmail(kind=REVIEW_DIGEST, dedupe_key=f"review-digest:{tournament.pk}:{user.pk}:{day}", send_after=now, to_email=user.email, payload={heading, lines: ["Team · Document · 14:05", …], link_path: my_reviews path})` when any of their reviews has `changed_at` on `day` (tournament-local) and its `reviewed_version` still differs from the newest version. `dedupe_key` unique → idempotent per reviewer and day; `IntegrityError` ignored like `core.notifications.planner._write`.

- [ ] **Step 1: Failing tests.** `test_review_resubmit.py`: `test_changed_block_ids_only_blocks_with_different_answers` (text, choice, file name changed → those blocks; unchanged block absent), `test_resubmit_reopens_submitted_reviews_keeping_scores_and_comments`, `test_resubmit_marks_in_progress_review_changed_without_touching_submitted_at`, `test_first_version_touches_no_review`, `test_double_submit_no_new_version_no_reopen`, `test_late_resubmit_reopens_and_page_says_submitted_late`, `test_removed_reviewer_review_not_reopened`, `test_declared_conflict_review_not_reopened`, `test_review_page_marks_changed_blocks_and_my_reviews_shows_changed_pill`, `test_reviewer_submit_clears_changed` (`reviewed_version` = newest; pill gone), `test_stale_tab_save_after_resubmit` (a tab saved after reopen works; a tab of a still-submitted review gets 409 message), `test_comment_survives_reopen_and_resubmit` (from Task 5). `test_review_digest.py`: `test_digest_one_email_per_reviewer_listing_team_document_time_and_link` (freeze time to 23:59 tournament tz in a non-UTC zone, two reviewers, one with two changed teams → 2 rows, one lists two lines), `test_no_email_when_nothing_changed_today`, `test_before_2359_nothing_planned`, `test_second_pass_same_day_adds_nothing`, `test_next_day_changes_get_next_digest`, `test_change_reverted_by_reviewer_resubmit_not_listed`, `test_archived_tournament_skipped`, `test_digest_sent_by_run_pass` (`run_pass(now)` drains it; body contains the My reviews link).
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement** per Interfaces. Compare answers by `SubmissionVersion.answers[question_id]` and `file_for(question_id)["name"]`; `explanationOnly` questions ignored.
- [ ] **Step 4: Run** `LTEST_DB=rv7 sh ../rcj-ltest.sh -q --create-db documents/tests/test_review_resubmit.py documents/tests/test_review_digest.py documents/tests/test_portal_drafts.py core/tests/test_notifications_outbox.py core/tests/test_notification_command_preview.py` → PASS; `makemigrations --check` clean.
- [ ] **Step 5: Commit** `feat(review): resubmission reopens reviews, Changed marks and daily digest`; push.

---

### Task 8: Organiser side: reopen, ask to reopen, remove-reviewer warning, declared conflict

**Files:**
- Modify: `documents/review.py` (`ReviewReopenView`, `ReviewAskReopenView`, `ReviewConflictView`), `documents/urls.py`, `documents/submissions.py` (`ReviewerProgress.state` gains `"conflict_declared"` with `conflict_reason`; `expected` false for it), `documents/scoring.py` (`_submitted_reviews` also requires `conflict_declared_at__isnull=True`), `templates/documents/_review_line.html`, `templates/documents/submissions.html`, `templates/documents/review_form.html`, `core/views/staff.py` (revoke warning data), the Staff roles template(s) (find via `tournament:staff_roles`), `core/mail_views.py` or a small `documents/review_mail.py` for the reopen email, `documents/tests/test_review_organiser.py`
- Test: `documents/tests/test_review_organiser.py`, `core/tests/test_staff_roles.py` (or the existing staff view test file)

**Interfaces (produces):**
- `POST documents:review_reopen` `leagues/<abbrev>/documents/<pk>/review/<team_pk>/reopen/` form field `reviewer` (user pk), `Cap.DOCS_CONFIGURE` only, `@locks_tournament`: review → `submitted_at=None`, `reopened_at=now` (scores/comments kept); emails the reviewer ("Your review of <Team> (<Document>) was reopened. You can change it and submit again.", link to the review page; plain `send_mail` as `core.builtin_roles.notify_grant`, failure logged never raised); redirect back to Status with success message "Review reopened. <email> was told."; non-submitted review → info "That review is not submitted."
- `POST documents:review_ask_reopen` `…/ask-reopen/` (reviewer, own submitted review only) → sets `Review.reopen_requested_at` and creates a `core.PendingToast` (level info, text "<reviewer> asks to reopen their review of <Team> (<Document>).") for every user with `Cap.DOCS_CONFIGURE` in the league (recipient lookup like `soccer.conflict_alerts.referee_managers`), once until reopened (dedupe on identical undelivered toast text); no email; response redirects to the review page with message "Organisers were told."; Status row shows a "Reopen requested" pill.
- `POST documents:review_conflict` `…/conflict/` field `reason` (required, ≤ 300 chars): `Review` get-or-create (a first save: allowed, the team has a submitted version), sets `conflict_reason`, `conflict_declared_at`; redirect to My reviews with "Conflict declared. <Team> is off your list."; afterwards the review page, saves and file serving for that team → 403 "You declared a conflict with this team."; `review_todo.rows_for` omits it; scores stop counting; Status line "Conflict declared" pill with reason. Only an organiser clears it: `POST documents:review_clear_conflict` `…/clear-conflict/` field `reviewer` (`Cap.DOCS_CONFIGURE`, `@locks_tournament`, logged), shown as "Clear conflict" beside the pill on Status and Open; clearing returns the team with the earlier scores.
- Removal warnings (rulings 1): `documents.reviewers.counting_reviews(user, tournament, sport) -> int` = submitted, non-conflict, covered reviews by `user` in that sport's leagues, for the role revoke form (`_revoke`) and role edit (`_set_roles`) of a reviewer role, and `dropped_by_removal(reviewer, config, team)` (Step 3b) for the Reviewers-tab unassign. Both show a confirm (`data-confirm`, `data-confirm-danger`) "N submitted reviews will no longer count" when N > 0 (pattern `templates/staff/_join_link_item.html`).

- [ ] **Step 1: Failing tests.** `test_review_organiser.py`: `test_host_reopens_review_scores_kept_and_reviewer_emailed` (`mail.outbox`, subject and link), `test_reopen_is_logged` (audit LogEntry for the Review), `test_reviewer_cannot_reopen`, `test_reopen_blocked_in_archived_tournament`, `test_reopened_review_editable_again`, `test_ask_reopen_toasts_hosts_once_naming_team_and_document`, `test_ask_reopen_only_for_own_submitted_review`, `test_declared_conflict_removes_team_from_list_and_scores`, `test_declared_conflict_requires_reason`, `test_declared_conflict_blocks_page_save_and_file` (403), `test_status_shows_conflict_declared_pill_with_reason`, `test_reviewer_not_expected_after_conflict_declared`, `test_revoked_reviewer_scores_do_not_count` (existing behaviour pinned), `test_counting_reviews_counts_submitted_only`, staff test `test_revoke_reviewer_role_form_warns_with_count` (page contains "3 submitted reviews will no longer count"; none when 0).
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** Reopen/ask buttons: Status reviewer line gets "Reopen review" (small form, `data-confirm`), review page of a submitted review shows "Need a change? Ask an organiser to reopen it" with a button. "I have a conflict with this team" is a link under the page heading opening a `<dialog>` form with the reason box.
- [ ] **Step 4: Run** `LTEST_DB=rv8 sh ../rcj-ltest.sh -q documents/tests/test_review_organiser.py documents/tests/test_scoring.py documents/tests/test_documents_submissions.py core/tests/test_staff_roles.py` → PASS.
- [ ] **Step 3b (rulings, see "Rulings" above):** `Review.reopen_requested_at` set by ask-reopen, cleared by reopen; Status row shows the "Reopen requested" pill (no email for the request; the organiser's reopen still emails the reviewer). `review_clear_conflict` clears `conflict_declared_at`/`conflict_reason` (organiser only), the team returns to the reviewer's list with the earlier scores counting again. The conflict dialog says before confirming: "You cannot undo this yourself. An organiser can clear it, and then this team returns to your list with your earlier scores." Removal: `documents.reviewers.sync_coverage(config)` runs after `_add`, `_remove` and `_auto_apply`; it sets `Review.unassigned_at = now` on reviews whose reviewer no longer covers the team (covered = an assignment for that team or for all teams exists, or the document has no assignments at all) and clears it when covered again; `scoring._submitted_reviews` also requires `unassigned_at__isnull=True`. `documents.reviewers.dropped_by_removal(reviewer, config, team) -> int` simulates a removal and counts the submitted, counting reviews it would drop; the Reviewers-tab remove button confirms with "N submitted reviews will no longer count" when N > 0, as do the role revoke and role edit.
- [ ] **Step 1b (rulings tests):** `test_unassign_reviewer_from_team_drops_their_scores_for_that_team_only`, `test_unassign_all_teams_assignment_drops_scores_of_teams_no_longer_covered`, `test_reassign_restores_scores`, `test_unassigned_review_kept_not_deleted`, `test_reviewers_tab_remove_warns_with_count` ("2 submitted reviews will no longer count"; no confirm text at 0), `test_ask_reopen_shows_pill_and_sends_no_email` (`mail.outbox` empty, toast to hosts), `test_reopen_clears_reopen_requested`, `test_organiser_clear_conflict_returns_team_with_scores`, `test_reviewer_cannot_clear_conflict`, `test_declare_dialog_text_states_only_organiser_clears`.
- [ ] **Step 5: Commit** `feat(review): organiser reopen, ask to reopen, declared conflicts, removal warning`; push.

---

### Task 9: Organiser Open view (every reviewer's scores and comments)

**Files:**
- Modify: `documents/review.py` (new `ReviewOverviewView`), `documents/urls.py`, `documents/submissions.py` (row gets `open_url`), `templates/documents/submissions.html` (an "Open" link per team row, only for handed-in teams), `templates/documents/hub.html` (host "Review" button → Status with `?item=<document name>`; already the Task 2 destination)
- Create: `templates/documents/review_overview.html`
- Test: `documents/tests/test_review_overview.py`

**Interfaces (produces):** `GET documents:review_overview` `leagues/<abbrev>/documents/<pk>/team/<team_pk>/` (`Cap.DOCS_CONFIGURE` only; reviewers and everyone else → 403/404 like the other host pages; 404 for a team without a submitted version; read-only, writes nothing). Shows the newest submitted version's answers (`render_blocks`, files via `review_file`, inline viewers of Task 6) and, per reviewer: name, state pill (Done / In progress / Reopen requested / Conflict declared / Not covered), each question's score, each block's comment and the overall comment, and "Reopen review" / "Clear conflict" buttons (Task 8). Scores of reviews that do not count (declared conflict, unassigned, revoked) are shown greyed with the reason. Reviewer names are shown here only; reviewers never reach this route.

- [ ] **Step 1: Failing tests.** `test_open_lists_every_reviewers_scores_and_comments`, `test_open_shows_draft_and_submitted_reviews_with_state`, `test_open_greys_uncounted_reviews_with_reason`, `test_reviewer_and_team_contact_cannot_open`, `test_open_draft_only_team_404`, `test_open_writes_nothing`, `test_status_row_has_open_link_and_hub_review_button_targets_status`.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** This view is where organisers read comments; the Status "Comments (n)" `<details>` of Task 5 is optional and may be dropped if it costs more than a few lines. **Step 4: Run** `LTEST_DB=rv85 sh ../rcj-ltest.sh -q documents/tests/test_review_overview.py documents/tests/test_documents_submissions.py` → PASS.

### Task 10: Matrices, browser flow, covering tests, dev-site check

- [ ] **Step 1: Route matrices.** Remove `documents:review_queue` from `core/tests/test_access_matrix.py:664`, `tests/test_urls.py:375`, `core/tests/test_archive_lock.py:144`; add `documents:review_save`, `review_submit`, `review_reopen`, `review_ask_reopen`, `review_conflict` to all four route lists (`test_access_matrix.py` with `_DOCS`-style rules and the world's `review_file` fixture team, `test_urls.py`, `test_archive_lock.py` (writes → 423 archived), `core/tests/test_reachability.py` (each reachable from a page: save/submit from the review page, reopen from Status, conflict/ask-reopen from the review page; follow the existing `documents:review_file` entry at line 90)). Run `LTEST_DB=rv9 sh ../rcj-ltest.sh -q core/tests/test_access_matrix.py tests/test_urls.py core/tests/test_archive_lock.py core/tests/test_reachability.py core/tests/test_choosers_are_picklists.py` → PASS.
- [ ] **Step 1b (rulings):** also add `documents:review_overview` and `documents:review_clear_conflict` to the four route lists (overview: read-only, reachable from the Status "Open" link; clear conflict: write, reachable from Status/Open), and in the Playwright flow: a reviewer hovers a score button (tooltip with the range description), toggles "Show all range descriptions" and reloads (choice kept); the host opens a team via Status "Open", sees every reviewer's scores and comments, clears a declared conflict; a reviewer asks to reopen and the host sees the "Reopen requested" pill.
- [ ] **Step 2: Playwright** `tests/browser/test_review_flow.py` (pattern `tests/browser/test_portal_flow.py`, `test_documents_flow.py`): reviewer-only user signs in and lands on My reviews; "Next to review" opens the first team; desktop: both panes scroll independently, drag the divider and reload (position kept), focusing a rubric block scrolls the document pane to the matching section; click scores (status "Saved"), go offline (`context.set_offline(True)`) → "Not saved, retrying…", back online → "Saved"; type a comment; press a number key; Submit with a missing required question → pop-up lists it with a jump link; complete, "Submit and next team" lands on the next team; viewport 600 px wide: tabs Document | Scores keep their scroll, bottom bar shows "x of y scored"; team (second context) resubmits → reviewer's My reviews shows Changed, the changed block is marked, Submit clears it; reviewer declares a conflict → team gone from list; host Status shows the pill and "Reopen review" on another reviewer's submitted review.
- [ ] **Step 3: Covering tests and lint only.** Node tests on the Windows host (`uv run pytest documents/tests/test_review_form_js.py documents/tests/test_review_layout_js.py documents/tests/test_portal_form.py -p no:cacheprovider`); the review test files of Tasks 1-9, the four route matrices, `core/tests/test_choosers_are_picklists.py`, the new browser test only (`tests/browser/test_review_flow.py`); `uv run ruff check . && uv run ruff format --check .`; `makemigrations --check`. **No full suite.**
- [ ] **Step 4: Dev-site click-through and screenshots.** Refresh the `rcj-test` env (migrate), update `docs/DESIGN.md` only if a new component pattern was introduced (two-pane/tab layout: one short paragraph), then as a reviewer-only user and as a host click through My reviews, a review page (scores, comment, Submit pop-up, previous/next), the Status "Open" view, reopen and conflict flows, at desktop 1440 px and phone 390 px. Save screenshots to `../ui-shots/review-*.png` (e.g. `review-my-reviews-1440.png`, `review-form-1440.png`, `review-form-390-document.png`, `review-form-390-scores.png`, `review-open-1440.png`). Fix what looks wrong.
- [ ] **Step 5: Commit** `test(review): matrices, browser flow and dev-site check`; push; update PR #536 body (reviewing section). Then stop at the gate below.

---

## User gate: manual check

Stop here. The user checks the dev site manually (using the screenshots and the click-through as a guide) and gives the go. Only after that:

- [ ] **Step 1:** Run the full suite once: `LTEST_DB=final sh ../rcj-ltest.sh -q --create-db`; node tests on the Windows host; ruff; `makemigrations --check`. Fix failures caused by the port.
- [ ] **Step 2:** Run the final whole-branch review; fix findings; commit, push.

---

## Self-Review

**Spec coverage:** 1 landing + home line → T2; 2 My reviews/Next to review/queue removal → T2; 3 prev/next/submit-and-next → T4; 4 panes, divider, progress → T3; 5 section links + outline → T3; 6 phone tabs/bar → T3; 7 inline files → T6; 8 comments → T1 (storage/endpoint) + T5; 9 range description, number keys, pop-up → T4; 10 drafts/retry → T1; 11 no cross-reviewer visibility → T1, T5 tests; 12 reopen + ask + email + log → T8; 13 auto-reopen, Changed, late → T7; 14 digest → T7; 15 removal warning → T8; 16 declared conflict → T8; 17 nothing to build; 18 no-write GET → T1; 19 retry → T1.
**Type consistency:** `ReviewRow/ReviewCard/rows_for/next_unfinished/neighbours` (T2) are used by T4 (`next_url`) and T8 (`conflict_declared_at` filter); `Review.reviewed_version/changed_at/reopened_at/conflict_*` (T1) used by T2 (state), T7, T8; endpoint names `review_save/review_submit` (T1) are the ones listed in T9; `reopen_reviews` (T7) used by T5's test.
**Proportion:** signatures, tests and copy only; no bodies.

**Rulings addendum:** the rulings are carried by Task 4 (range tooltip/switch; supersedes the "legend list and tooltips are replaced" wording of its Step 3), Task 8 (removal both ways via `sync_coverage`, in-app ask-to-reopen, organiser-only clear conflict), Task 9 (Open view) and Task 10 (matrices, browser flow, dev-site check); the route list in Task 10 Step 1 is extended by Step 1b. Where a task's older step text and a rulings step differ, the rulings step wins. Tasks 1-9 run only their own tests (no full suite).
