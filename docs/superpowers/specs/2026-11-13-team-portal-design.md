# Team portal redesign: design

Date: 2026-11-13. Branch `feat/documents-port` (follows the documents port, PR #536). Decisions by the user in conversation; builder's calls are marked.

## Intent

Teams hand in their documents through the portal. Today it is hard to use: saving a partly filled form fails on required fields, each text question carries a full word-processor toolbar, a long paper is one huge page with one Save at the bottom, files from organisers are unreachable when the Cabinet is empty, and View as team wraps the portal in the staff sidebar. Goal: a clear, pleasant portal where team members fill in forms over several sessions without losing work, submit each document deliberately, and find everything the organisers gave them.

Non-goals (later PRs): a public collection of shared hand-ins, document groups. Surveys are removed in this PR (see the last section).

## Approaches

1. **Build on the existing portal views (chosen).** `documents/portal.py`, `documents/submit.py`, `templates/portal/*`, the shared page components (`{% page_tabs %}`, `{% card %}`, filter bar). Add JSON endpoints for per-question autosave and Submit, and a submitted-version pointer.
2. Single-page JS app for the portal. Rejected: a second UI stack beside Django templates.
3. Keep whole-form POST, add a hidden periodic form submit as "autosave". Rejected: overwrites concurrent edits, fights required-field validation.

## Layout (team side)

- Header: team name, league; tabs **Overview · Documents · Files · Schedule** (`{% page_tabs %}`), cards for content.
- **Overview:** To do (progress "N of M submitted", rows with status and Start/Continue), **upcoming events** of the team (next runs/matches/appointments from `core.team_schedule`), "N new files from organisers" linking to Files.
- **Documents:** every document of the team (on, enabled for the team) as rows: name, requirement, status, deadline, action. Each has its own Submit and deadline.
- **Files:** one plain list of the Cabinet files the team may see (own team, league, sport, Everyone), newest first: name, date, size, **New** badge. No From column, no "Used in". Download only. "New" is **per person**: files added since that user last opened Files.
- **Schedule:** the existing schedule and calendar link.
- **View as team:** exactly the team layout (no staff sidebar) plus the existing yellow banner with Back link.

## Filling in a document

- One page with a **sticky section outline** (block titles, tick when all required answers of the block are filled, count "2/4"; jumps to the section). Phones: a "Sections" dropdown. Sticky bottom bar: save status + **Submit…**.
- **Autosave per question**: only changed questions are sent. Text: after the user's delay; any field also saves on blur, before leaving/hiding the page and before Submit; a failed save shows a warning and `beforeunload` prompts. Status "✓ Saved 10:42".
- **Autosave delay**: per-person setting 1 / 3 / 5 / 10 s, default 5, shown beside the save status ("Autosave: 5 s ▾"), stored with the user's preferences (like saved filters). No "Off".
- **Concurrent editors**: per-question saves; if a question changed on the server since this page loaded it, the later save wins and the person who saved sees "Changed by someone else" on that question with "Use theirs" (reload their answer) or "Keep mine". (Builder: track a per-question revision/updated-at in the answer store.)
- **Drafts** never need required answers. Required checks run only on Submit.
- **Question widgets**: text = light editor (bold, italic, bullet/numbered list, link, image) with a word count when the title gives a range; file/picture/pdf/video/zip = choose file → **Upload** button → progress bar → name, size, Replace, Remove (formats and size limit shown and checked before upload); URL = one field + "Open ↗"; select = buttons up to 5 options, else dropdown; scale = numbered buttons; choice/team vote = searchable team list with tick boxes, "Pick up to N"; explanationOnly = text. Required = red asterisk.

## Submit

- Each document has its own Submit. Any signed-in team member (mentor or member) may edit and submit.
- **Submit pop-up** (shared rcj dialog): if required answers are missing, lists them with links and Submit is disabled; else "Reviewers see this version once you submit." plus when it can still be changed (e.g. "until Mon 23 Nov 23:59 AoE (Tue 12:59 your time)"), the **Share** tick box, buttons Keep editing / Submit.
- **After submitting**: reviewers keep seeing the **last submitted version**; later edits are a draft ("Submitted Mon 14:02 · changes not submitted") until **Submit changes**. Every submit is a `SubmissionVersion`. A team that never resubmits keeps its last submitted version.
- Editing rules use the existing document settings, nothing new: before the deadline teams may reopen and resubmit; after it "Closed at the deadline" = read-only, "Accept late" = editable and submit marked late with the penalty. Per-team deadline and Enabled (Team access) apply.
- **Never submitted by the deadline** = Missing (drafts are not handed in automatically).
- **Deadline warnings** while the form is open: banner at 15, 10, 5, 2 minutes (red and sticky from 5), from server time. Text when something is unsubmitted: "15 minutes left. Only submitted answers count: press Submit before <deadline> (<local>)."; when all is submitted: "…Your submitted version counts; changes after the deadline are not kept."; with accept-late: "After the deadline you can still submit, marked late with a N% penalty."
- **At the deadline** (closed policy): autosave stops, page becomes read-only, unsaved text stays visible to copy.

## Share with other teams

- Tick box "Share this hand-in with the other teams of the tournament" in the Submit pop-up and as a switch on the document page, **editable any time, also after the deadline and when the form is read-only**; it only sets `Submission.public` (no new version, never late). Staff see it in Team access's Public column. The shared collection is a later PR.

## Organiser side

- Status shows **Draft · x of y answered**, **Submitted**, **Submitted · changes not submitted**, **Late**; staff open drafts read-only via View as team. **Reviewers never see drafts**: review pages read the last submitted version.

## Constraints

- Reuse main's/branch helpers: page components, saved preferences (`UserPreference`), `core.archive.locks_tournament` on every write, audit (`audit_context` with `as_team` for View as team), deadline helpers (`documents.deadlines`), rich-text sanitising (`core.richtext`).
- Every new route in `core/tests/test_access_matrix.py`, `tests/test_urls.py`, `core/tests/test_archive_lock.py`; portal access unchanged (contact sign-in, View as team, 404 for other teams).
- Wording rules (docs/DESIGN.md): "message" not "mail", Save/Submit labels as above.

## Left to the builder

Data shape for per-question revisions and the submitted-version pointer (e.g. `Submission.submitted_version` FK or "latest version with submitted=True"), JSON endpoint design, editor library config (reuse Quill with a reduced toolbar), how "seen files" is stored (per-user timestamp per tournament), file-upload transport (XHR with progress), test layout.

## Calls after the builder check (my calls, check while reading)

- **Draft vs submitted data:** `Submission.answers` (and its files) is the live draft that autosave writes, per question. `SubmissionVersion` rows are created **only on Submit** (no version per autosave), so "the newest version = the last submitted state" and the on-time-version logic keep working. `Submission.submitted_at` = time of the last Submit (null = never submitted = Missing). "Changes not submitted" = live answers differ from the newest version. Review pages, scores, Status "Handed in", hub counts and the ranking read the newest version / `submitted_at`, never the live draft. No production data exists, so no data migration beyond the schema.
- **Validation:** autosave validates only the shape of the one question it saves (type, length, file format/size); required answers are checked only on Submit.
- **File and link documents** (`hand_in` file/link) follow the same flow: they are forms with one file or URL question, so an upload/URL is a draft until Submit.
- **Surveys are removed in this PR** (user, 2026-11-13): a document covers everything a survey did (questions incl. team vote via the choice question, unscored/review only, deadline and late rules, per-team Enabled). Delete the `Survey`, `SurveyAnswer`, `SurveyFileAnswer` models (migration drops the tables; no production data), `documents/surveys.py`, `survey_tags`, `templates/surveys/*`, the portal survey page/rows, `surveys:*` and `portal:survey` routes, the Surveys sidebar tools, their tests and route-matrix entries, and survey wording in roles/docs. **No "Opens at" date**: organisers open a document by switching it on (requirement Off → Optional/Required on the hub, or per-team Enabled).
- **Drafts are visible to every signed-in contact of the team** (mentor or member) and to staff via View as team.

## Addendum: Answers tab (2026-11-13)

- The editor's "Results (hosts only)" button goes away. Documents gets an **Answers** tab (named so it isn't confused with Ranking; user choice): Documents · Status · Reviewers · Ranking · Answers · Templates.
- One collapsible, remembered card per document that has at least one choice question (single, multiple, team vote), created automatically; no setup. Inside: per choice question, under its block name as a small heading, the vote table (option, votes, bar) and the "Why?" list (each team's vote with its other answers). Only submitted versions count, never drafts.
- Filter bar per docs/DESIGN.md § Filters and tables: League (pick list), Document, Block (block name), search over question text. Filtering by block hides other blocks' questions.
- Access: anyone with the documents permission for the league (as Status and Ranking); reviewers who only review do not see it. (Recommended default (c); the user did not object.)
- Vote tables are sortable (`data-sortable`, static/js/table_sort.js).
