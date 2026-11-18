# Team portal redesign: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A tabbed team portal where team members fill in documents with per-question autosave, submit each document through a pop-up, see their open work, upcoming events and organiser files; surveys removed.

**Architecture:** Builds on `documents/portal.py`, `documents/submit.py`, `templates/portal/*` and the page components (`{% page_tabs %}`, `{% card %}`). The live draft is `Submission.answers` (+ files); a `SubmissionVersion` is written only on Submit and is what reviews, scores and Status read. New JSON endpoints: per-question save, file upload, submit, share toggle.

**Tech Stack:** Django 6, PostgreSQL, vanilla JS (Quill with a reduced toolbar), pytest, Playwright browser tests.

**Spec:** `docs/superpowers/specs/2026-11-13-team-portal-design.md` (authority; read the whole file including "Calls after the builder check").

## Global Constraints

- Portal access unchanged: contact sign-in (`core.team_contacts.linked_teams`), View as team (`documents.portal.can_view_as_team`), contact of another team → 404, anonymous → sign-in redirect before any lookup.
- Every write: `@locks_tournament`; View as team writes audited with `as_team` (existing `audit_context` use in `documents/submit.py`).
- Every new route in `core/tests/test_access_matrix.py`, `tests/test_urls.py`, `core/tests/test_archive_lock.py`.
- Reviewers never see drafts: review pages, review files, scores (`documents.scoring`), Status "Handed in", hub counts, Ranking read the newest `SubmissionVersion` / `Submission.submitted_at`, never `Submission.answers`.
- Editing rules: existing deadline (+ per-team override), `late_policy`, `late_penalty_percent`, per-team `enabled`. No new document settings. No "Opens at".
- Wording: Submit / Submit changes / Keep editing; "message" never "mail".
- Tests via `LTEST_DB=<name> sh ../rcj-ltest.sh -q <files>` (repo root; `--create-db` after migrations); covering tests per task; full suite once in Task 7. JS tests that shell out to `node`: run them on the Windows host (`uv run pytest <file> -p no:cacheprovider`), the Docker runner has no node.
- Commit and push after each task.

## Review Focus

1. Two browser tabs editing the same document: per-question saves never drop the other tab's answers; same question → later wins + "Changed by someone else" (Task 2 test `test_concurrent_saves_keep_other_questions`, Task 4 browser check).
2. A reviewer or the Ranking reading a draft: after Submit + later edits, review page and score show the submitted version only (Task 2 `test_review_reads_last_submitted_version`).
3. Deadline passes with "Closed at the deadline": autosave/submit POST after the deadline → refused (409 JSON with message), page read-only on reload (Task 2 `test_save_after_closed_deadline_is_refused`).
4. File upload over the size limit or wrong format: refused before storing, clear message (Task 2 `test_upload_rejects_wrong_format_and_size`).
5. Share toggle after the deadline on a closed document: allowed, no new version, not late (Task 5 `test_share_toggle_after_deadline`).

---

### Task 1: Remove surveys

**Files:** delete `documents/surveys.py`, `documents/templatetags/survey_tags.py`, `templates/surveys/`, `templates/portal/survey.html`, `templates/portal/_survey_card.html`, survey tests; modify `documents/models.py` (drop `Survey`, `SurveyAnswer`, `SurveyFileAnswer`, their audit registration), new migration `documents/00NN_drop_surveys.py`, `documents/urls.py`, `documents/forms.py`, `documents/portal.py`, `core/sports.py`, `core/nav_sections.py`, `core/context_processors.py`, `core/roles.py` (wording), `core/mail_models.py` (survey mentions), `rescue/management/commands/import_cms.py` (drop survey import if any), `templates/_sidebar.html`, route matrices, `docs/DESIGN.md` mentions.

