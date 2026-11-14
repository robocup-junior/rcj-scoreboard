# Audit C: templates and front-end (feat/documents-port vs origin/main)

Method: whole-tree greps (templates, JS, CSS, py, tests). Checked: every template in documents/, portal/, cabinet/, components/, team/ is `include`d/`extends`d/rendered somewhere; every `static/js/*.js` is referenced; templates/materials/ and templates/rescue/ document/survey/cabinet templates are gone (no stale refs to `materials_hub.js`, `rescue_team_access_filter.js`, `team-access-note`, `portal-link-field`, `data-copy-portal-link`, `private_portal_url`, `account_portal_url`, `regenerate_url`). Components `{% card %}` / `{% page_tabs %}` are used everywhere DESIGN requires. Line numbers are on the branch HEAD.

Ranked. S = SAFE-REFACTOR, B = BEHAVIOUR.

## 1. [B, bug, P1] Session expiry silently marks team-portal answers and Submit as saved
`static/js/portal_form.js:93-95` (`createAutosave` `res.status === 200`), `portal_form.js:439-454` (send), `portal_submit.js:143-157` (`post`) and `:345`, `portal_upload.js:126`/`:152-166`.
`TeamPortalMixin.dispatch` (`documents/portal.py:204`) answers an anonymous POST with a 302 to the login page. `fetch` follows it and gets the login page as a 200 HTML body. `res.json()` fails, so `data` becomes `{}` and `status` stays 200. The autosave then records a "save": `q.revision = undefined`, `q.saved = sent`, `on.saved` calls `clockTime(undefined)`. The status bar says saved, but nothing reached the server. Submit does the same: `res.status === 200`, then `submittedAt = undefined`, and the page shows submitted. The comment at `portal_form.js:110` says expired sessions are retried, but only 401/403 are handled, and these never occur because of the redirect.
`review_form.js:67` already handles this: `if (res.redirected) return { status: 401, data: {} }`.
Fix: add the same `res.redirected` → status 401 mapping to the portal's `send`, to `post` in portal_submit.js and to the remove call in portal_upload.js. Best done once in the shared helper from finding 3.

## 2. [B, bug, P2] Review autosave treats a CSRF 403 as "you are no longer assigned" and stops saving for good
`static/js/review_form.js:64`: `if (res.status === 403) return { status: 409, data: { error: NO_LONGER } }`.
Django's CSRF failure (an expired token, a rotated session cookie) is also a 403, and its body is HTML. `createAutosave` turns the 409 into `stopped = true` plus `refused`, so `closed = true` and the page says "you can no longer review this team (reload)". Any further score is lost. The portal form handles the same status as a retryable "auth" failure (`portal_form.js:114`). The server's own 403 for "not assigned" comes from `PermissionDenied` (`documents/review.py:123,125,278`).
Fix: only map 403 to NO_LONGER when the response is JSON (`res.headers.get("content-type")` starts with `application/json`). Otherwise return `{status: 403, data: {}}` so the shared retry path ("auth") applies. Alternatively make the server's 403 carry a JSON `error` and test for that.

