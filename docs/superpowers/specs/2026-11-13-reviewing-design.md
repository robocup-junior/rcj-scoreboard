# Reviewing: design (2026-11-13)

Decisions from the grilling session with the user on 2026-11-13. Builds on the documents port and the team portal (`2026-11-13-team-portal-design.md`): reviews read only the newest **submitted** version, never a draft. Built in PR #536 (user decision: one PR for the documents feature).

## Today (facts, see `documents/review.py`)

- Sign-in goes to `/`; reviewers get a "My reviews" sidebar link (`core/context_processors.py`).
- `MyReviewsView`: one card per league, one button per document, no counts. `ReviewQueueView`: per-document team list (Not started / Draft / Submitted).
- `ReviewFormView`: submitted answers left, rubric right (side by side only at ≥992 px, one page scroll); per-click autosave (`static/js/review_autosave.js`), no retry; Submit requires every required question scored, then the review is locked for good.
- `Review.scores` is numeric only. Files are download-only (`ReviewFileServeView`). No previous/next team.
- Bugs: opening the form (GET) runs `get_or_create` for Submission and Review, also for teams that never submitted; autosave errors are not retried.

## Decisions

### Landing and My reviews
1. A user whose **only** role is reviewer lands on My reviews after sign-in. Anyone with more roles keeps the start page, which shows "You have N reviews to do" per tournament, linking to My reviews.
2. **My reviews is the one to-do page**: a card per document (league, "3 of 8 done"), team rows inside with Not started / In progress (x of y scored) / Submitted / **Changed**, and Start / Continue / View. A "Next to review" button opens the first unfinished team. `ReviewQueueView` and its template go away.

### Review page
3. **Previous / Next team** and **Submit and next team** (skips submitted teams), in My reviews order.
4. **Desktop**: two independently scrolling panes, document left, rubric right, with a draggable divider whose position is remembered per person; progress line "12 of 18 scored".
5. **Section link by name**: a rubric block links to the document block whose title matches after normalising (case, leading numbering like "2.", punctuation, whitespace). Focusing/opening a linked rubric block scrolls the document pane to that section and highlights it. No match: no scroll. The document pane always has a section outline.
6. **Below ~992 px**: two tabs, Document | Scores, each keeping its scroll position; sticky bottom bar with progress and Submit.
7. **Files**: PDF inline (browser viewer) and video inline (HTML5 player) in the document pane, Download link kept; other types download-only. Served from the submitted version's file (existing `review_file` with `inline` disposition).
8. **Comments**: optional comment per rubric block plus an optional overall comment. Visible **only to organisers** (not to other reviewers, not to teams; team feedback is a later decision). Autosaved like scores.
9. **Scoring**: score buttons stay; the chosen range's description shows under it; number keys score the focused question; Submit opens a pop-up listing unscored required questions with jump links (same pattern as the portal Submit).
10. **Drafts**: every score and comment autosaves (with retry/backoff like `portal_form.js`); the review stays In progress until Submit, and the reviewer can leave and continue later.
11. Reviewers never see other reviewers' scores or who else reviews a team.

### After submit
12. **Reopen is organiser-only**: "Reopen review" per reviewer on the Status page (reviewer details of a team). A submitted review shows "Need a change? Ask an organiser to reopen it", which sends the organisers a message naming team and document. Reopening emails the reviewer and sets the review back to In progress (scores kept). Logged.
13. **A team submits a newer version** (also late): every submitted review of that submission reopens automatically, keeping its scores and comments. Blocks whose answers changed between the reviewed version and the new one are marked **Changed** in the document pane (no old/new text, no diff). My reviews and the home line show a "Changed" badge. The review page shows "submitted late" when the version is late.
14. **Notification**: one email per reviewer at **23:59 tournament time**, only if any of their teams changed that day, listing team, document, time and link. Planned and sent by the existing notifier pass (`send_due_notifications`, `core/notifications/passes.py`); idempotent per reviewer and day.

### Organiser side
15. **Removing a reviewer**: their scores drop out (as today), with a warning before removing: "N submitted reviews will no longer count".
16. **Conflict declared by the reviewer**: "I have a conflict with this team" link on the review page, with a short reason. The team leaves the reviewer's list, their scores for it stop counting, and Status shows a "Conflict declared" pill with the reason; the organiser can reassign.
17. No reviewer deadline. No reviewer instructions text.

### Fixed regardless
18. Opening a review page writes nothing: Submission/Review rows are created on the first save, and only for teams with a submitted version.
19. Review autosave retries with backoff and shows an honest status (as in the portal).

## Data (expected)

- `Review`: `comments` JSON `{block_id: text, "overall": text}` (organiser-only), `reviewed_version` FK to `SubmissionVersion` (what was submitted against), `reopened_at`, `conflict_reason`/`conflict_declared_at` (or a separate model; implementer's call with tests).
- Changed blocks: computed by comparing answers of `reviewed_version` and the newest version per block; no stored diff.
- Divider position and tab: per-person, in localStorage (like `cards_remember.js`).
- Digest bookkeeping: a per-reviewer, per-day sent marker in the notifier's existing tables.

## Out of scope

- Showing feedback to teams; reviewer deadline; reviewer instructions; diff of old/new answers.