- [ ] Step 1: Test `documents/tests/test_no_surveys.py::test_survey_routes_are_gone` (`NoReverseMatch` for `surveys:list`, `portal:survey`) and `test_sidebar_has_no_surveys` (no "Surveys" in a host's sidebar).
- [ ] Step 2: Run → FAIL. Step 3: Delete/modify as listed; `makemigrations documents`. Step 4: Run new tests + `documents/tests`, matrices `-k "survey or portal or documents"` → PASS; `makemigrations --check` clean.
- [ ] Step 5: Commit `refactor: remove surveys; documents cover them`; push.

### Task 2: Draft vs submitted, autosave and submit endpoints

**Files:** `documents/models.py` (per-question revision store, e.g. `Submission.answer_revisions` JSON `{question_id: iso-timestamp}`; keep `answers` as live draft), migration; `documents/submit.py` (split: `save_answer(submission, question_id, value, user)`, `upload_answer_file(...)`, `submit(submission, user) -> SubmitResult`, `required_missing(submission) -> list[question]`); `documents/portal_api.py` (new JSON views); `documents/urls.py`; readers switched to submitted data: `documents/review.py`, `documents/scoring.py`, `documents/submissions.py`, `documents/hub.py`, `documents/ranking_view.py`.

**Interfaces (produces):**
- `POST portal:answer` `/t/<slug>/team/<team_pk>/documents/<pk>/answer/` body `{"question_id", "value", "base_revision"}` → `200 {"saved_at", "revision", "conflict": bool, "current": value|null}`; `409 {"error"}` when not editable (deadline/closed/disabled/archived → archive keeps 423).
- `POST portal:answer_file` `…/answer-file/` multipart `question_id`, `file` → `200 {"name","size","url","revision"}`; `400 {"error"}` on format/size. `POST portal:answer_file_remove` `…/answer-file/remove/`.
- `POST portal:submit` `…/submit/` body `{"share": bool}` → `200 {"submitted_at","late","version"}` or `400 {"missing":[{"question_id","title","block_title"}]}`.
- `documents.submit.status_of(submission) -> {"key": "missing|draft|submitted|changed|late", "answered": int, "required": int}`.

- [ ] Step 1: Tests in `documents/tests/test_portal_drafts.py`: `test_autosave_keeps_draft_without_required_answers`, `test_autosave_creates_no_version`, `test_submit_refuses_missing_required_and_lists_them`, `test_submit_creates_version_and_sets_submitted_at`, `test_edit_after_submit_is_changes_not_submitted`, `test_review_reads_last_submitted_version`, `test_score_and_status_ignore_drafts`, `test_concurrent_saves_keep_other_questions`, `test_same_question_conflict_reports_current_value`, `test_save_after_closed_deadline_is_refused`, `test_accept_late_submit_marks_late_with_penalty`, `test_upload_rejects_wrong_format_and_size`, `test_contact_of_other_team_gets_404_on_endpoints`, `test_view_as_team_save_is_audited_as_staff`.
- [ ] Step 2: FAIL. Step 3: Implement; remove the old whole-form POST save path (portal document POST becomes read-only page + JSON endpoints). Step 4: PASS plus `documents/tests` review/scoring/submissions/ranking files and matrices `-k portal`.
- [ ] Step 5: Commit `feat(portal): drafts with per-question autosave; Submit creates the version reviewers see`; push.

### Task 3: Portal layout, Overview, Documents, Files, Schedule

**Files:** `templates/portal/base.html` (team layout: header + `{% page_tabs %}`, no staff sidebar, also for View as team with `_view_as_banner.html`), `templates/portal/{overview,documents,files,schedule}.html` (replace `home.html`, `cabinet.html`), `documents/portal.py` views, `core/models.py` or `documents/models.py` `FilesSeen(user, tournament, seen_at)` (or a `UserPreference` key; builder's choice, one row per user+tournament), migration, `core.team_schedule` for upcoming events.

**Interfaces:** routes `portal:home` (Overview), `portal:documents`, `portal:files` (rename of `portal:cabinet`; `portal:cabinet_file` stays for downloads), `portal:schedule`.

- [ ] Step 1: Tests `documents/tests/test_portal_layout.py`: tabs Overview·Documents·Files·Schedule in order; Overview lists to-do with "N of M submitted", upcoming events (a scheduled run/match/event in the next days appears), "N new files"; Documents rows show status keys from `status_of`; Files list newest first with "New" only for files newer than that user's last visit, and visiting Files clears it for that user only (second contact still sees New); View as team page has the banner and no staff sidebar (`side-section` absent).
- [ ] Step 2–4: FAIL → implement with `{% card %}` components → PASS (+ existing portal access tests).
- [ ] Step 5: Commit `feat(portal): tabs Overview, Documents, Files, Schedule`; push.

### Task 4: Document form page

**Files:** `templates/portal/document.html`, `static/js/portal_form.js` (autosave per question with delay, blur/visibility/beforeunload flush, conflict banner per question, outline ticks/counts, Sections dropdown on phones), `static/js/portal_upload.js` (choose → Upload → XHR progress → Replace/Remove), reduced Quill toolbar config (bold, italic, lists, link, image), widgets per type (select buttons ≤5 else dropdown, scale buttons, searchable team picker for choice, URL + Open ↗, word count for ranged text), user setting `portal_autosave_seconds` ∈ {1,3,5,10} default 5 stored via `UserPreference`, endpoint `POST portal:autosave_setting`.

- [ ] Step 1: Tests: page renders outline with one entry per block and counts; reduced toolbar config present; autosave setting endpoint stores 1/3/5/10 and rejects 7; JS node test `documents/tests/js/portal_form.cjs` (debounce uses the setting; flush on blur; conflict response shows the banner on that question only).
- [ ] Step 2–4: FAIL → implement → PASS; browser check (Task 7 adds the Playwright flow).
- [ ] Step 5: Commit `feat(portal): document form with outline, autosave and per-type widgets`; push.

### Task 5: Submit pop-up, Share, deadline warnings, read-only at deadline

**Files:** `templates/portal/document.html`, `static/js/portal_submit.js`, `POST portal:share` `…/share/` `{"public": bool}`.

- [ ] Step 1: Tests: share toggle allowed after a closed deadline (`test_share_toggle_after_deadline`: no version, not late); pop-up data (missing list from server, "until <deadline>" text, late note when accept-late); warnings schedule at 15/10/5/2 min from server time (JS test with a fake clock); at deadline the page switches to read-only and keeps unsaved text in a copy box (JS test).
- [ ] Step 2–4: FAIL → implement (shared `rcj.dialog`) → PASS.
- [ ] Step 5: Commit `feat(portal): Submit pop-up, share switch and deadline warnings`; push.

### Task 6: Organiser side

**Files:** `documents/submissions.py`, `templates/documents/submissions.html` (status: Missing / Draft · x of y answered / Submitted / Submitted · changes not submitted / Late; Status filter options updated), hub "Handed in" counts from `submitted_at`.

- [ ] Step 1: Tests: Status row for a draft shows "Draft · 3 of 26 answered"; filter "Handed in" excludes drafts; hub count excludes drafts.
- [ ] Step 2–4: FAIL → implement → PASS.
- [ ] Step 5: Commit `feat(documents): Status shows drafts and unsubmitted changes`; push.

### Task 7: Matrices, browser flow, full suite

- [ ] Step 1: Route matrices/reachability complete for all new routes; remove survey entries.
- [ ] Step 2: Playwright `tests/browser/test_portal_flow.py`: contact signs in, fills two sections (autosave indicator), uploads a PDF with progress, Submit with missing required → list, completes, Submit → Submitted; second browser context edits another section concurrently; staff View as team sees team layout.
- [ ] Step 3: Full suite once (`LTEST_DB=final sh ../rcj-ltest.sh -q --create-db`), node tests on Windows host, ruff; fix port-caused failures.
- [ ] Step 4: Rebuild/refresh `rcj-test` env (migrate), click through as Line Runners; commit, push; update PR #536 body (portal section).
