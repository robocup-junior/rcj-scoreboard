# Glossary

The words of the user interface, the e-mails and the documentation. One word per thing. Before a mockup, a plan or a change introduces a new term, check this list and reuse an entry where one fits. A new term is added here, with the ruling that settled it.

**The "Banned" column is checked by `core/tests/test_glossary_words.py`** (nightly `sweeps` workflow, or locally with `-m sweep`). The test reads this file and fails, with file and line, when a banned word or phrase appears in user-facing text: template text and attributes (`templates/**`, not `templates/rescue/**`), strings in `core/**/*.py` and `soccer/**/*.py`, string literals in `static/js/*.js`, and `core/setup/setup_templates/*.json`; and again on the rendered HTML of about 25 pages.

How to write a Banned cell:
- Each banned word or phrase is in backticks, separated by commas. Matching ignores case and respects word boundaries.
- `` `phrase`@glob `` bans it only in files matching the glob (for example `` `kind`@templates/activity/** ``). The special scope `@open-templates` means the templates that the test derives from the URL resolver: every route whose view has no capability, role or region-admin gate (public, token and any-signed-in pages, plus partials they include).
- A cell with only "-" bans nothing.
- The test's `ALLOWED` dict is the only exemption: a pattern, the files (or rendered pages) it applies to, and its reason; each entry is a word in a sense the rulings do not cover (an audit event, the delivery events of one e-mail). Growing it needs the user's OK, as for `UNAUDITED`.
- A word that is only banned in one meaning is described in the Meaning column; ban the phrase, not the bare word.

## Words from the terminology rulings (user, 2026-11-07)

| Term | Meaning | Banned | Settled by |
|---|---|---|---|
| organizers | The people running a tournament. Plural; phrase it by context, there is no single "person in charge". | `person in charge`, `organiser`, `organisers`, `organising`, `organisation committee` | RUL-01, T-01 |
| staff | Everyone who works the tournament: organizers, referees, volunteers; not teams. Only on staff pages and in the documentation, never on a page a team, a mentor or the public can reach without staff rights. Those pages are derived by the test from the views' permission mixins (`@open-templates` below), not listed by hand. | `staff`@open-templates | RUL-02, T-01 |
| calendar item | A calendar entry that is not a match; also the umbrella word for everything on the calendar. Never "event" (T-02, T-08 supersede RUL-03 here), so also "Calendar item category", not "Event category"; "event" is allowed only in code identifiers. Time kept free needs no extra word. | `event`, `events`, `blocked period`, `soft block`, `soft-block`, `blocked time` | RUL-03, T-02, T-08, WD-01 |
| tournament | The whole tournament, never "event". Earlier ones are "past tournaments". | `past events`, `previous events`, `whole event`, `entire event` | RUL-04, T-02 |
| match, run, performance | Match (Soccer), run (Rescue), performance (OnStage). Established terms. A volunteer slot that is a match is called a match. | `game`, `games` | RUL-05, T-10, WD-03 |
| fixtures | A generated set of matches. | - | RUL-06, T-10 |
| Documents | What a team hands in, and the area around it (hand-in items). Possibly "team documentation". Renaming the Cabinet is a separate change that tags the Rescue people. | `Materials` | RUL-07, T-03, DO-01 |
| field | The playing surface: a soccer field or a rescue field. Never "table" in the UI. What kind it is: **field type** (Soccer 1v1, Soccer 2v2, Line, Maze, or a type the organizers add); rooms and other locations have no type. | `pitch`, `playing field`, `table type`, `table types` | RUL-08, T-04, field type ruling 2026-11-19 |
| league (no type term) | There is no word for the type of a league (soccer, rescue, ...); describe it ("What does this league play?"). | `league type`, `type of league`, `sport type` | RUL-09, T-05 |
| volunteers | People helping who are not team members. | `helpers`, `helper` | RUL-10, T-06 |
| role | What someone does on site (Maze judge, Registration desk). | `job`, `jobs` | RUL-11, T-07 |
| permissions | What someone may change in the system (Soccer committee, Rescue judge bundles). | `access level`, `access levels`, `access rights` | RUL-12, T-07 |
| stage | A phase of a league's competition (group stage, knockout stage). A league plays a series of stages. | - | RUL-13, T-09 |
| published / not published | The visibility state. No extra word. | `not yet public` | RUL-14, T-11 |
| message | Something sent to people (future channels beyond e-mail): "Messages", "Send a message", "Outgoing messages", "Message templates". Never "mail" for a message; "e-mail" stays for the address and the channel. "Notifications" may stay as an ordinary word. The two automatic kinds are **reminder** and **schedule change e-mail**; the two settings are labelled "Reminders" and "Schedule change e-mails". | `mail`, `mails`, `sent log`, `Mail list`, `Mail kind` | RUL-15, T-12, WD-04, message ruling 2026-11-07 |
| hours | When fields or leagues are available. Wherever hours are set, a note or tooltip says they never prevent scheduling outside them and that overriding is always possible. | `field availability`, `playing times`, `playing time`, `opening hours` | RUL-16, T-13, WD-01 |
| Approve / Decline | The decision on a request. The person's side is Join / Request. | `Reject`, `Rejected`, `Deny`, `Denied` | RUL-17, T-14 |
| place | Ranking: first place, second place. | - | RUL-18, T-18 |
| Schedule automatically | Letting the scheduler put matches on the calendar ("Schedule automatically", "Automatic scheduling"). | `Auto-place`, `Auto-placed`, `Auto-placing`, `Auto place` | T-18, schedule ruling 2026-11-07 |
| location | Where something happens. | - | RUL-19, T-17 |
| Soccer communication module | The comms hardware: a MAC address paired with a team. | `comms module`, `comms modules` | RUL-20, T-21 |
| Sign in / Sign out | Login. Say "sign-in e-mail" and "sign-in account". | `Log in`, `Logs in`, `Logging in`, `Log out`, `Logs out`, `Logout`, `Login page`, `Login form`, `Login button`, `Login link`, `login email`, `login emails`, `login account`, `login accounts` | RUL-21, T-22 |
| Dashboard | The tournament's overview page, only that page. The Workspace page (choosing between tournaments) keeps its name. | - | RUL-22, T-23 |
| Team list locked / unlocked | A stage whose team list is frozen. | `team list frozen`, `frozen team list`, `unfreeze the team list`, `freeze the team list` | RUL-23, T-24 |
| bye, CatiGoal, admin, invariant | Kept as they are. The invariant situation is explained in its error message. | - | RUL-25, T-24 |
| Test-mode banner | "Sending notifications & e-mails disabled", with a tooltip that names the environment variable. The "Rewrite links" button is gone. | `Rewrite links`, `nothing is delivered` | RUL-26, T-25 |
| Page titles | Page name first, in Title Case. | - | RUL-27, T-26 |
| US spelling | US spelling, with no blind word swaps just for spelling. Only the unambiguous British forms are banned. | `colour`, `colours`, `behaviour`, `centre`, `programme`, `favourite` | RUL-28, T-28 |
| button words | One set (FE-12c): **Save** on every form; **Create <thing>** for a new record; **Add <thing>** for a row; **Delete** destroys data, **Remove** takes something out of a list; **Cancel** on forms, **Back to <page>** only for navigation. A submit button that reads "Save <something>" fails `test_submit_buttons_read_save`. | `Save changes`, `Save settings`, `Save reminders`, `Save leagues` | FE-12c a |
| Withdraw / Retract application | Teams **withdraw** from a stage ("Withdraw", "withdrawn"). Volunteers **retract** their application ("Retract application"): it asks the organizers, who delete it with **Delete application**, marked as retracted or as did not show up. Never "withdraw" for a volunteer. | - | RUL-29, T-15, #590 |

## Other terms

| Term | Meaning | Banned | Settled by |
|---|---|---|---|
| Calendar item category | What sort of calendar item it is: match, shift, lunch, ceremony, briefing, interview, and so on. Plural: Calendar item categories. Reminder defaults are set per calendar item category, and can be narrowed down the hierarchy (whole tournament, league, team) wherever that makes sense. An item without its own reminders uses its category's defaults. Replaces "kind" in the UI and in plans (code: `TeamEvent.kind`, `EventCategory`). Was "Event category" (REM-3); renamed by the user on 2026-11-07, with no exception to the "event" ban. | `kind`@templates/activity/** | REM-3, WD-01, T-02, calendar item category ruling 2026-11-07 |
| Shift | A referee's assignment to a match, seen from the referee's seat. Not a row of its own. | - | CONCEPT-1 |
| Outgoing messages | One section with every message, past and future together; future ones have a "queued" pill with the reason and the planned time. | `Mail list`, `sent log` | CONCEPT-6, CONCEPT2-2 |
| People | The area where every person of a tournament and their roles live: Everyone, the sport People tools, Roles, Join links and Volunteer applications (and the setup step). Replaces "Volunteer Accounts" and the old Volunteers page. | `Users & roles`, `Volunteer Accounts` | SW3-7, SETUP-2, people ruling 2026-11-20 |
| Volunteer application | What a volunteer sends with the volunteer form (names, wishes, days, details); decided on the Volunteer applications page by organizers, the committee of its sport and, if allowed, volunteers holding a role of its sport (who give only roles of that sport they hold). The volunteer form is the page they fill it in on. | - | H-N6, H-N38, people ruling 2026-11-20, user ruling AW 2026-11-21 |
| Document reviewer | Someone holding a sport's Document reviewer role: they score the team documents assigned to them in that sport's leagues. Wishing the role on the volunteer form, they say how many teams' hand-ins of each document (open for hand-ins, with a rubric) of its leagues they can review, at least 5 in total; organizers see and edit the numbers on the person form. Auto-assign never gives them more of a document than their number, and none of a document with "no amount entered". | - | user ruling AX 2026-11-21 |
| Hand-in item | One thing a team hands in for a league (poster, TDP, video, form). One list per league, pre-filled with the standard items. | - | MAT-5, CONCEPT-2 |
| Join link | A link, or the QR code for it, that a person opens to join with preset roles. With auto-approve on it adds them at once; otherwise their application waits for approval. Not used when people come from the slot manager: no link works there. | - | CONCEPT-3 |
| Slot manager | The separate RoboCupJunior app (`rcj-slot-manager`) where teams and volunteers register for a season. A tournament whose people come from it (setting "People come from") takes volunteer applications there, not on Volunteer applications. | - | user request 2026-11-21 |
| Waiting for approval | The tab, count and label on Volunteer applications for people who applied themselves and wait for someone to approve them into roles. ("Wait list" elsewhere in the text is not renamed yet.) | - | SW3-8, WORD-1 |
| General Volunteers | The heading for the roles, wishes and volunteer applications that belong to no league (runners, the help desk, the set-up crew). A heading only: it is not a league of its own yet. Was "General", then "Event Volunteers". | - | Shape 9, #690 |
| Volunteer checklist | A volunteer's own page ("Your checklist") with every step the tournament needs from them, the state of each (Done, To do, Waiting, Closed), what the step unlocks, and "Ask a question about this" on every step. Not the inspection checklist below. | - | Shape 9, #690 |
| Enquiry | A question to the tournament with everything written about it: a volunteer's question from the checklist, an entry of the public contact form, or an e-mail to the tournament's mailbox. It has a category (League, Accommodation, Registration, General), a status (Open, In progress, Resolved, Closed) and at most one person who took it. Staff answer by e-mail or add a note only staff see. The list is Messages → Enquiries. | - | Shape 9, Shape 24, #690 |
| Checklist / checklist version | An inspection checklist. Each recorded inspection points to the frozen version it was checked against. | - | INS-3 |
| Inspection point | A moment at which a league's robots are inspected (check-in, every tournament day, before each match or run) and the checklist used then. A league with no point is not inspected. | - | INS-3 |
| Occasion | The match (Soccer) or run (Rescue) an inspection is done right before. | - | INS-3 |
| Publish state | Not published, Published, Published, changed since (one pill, `{% publish_pill %}`). One meaning for every match and calendar item. Only Publish moves saved values to what teams and the public see. **Unpublish** makes a published item not published again and drops its published version (the calendar's "Unpublish the selected", the item page's "Unpublish…", the publish page's "Unpublish"). **Reset to published version** puts a "Published, changed since" item's saved values back to what teams see. | `Make internal`, `Made internal`, `Discard the change` | VIS-1, FE-12b, user ruling P03b 2026-12-12 |
| Public | A tick on a calendar item: also shown on the public calendar and the tournament home page. Independent of the publish state. Matches are always public. | - | VIS-2 |
| Scheduling (Normal, Try to avoid, Avoid) | One three-state value on every calendar item: the scheduler places matches over "Try to avoid" only with a warning and never over "Avoid"; dropping by hand asks "anyway". | - | AUD-3, E |
| Message type | What sort of message a row in Outgoing messages is (document link, reminder, schedule change e-mail, composed ...); several per message, as tags. | `Mail kind` | C2 1.7, MISC-2 |
| Interview | A league's team interview (Soccer, Rescue): its rubric and settings (interviewers per team, length, teams per interview, buffers, whether it counts toward the ranking). Interviewers score each team on the rubric; the comments are for organizers only. One per league. | - | Interviews design 2026-11-18 |
| Interviewer | The role that scores the team interviews of a sport assigned to them ("My interviews"). | - | Interviews design 2026-11-18 |
| Interview template | A starting point for an interview: name, rubric and default settings. The site library holds them; a tournament copies them and adds interviews from its copies. | - | Interviews design 2026-11-18 |
| location group | The headings that group the calendar's columns: Soccer fields, Rescue fields, Rooms, Other locations. | - | calendar ruling 2026-11-18 |
| people needed | What a calendar item category says it needs: a role and how many. A missing seat shows as an amber `?` on the card and in the People view. | - | calendar ruling 2026-11-18 |
| Show by | What the calendar's columns are: Location, People or Team. | - | calendar ruling 2026-11-18 |
| Unplace | Take the selected matches and runs off the calendar; they wait under Matches without a time. | - | calendar ruling 2026-11-18 |
| Unselect all | Clear the calendar's selection. | - | calendar ruling 2026-11-18 |
| field type | What kind a field is: Soccer 1v1, Soccer 2v2, Line, Maze, or a type the organizers add; set per sport. Rooms and other locations have none. | - | calendar round 2, 2026-11-19 |
| Fields & rooms | The page (and its sidebar entry, per sport) where fields, rooms and other locations are added, renamed and deleted, with their field types, hours and venue-wide calendar items. | - | calendar round 2, 2026-11-19 |
| small calendar | The window on a match's, run's or calendar item's page that shows where it sits among its neighbours; dragging in it changes its time. | - | calendar round 2, 2026-11-19 |
| Active tournament | A tournament that is happening: today, on its own time zone's calendar, lies between its first and last day, and it isn't archived. No manual flag. The other tournaments' pages say it is running, to people who can change them. | - | #220 |
| landing tournament | Where sign-in and every visit to Home from outside the site take a user (the logo and the Home link inside the site still show Home): for a host, a tournament they host (the active one, else the nearest upcoming, else the most recent past); else the one non-archived tournament they are linked to (admin rights are no link), active or not; else the active tournament (their own one when several are active). Archived ones never count. None: Home. | - | #220 |
| check in, check-in point | A volunteer is **checked in** at a **check-in point** (Arrival, Each day, Referee training): once, or once on each day they come. Organizers name their own points; a new tournament starts from the site's default points. A check-in counts as having helped, so an application with one cannot be deleted, as retracted or as did not show up. Not the inspection's "check-in" (see Inspection point), which is about robots. | - | Shape 6, Q-B1, Q-B3 |
| food voucher | What a volunteer collects for their meals, at most one each day; the desk records that they did. | - | Shape 6 |
| dietary requirements | What a volunteer states they can or cannot eat, if the tournament asks. Seen by the organizers and those who manage all volunteers; the caterer gets counts without names. | - | Shape 6, Q-B5 |
| Cvent system registration | The RoboCup registration of an accepted volunteer of an international tournament in Cvent, the RoboCup registration system. A volunteer asks for it on the volunteer form, or the international side (the junior execs and the international approvers) adds them. Requested, then sent (the Cvent file went to the slot manager), then registered (the volunteer gets the text Registered in Cvent). Also the name of the step on the volunteer's checklist. | `event registration` | Shape 7 |
| registration support | Help with the RoboCup registration that a volunteer asks for on the volunteer form ("Do you need help with your RoboCup registration?"). Free registration may be available for accepted volunteers. | - | Shape 7 |
| Cvent file | The CSV of the accepted volunteers who need a registration and are not registered yet, in the columns the slot manager takes. Downloading it changes nothing; a separate button records that it was sent. | - | Shape 7 |
| Qualified | A team that moves on to the next stage or knockout round. | - | user ruling 2026-12-17 |
| Eliminated | A team that is out and plays no further knockout matches. | - | user ruling 2026-12-17 |

## Naming conflicts still open
- "Cabinet" and "Shared files": the same thing has an organizer-facing and a team-facing name (MAT-6); the rename to Documents is a separate change.
