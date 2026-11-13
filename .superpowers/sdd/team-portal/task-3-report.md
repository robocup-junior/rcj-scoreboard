# Task 3 report: Portal layout, Overview, Documents, Files, Schedule

## Implemented
- `templates/base.html`: `app_class`, `nav_toggle`, `sidebar` blocks (default unchanged).
- `templates/portal/base.html`: team layout, no sidebar/trail/jump, banner, header, `{% page_tabs %}` (Overview · Documents · Files · Schedule). `document.html` now extends it (tab Documents).
- Views: `TeamPortalHomeView` (Overview: To do + "N of M submitted", Handed in, "N new files", Coming up = next 5 of `core.team_schedule` upcoming), `TeamPortalDocumentsView`, `TeamPortalScheduleView` (portal.py), `TeamFilesView` (cabinet.py; replaces `TeamCabinetView`). Routes `portal:documents`, `portal:files` (was `portal:cabinet`), `portal:schedule`; `portal:cabinet_file` unchanged.
- `document_rows(team)` in portal.py: one row per document that is on, `status_of` per Submission (no row created), action Start/Continue/Open/View.
- "New" per person: `UserPreference` key `portal_files_seen` (user+tournament), written on opening Files (not on an archived tournament). No migration.
- Removed `home.html`, `cabinet.html`, `_cabinet_card.html`, `_item_cards.html`, `team_documents` filter. Calendar POST redirects to the Schedule tab. CSS in `team-workspace.css`.
- Matrices: portal:documents/files/schedule added (access matrix, archive lock, urls); `portal:cabinet` entry removed from reachability UNLINKED_FOR_CALLERS; `portal:cabinet_file` reason text now names files.html. Main's `portal:answer_file` reachability edit kept.
- Existing tests moved to the new pages (test_portal, test_documents_portal, test_step4_review_fixes).

## Tests
New `documents/tests/test_portal_layout.py` (7 tests): tab order, to-do counts, drafts not submitted, upcoming run, documents statuses, Files newest-first and New per person, View as team banner without `side-section`.
Run: `LTEST_DB=p3 sh ../rcj-ltest.sh -q <portal, matrix, archive_lock, reachability, urls, crawl files>`; last full covering run before the final two fixes: 906 passed, 2 reachability failures (portal:document link from Overview when everything is handed in) — fixed by the "Handed in" card; re-run result is in the final message.

## Browser
Screenshots `../ui-shots/portal-{overview,documents,files,schedule}-1440.png`, `portal-{overview,documents,schedule,files}-390.png` (View as team, Line Runners). Sidebar absent, banner present. Page width at 390px 397 (7px overflow, topbar test-mode strip, pre-existing).

## Concerns
- Overview "To do" lists open optional documents too (Optional pill) after required ones; progress counts required only.
- Files "New" for staff viewing as team is tracked on the staff user.

## Final run
`LTEST_DB=p3 sh ../rcj-ltest.sh -q documents/tests/test_portal_layout.py core/tests/test_reachability.py core/tests/test_archive_lock.py -k "portal or reachab"`: 35 passed, 41 xfailed. Earlier wide run (portal, matrix, urls, crawl, drafts, view-as-team files): 906 passed with only the reachability failure fixed afterwards. Ruff clean.

## Fix round 1
- View as team no longer writes the files-seen mark; the mark is now per user+team (`portal_files_seen:<team_pk>`); one helper `portal.files_for_visitor(team, user)` serves Files and Overview (old `files_seen_at`/`new_files` removed).
- Tests added: first visit all New, contact of two teams, no row for View as team / archived tournament.
- Run: `LTEST_DB=p3 sh ../rcj-ltest.sh -q documents/tests/test_portal_layout.py documents/tests/test_portal.py core/tests/test_archive_lock.py -k portal`: 56 passed. Ruff clean.