## 3. [S] One JSON-POST/CSRF helper instead of six hand-rolled copies
- `getCookie` is copied into `portal_form.js:289`, `portal_submit.js:137`, `portal_upload.js:11` and `review_form.js:150`. Older copies exist in `rich_text_editor.js:100` and `match_results_entry.js:11`.
- The `fetch(..., {method:"POST", credentials:"same-origin", headers:{Content-Type, Accept, X-CSRFToken}, body:JSON.stringify})` plus `res.json().catch(()=>({})).then(d=>({status,data}))` block appears in `portal_form.js:439` (answer), `portal_form.js:627` (delay setting), `portal_submit.js:143`, `portal_upload.js:152`, `review_form.js:44-69`.
- `rcj.csrf()` (`static/js/rcj.js:13`, reads the `<meta name="csrf-token">` that `base.html:7` renders on every page, and portal/base.html and the review pages extend it) already exists, and `rcj.js` also has a JSON POST helper near `rcj.js:383`.
Fix: delete the four `getCookie` copies and use `window.rcj.csrf()` (called at send time, because rcj.js is `defer`red). Add one `postJson(url, body, {keepalive})` that returns `{status, data}` and maps `res.redirected` to 401 (this fixes #1 once), and use it in all five call sites. `review_form.js` keeps its `buildSend` wrapper only for the 403/423 mapping from #2.

## 4. [S] `document_builder.js` and `review_builder.js` are near-copies and must change together
Identical verbatim: `uid()` (`document_builder.js:29` / `review_builder.js:33`), `linkLabels` + `labelSeq` (`:80` / `:79`), `moveItem` (`:95` / `:94`), `render()`'s empty-state and block loop (`:538` / `:251`), the `addBlockBtn` handler, `showJsonMode` (`:586` / `:286`), the whole JSON toggle with the `isObject`/`loadable` check (the comment in both says "Same rule as `_builder_can_load`", `:595-632`), and the form-submit handler that writes the `data-editor-mode` / `data-rubric-editor-mode` field. That is roughly 120 duplicated lines, and a fix to the JSON-fallback rule has to land in both.
Fix: extract `static/js/builder_common.js` (uid, linkLabels, moveItem, a `mountJsonToggle({root, serialize, normalize, setBlocks, render, modeInput})`) and load it before both in `documents/editor.html:104-105`. Keep `document_builder.js` as the question editor, since it has the choice/import dialogs.
The two block templates repeat each other the same way: the `data-block-template` / `data-review-block-template` card in `_block_builder.html:122-144` and `_review_builder.html:70-92` are identical apart from one button label. Fix: one `_builder_block.html` include with a `add_label` parameter.

## 5. [S] Dead `data-*` hooks (no JS, CSS, template or test reads them)
Whole-tree grep finds no reader for:
- `data-deadline-past`: `_deadline_buttons.html:9`
- `data-rubric-points`: `_review_builder.html`
- `data-status-selection`: `submissions.html`
- `data-unassigned-documents`: `reviewers.html`
- `data-block-head`, `data-block-card`, `data-question-card`, `data-option-row`: `_block_builder.html`
- `data-levels-editor`: `_review_builder.html:60`
- `data-bar`: `portal/document.html:220`

(`data-deadline-shortcut`, `data-view-as-banner` and `data-review-bar` are read only by tests, so they stay.) Fix: delete the attributes. Also stale text: `team_access_filter.js:2-3` comment says the League pick list filters rows, but the script only handles the name search box.

## 6. [S] Two copies of the deadline-shortcut buttons, one using inline `onclick`
`templates/documents/hub.html:21-23` (`data-shortcut`, handled by `document_hub.js:132-138`) and `templates/documents/_deadline_buttons.html:5-8` (`data-deadline-shortcut`, a ~300-character inline `onclick` string that sets `#id_deadline_zone` and the input and dispatches `change`) render the same `deadline_shortcuts(tournament)` list. This is the only inline event handler in documents/, portal/, cabinet/ and team/. The hub's bar already has working JS.
Fix: keep the JS approach. Give `_deadline_buttons.html` a delegated handler in `document_hub.js` or `editor_tabs.js` (read `data-value`, `data-zone`, `data-input-id`), drop the `onclick`, and have `hub.html` include the partial (or a shared `deadline_shortcut_buttons` tag) instead of the loop.

## 7. [S] `picklist.js` falls back to `form.submit()`, which DESIGN.md forbids
`static/js/picklist.js` `submitForm` (new in this diff): `if (form.requestSubmit) form.requestSubmit(); else form.submit();`. DESIGN.md "Filters and tables" says filter JS "ends in `form.requestSubmit()`, never `form.submit()`", because `tab_swap.js` only intercepts the `submit` event, and `form.submit()` fires none, so it does a full reload and drops focus. All supported browsers have `requestSubmit`. Fix: call `form.requestSubmit()` only (the old `close()` code had the same fallback; the cutover should drop it).

## 8. [S] Per-page localStorage key builders duplicated
`cards_remember.js:11-14` (`"card:" + pathname + "?sport=" + sport + ":" + id`) and `table_sort.js:45-48` (`"sort:" + pathname + "?sport=" + sport + ":" + id`) build the same key from the same parts. Each also repeats its own try/catch get/set. `review_layout.js:49-64` has `remember`/`recall` with the same try/catch, and `review_form.js:158-166`, `todo_panel.js` and `nav.js` each have their own too. Fix: add `rcj.store.key(prefix, id)` / `rcj.store.get/set` in `rcj.js` and use it in these scripts. Low value on its own, but any change to the "per page + sport" rule (DESIGN promises it for cards and tables alike) now needs edits in two files.

## 9. [S] Team-access table has its own hand-rolled filter, outside the saved-filter bar
`templates/documents/teams.html:28-37` + `static/js/team_access_filter.js`: a bare `<form class="panel-body">` with one text box, a `<noscript>` Filter button, and a client-side row hide. It uses `id="filter-q"`, the same id as `cabinet/_filter_controls.html:4`. The count reads "n / total" (`team_access_filter.js:30`), while DESIGN requires `count_label` ("12 of 30 teams") in the bar. The filter is not saved per user and has no chips or Clear link. The reason (rows are live forms; a swapped page would lose edits) is real, but it is not stated in DESIGN as an exception.
Fix: either document the exception in DESIGN.md "Filters and tables", or use `_saved_filter_bar.html` with `live=1` and let `tab_swap.js` do it (B). The smallest fix is the doc line plus changing the count text to the `x of y teams` form.

## 10. [S] Right-align rule is applied two ways inside the same templates
DESIGN.md:325 prescribes `style="text-align:right"`. The branch uses it in `my_reviews.html:15,30`, `reviewers.html:108,128`, `teams.html:51,62`, `cabinet/folder.html:24,29,58,71` and uses `class="text-end"` in `submissions.html:21,44`, `answers.html:31`, `ranking.html:28-29`, `reviewers.html`. Both render the same. Fix: pick one (`text-end` is Bootstrap, already used by 3 of the new tables and by `staff/roles.html`), apply it to all, and change the DESIGN line. It also removes 11 inline styles.

## 11. [S] Four copy-pasted "Document" select blocks across filter partials
`_answers_controls.html:3-8`, `_status_controls.html:3-8`, `_reviewer_status_controls.html:3-8` and `_reviewers_controls.html:3-8` each render `<label>Document</label><select class="form-select form-select-sm{% if x %} set{% endif %}" ...><option value="">All documents</option>{% for name in names %}...`. Same for the Team/Name search input in `_ranking_controls`, `_status_controls`, `cabinet/_filter_controls` and `_type_filter_controls`. Fix: add `_filter_select.html` and `_filter_search.html` includes (label, id, name, value, options), and keep the partials as lists of includes. Optional; only worth it if more filters are coming.

## 12. [S] Inline styles in the builder templates that CSS already covers
`_block_builder.html:62,84,114,126-129` and `_review_builder.html:74-77` repeat `style="max-width:20rem"`, `width:5.5rem`, `white-space:nowrap`, `font-size:.8rem`. `rcj-theme.css` already defines `.doc-weight { width: 5.5rem }`, and the block header markup exists twice (see #4). Fix: move the sizes to two classes (`.builder-title`, `.builder-weight`) in rcj-theme.css when merging the templates. Also `team/list_all.html:31` (`list-style:none`) and `team/import_upload.html:20,27` have inline styles that predate this branch (not counted).

## 13. [S] The review page loads the 693-line team-portal script for one function
`documents/review_form.html:196-197` loads `portal_form.js` (Quill, uploads, outline, notes, delay select) only so `review_form.js:209` can call `PortalForm.createAutosave`. Fix: move `createAutosave` (portal_form.js:33-190, no DOM use) into `static/js/autosave.js` (the node `module.exports` branch stays), load it from both pages, and drop `portal_form.js` from the review template. `portal_form.js` exports `createNotes`, `createCloser`, `formatUnsaved`, `plainText`, `init` for tests only, and only `preview` appears in `documents/tests/test_portal_form.py`/`test_review_form_js.py`; check those exports against the node tests before trimming them.

## 14. [B, low] Several new tables are not sortable although DESIGN says every table is
`<table data-sortable id>` is on answers, ranking and the submissions hand-in table only. Plain tables: `submissions.html:64` (reviewer status), `reviewers.html:58,106`, `review_overview.html:62` (scores of every reviewer), `my_reviews.html:13`, `teams.html:43`, `cabinet/folder.html:23,50`, `hub.html:49`. DESIGN.md: "Every filtered list and every table behaves the same way ... Sortable columns are `<table data-sortable id>`". Reviewer-status and reviewer-scores are the two where sorting matters (dozens of reviewers). Fix: add `data-sortable id="..."`, `data-sort-type="text"` on name columns and `data-sort-value` on numeric cells to those two first; others are optional.

## 15. [S] `ranking.html` collapsible cards do not set `remember`/`id`; `answers.html`, `my_reviews.html` and `hub.html` do
`ranking.html:13` (`collapsible=True` with no id), so the open/closed state is lost on reload while neighbouring pages keep it. Fix: add `id="rank-"|add:abbrev remember=True`.

## Notes (checked, no finding)
- `is-saved` / `is-failed` in `team-workspace.css:262-263` look unused but are built dynamically (`portal_form.js:388`).
- `data-uploading` is set in `portal_upload.js:97` and read in `portal_form.js:656`: live.
- No orphan templates, no orphan JS files; added CSS classes (`doc-*`, `vote-*`, `card-*`, `portal-*`) all have template users.
- Old fbar CSS rules were removed with the new bar; nothing left referencing the removed `data-filter-submit` variant except the non-live branch of `_saved_filter_bar.html`, which is still used.

---
# Slice RC result (wave 1)

Done (commits on feat/documents-port):
- C1 + C2 + C13: `8220f3f5`. New `static/js/autosave.js` (`createAutosave` moved out of portal_form.js, plus `postJson`, which maps a redirect to 401). Portal form, delay setting, submit/share, upload remove and the review save/submit all use it; the portal shows "Not saved: sign in again" (submit/share/upload/remove show a sign-in message too; XHR upload treats a 200 without a file name as session ended). Review: only a JSON 403 means "no longer assigned"; an HTML (CSRF) 403 is retried as "sign in again". review_form.html no longer loads portal_form.js. Node tests updated and extended (expired session never records a save; CSRF 403 retried).
- C3: `8220f3f5` + `29179bf2` (all six getCookie copies gone; `rcj.csrf()` / `postJson`).
- C4, C5, C6, C12: `560ccf62`. `builder_common.js` (uid, linkLabels, moveItem, block list, JSON toggle); `_builder_block.html`; builder size classes in rcj-theme.css; dead data hooks removed; deadline shortcuts have no inline onclick (delegated handler in editor_tabs.js, `data-input-id`). The hub's own shortcut bar was left as is: it fills three fields, not the editor's one input, and B6 (hub shortcut warning) is a user decision.
- C7: `fd7c4660`. C8: `81942493` (`rcj.local.key/get/set`; used by cards_remember, table_sort, nav, review_layout, review_form; node test loads rcj.js).
- C9 (count text only), C10, C14 (reviewer status), C15: `3ac8f615`.

Skipped:
- C11: the `test_choosers_are_picklists` allow-lists key by template and field name and "grow only with the user's OK"; shared `_filter_*` includes would add `{{ name }}` entries. Tried, reverted.
- C14 review_overview table: multi-`<tbody>` matrix with row groups; table_sort only sorts the first tbody. Not sortable. Other optional tables untouched.
- C8 todo_panel.js: it is deferred before rcj.js on the dashboard; left alone.
- DESIGN.md (owned by RE): the right-align line (now `class="text-end"`, ical/links.html still has inline style, outside scope) and the team-access table's client-side filter exception still need a DESIGN.md edit.

Tests: node (portal_form, review_form_js, review_layout_js, portal_submit) and LTEST_DB=rc: test_documents_submissions, test_ranking_tab, test_team_access_filters, test_cabinet, test_my_reviews, test_review_config_roster, test_choosers_are_picklists (fails only for the reverted C11 attempt, now removed), test_documents_deadlines, test_editor_flow, test_answers_tab. Browser on :8001: builders (add/JSON toggle/move, rubric too), deadline shortcut, portal autosave + expired-session message, submit dialog, upload + remove, review page score save and range switch: all OK, no console errors.
