# Task 5 report: Submit pop-up, Share, deadline warnings, read-only at deadline

## Implemented
- `POST portal:share` (`portal_api.ShareView`, `{"public": bool}`): allowed after a closed deadline (`load(when_closed=True)`), a team switched off is still refused; sets only `Submission.public` (no version, never late). Route + matrix entries were already swept into AnswersTab's commit 9e134538.
- `portal:submit` accepts `{"check": true}`: returns `{"missing": [...]}` without submitting (the pop-up's server list).
- `DocumentFormView` context: submit/share URLs, deadline ISO, server time, `closes_at_deadline` (closed policy, not for staff).
- `templates/portal/document.html`: data attrs, deadline banner, copy box, Share switch + "Submitted <time> · changes not submitted" note in the bar, live Submit button.
- `static/js/portal_submit.js`: Submit dialog via `rcj.dialog` (missing list with links, Submit disabled; else "until <deadline>", late note, Share tick; Submit / Submit changes / Keep editing); share switch; warnings at 15/10/5/2 min from server time (red from 5, sticky); at the deadline the page closes (closed policy).
- `portal_form.js`: `plainText` (conflict preview now plain text from HTML, entities decoded, truncated), `createCloser` (collect unsaved, stop, lock, show copy box), `saver.stop/savedValue`, `close()`; fixed a Task 4 bug: `saver.flushAll` used `this.flush` and threw when called unbound (Submit's flush hit it).
- CSS in `team-workspace.css`.

## Tests
- `documents/tests/test_portal_drafts.py`: share after closed deadline, bad body / switched off, staff audit as team, check mode, page data attrs, read-only page keeps share switch.
- `documents/tests/js/portal_submit.cjs` + `test_portal_form.py`: fake-clock warning schedule, dialog texts, closer order + copy text, preview plain text, unbound flushAll.
- Updated the Task 4 placeholder assertion (Submit no longer disabled).

## Browser (dev site, 1440 and 390)
Verified: missing list + link, ready dialog, submit with Share tick, "Submit changes" after edit, share toggle persisted, 15/10/5 warnings (red), accept-late text, closed deadline for a contact (mentor, team 3): read-only, unsaved text in the copy box. Screenshots: `../ui-shots/portal-submit-{missing,ready,done,warning,closed}-1440.png`, `portal-submit-{warning,dialog}-390.png`. Dev data touched: doc 9 deadline restored to none/accept_late/0; team 2 and 3 doc 9 now have submitted versions.

## Concerns
- `documents/portal.py` has a pre-existing ruff SIM105, not mine.

## Fix round 1
- `rcj.dialog.ask`: new options `modal` (showModal) and `actionDisabled` (set before focus, focus goes to Cancel, `accept()` refuses a disabled action, so Enter can no longer submit a blocked dialog).
- `portal_submit.js`: Submit dialog is modal; Submit is no longer disabled while the dialog is open (focus returns to it after Keep editing / Escape); after a successful submit focus moves to the Share switch when the button goes off; "(... your time)" rendered; deadline watch has `resync()` run on `visibilitychange` (recomputed from the server offset).
- `portal_form.js`: copy box textarea is focused and selected.
- Tests: node fake-clock test for resync after sleep (`afterSleep == [10, "deadline"]`), `uv run pytest documents/tests/test_portal_form.py -p no:cacheprovider` -> 16 passed. Dialog focus/guard checked in the browser with keyboard only: blocked dialog opens modal with focus on Keep editing, Enter/Escape close it and focus returns to Submit; ready dialog opens on Submit, Escape returns focus to Submit.
