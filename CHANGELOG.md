# What changed

## 2027-01-02

### Added
- **To-dos** New to-dos: a team has no contact with an e-mail address, a soccer team has no match although matches are planned, the tournament starts soon and is still private or has no go-live date, and calendar items start soon that are not published. OnStage leagues are asked for their teams, too. Choose which ones show, and how early, on To-do settings, linked from Notification settings.
- **Dashboard** When the live score of a running match stops coming in for a minute, hosts and the soccer committee get a to-do at the top of Needs you. It appears without a reload. Hosts can set after how long it appears, or switch it off, in the To-do settings.

## 2027-01-01

### Added
- **Displays** The live score of a soccer field gets into OBS by dragging a link from the new page "Score for OBS". The page shows the steps with pictures and the pixel sizes for Full HD and Ultra HD. Organizers can copy its link for volunteers, who need no account; it works until the tournament ends, also while the tournament is private.
- **Displays** Between two matches, the overlay for livestreams shows the last result and the next match on the field.

### Changed
- **Matches** Live scores show a goal within a second also where a network does not let the page's usual connection through, and within about 3 seconds in the worst case. Before, it could take 20 seconds.

## 2026-12-31

### Added
- **To-do list** Hosts can set when most kinds of to-do appear and move to Now, and switch most of them off (To-do settings, linked from Notification settings and from each open to-do). Some can appear a set time after an event, for example after a goal arrived late. Under "Where" they can choose one sport or one league. Site admins set the defaults for every tournament.
- **To-do list** New to-dos for Rescue: a run that starts soon has no judge, its map is not marked ready or its stage is still a draft; a judge lost the judge role; runs clash or lie outside the hours; runs have no time or a team has no run in a round; runs were scored with older rules; a scored round is not public.
- **To-do list** When every Rescue run of a league has a score, the to-do asks to publish the Overall ranking, and it is done once the ranking is public.
- **Matches** The controllers of the Major leagues, the programs that run a match on a computer, can load their teams and matches from the scoreboard and send the live score and clock. An organizer confirms the final result. If other teams play than planned, the live score can show them without a change of the plan.
- **Site** Requests per visitor are limited, so pages stay quick for everybody when one visitor sends very many. Someone over the limit sees a page that says when to try again; a form that was not saved can be sent again from there.

### Fixed
- **Setup wizard** A page that the wizard opens after a save starts at its top, so the message about the save is in view. It could open scrolled down to where an earlier save on that page had left it.
- **People** Add person: the question about a second person of the same name follows what the People list shows you.
- **Match page** With JavaScript switched off, the red warning in the Teams card is shown before you press Change teams.
- **Fixtures** On Generate round of a Swiss stage with an odd number of teams, the sentence about the bye names the team in the bye row, also after you gave the bye to another team.
- **Teams** Create team now says which team was created.
- **Schedule automatically** When no field lists the stage's league under "Leagues that play here", the page says so and links a field where you can pick the league. It used to say that field hours were missing.
- **Standings** After "Publish final ranking", the message says that everyone who can see the tournament sees the ranking, and that visitors do not while the tournament is private. It used to say "now public".
- **Create tournament** Region no longer starts as "None": it says "Choose a region", and a region admin of one region starts with that region picked. The same on Import from CatiGoal and on the organizer request.
- **Fields** Add fields says before Save when a full name will be refused (a soccer field's name without a number, a name already in use, a name twice in the list, a name of more than 120 characters) and no longer previews it as created.
- **Match page** After you save a result for teams whose robots were not cleared at inspection, the message says so in the past tense ("played without a robot cleared to play") and that the result is saved as entered. It used to say the teams "cannot play", as if the match were still to come.
- **Public pages** An empty calendar on a public tournament, league or team page says "No schedule is published yet." It used to say "Nothing is published yet.", also while standings or the final ranking were public.
- **Leagues** After the final ranking is published, the stage's row on the league page links to "Final ranking" instead of "Publish the final ranking".
- **Stages** The sidebar lists a stage that Save made, renamed or removed right away, without a reload of the page.
- **Progress** In a window 1280 px wide, the "Schedule" button of a match no longer reaches beyond the edge of the table.
- **Teams** "Withdraw from tournament" on a Rescue team says that Rescue teams are not entered in stages, and links the team's runs, where a run can be set to No show.
- **To-dos** "Ranking settings for …" of a Rescue stage opens the Runs tab of Ranking, where the settings are.
- **Rescue ranking** A stage's Ranking page tells the committee where the ranking settings and the public rounds are set, with a link. The paragraph was never shown.
- **Referees** On a person's page, a league unticked under "Can referee" is unticked under "Wants to referee" too when you save. Before, the league came back.
- **Fixtures** Generate next round says how many matches of the round before have no result. It used to call them "scheduled", also when they had no time.

### Changed
- **Sign in** Opened the sign-in link on another device? The page there now tells you to type the code from the same e-mail where you asked for it. The code works on the page that waits, so you can read the e-mail on your phone and sign in on a computer.
- **Sign in** From one internet address, 200 sign-in e-mails and 200 volunteer applications without signing in can be sent each hour, up from 20, so a hall with shared Wi-Fi no longer runs out.

## 2026-12-30

### Added
- **Matches** Live scores and the match clock from the referee app on the public schedule, field displays and venue screens.
- **Matches** A second phone can go on with a match that another phone was scoring, and the page that opens the referee app has a QR code for it. A goal that the first phone sends late becomes a to-do, and the match page shows a timeline of the match.
- **Activity** The clock, the periods and the robots of a live match are in the activity log. They show when you tick Match state.
- **Matches** The referee app can keep one connection open for its live scores instead of sending a request each time.
- **Displays** A to-do when a TV at the venue goes silent during the tournament's hours, and a livestream overlay for OBS per soccer field with the teams, the live score and the match clock.

## 2026-12-29

### Added
- **Sign in** The sign-in e-mail also has a code to type, for the RefMate app or when the link opens in another browser.
- **Referees** Open each of your matches in the referee app from My schedule.
- **Displays** Pick the language of a display, so a TV in the hall shows it whatever its browser is set to. For Next matches and room doors, copy the link in the language you need. The choice appears once the site has a second language.
- **Fields** Add fields also takes a list of full names, one per line, and names each field as typed.
- **Match page** The Teams card has a list of all teams: drag one onto Home or Away, or drag one side onto the other to swap them, then press Change teams.

### Changed
- **Leagues** The catalogue offers Soccer SuperTeam Vision and Soccer SuperTeam Infrared in place of one Soccer SuperTeam.
- **Fixtures** In the pairings preview, you can drag one team onto another to swap them. Where each match is paired on its own (Swiss rounds, brackets), a ⇄ button swaps home and away of a match.
- **People** Everyone lists 50 people to a page, so a long list opens faster. Filters, the count and Print badges still cover every page.
- **People** Add person no longer suggests an External id; the box starts empty and says what the id is for.
- **People** Adding a person whose name someone in the tournament already has asks for a confirmation first, with a link to that person.
- **Match page** A score typed while the status is still "Scheduled" is no longer dropped: the page asks what to do. Saving names the teams and score and returns to the stage's Progress page. Goal boxes and forfeit choices name the teams.
- **Enter results** The question about a score at the goal cap says that it means the difference: "11:1 is a difference of 10 goals, exactly the cap."
- **Match page** The red warning in the Teams card appears once a team is changed, not when the page opens, and Change teams always asks before it saves.

### Fixed
- **Fixtures** After teams are swapped in the pairings preview, screen readers name the team now shown.
- **Fixtures** Swapping two teams in a round-robin pairings preview now shows the swap in all their matches, and Generate saves the pairings as shown.
- **Match page** After "Set the match to Completed and save", a page shown again with a question or an error shows the status Completed.

### Fixed
- **Setup wizard** Saving a league or the leagues inside the wizard now says what was saved and which step the wizard went on to.

## 2026-12-28

### Added
- **Languages** The pages where volunteers sign up can be read in German, from signing in to the checklist. The privacy notice and the choices about your data stay in English until a person has approved their translation. They open in your browser's language until you choose one in the menu in the top bar, and your account remembers the choice.
- **People** The list of languages a volunteer speaks is shown in the reader's language.
- **Languages** Organizers can write the texts volunteers read in several languages: roles, qualifications, accommodation blocks, join links and the privacy notice. Choose the languages in the tournament settings. When the main text changes, its translations are marked "Out of date" and volunteers read the main text until someone updates them.
- **Languages** Mails to volunteers come in the language they chose, if the tournament offers it; everyone else gets its main language. The standard texts are already in German. Translate your own under Messages, Templates. A volunteer gets a changed text in the main language until its translation is updated.
- **Notifications** Schedule reminders and change notices come in the reader's language too, with dates and times written their way. The same goes for the review digest, the mail that confirms following a team and the reminder to archive a tournament.
- **Messages** Write a message to teams or volunteers in each of the tournament's languages. Everyone gets the language they chose, or the main language when it has no text in theirs. The confirm page shows how many people get which one.
- **Calendar** Choose the language of your calendar link on My schedule or the team's portal. The entries in your calendar app follow it.
- **Languages** The sign-in mail comes in your language, and so does the line under an answer to an enquiry.
- **Languages** The team portal, a team's schedule, the contact form and the pages behind schedule mails can be read in German. They open in your browser's language until you choose one. Exported files keep their English column names.
- **Languages** Home, a tournament's public page and the "page not found" page open in German when your browser is set to German. Pages with tools for organizers stay in English for now.
- **Languages** The team lists and the soccer schedule open in German too when your browser is set to German. Region, league and stage names stay as they are.
- **Languages** The league pages, the standings and the sport overviews open in German too when your browser is set to German.
- **Languages** The public map builders for Rescue Line and Maze open in German too when your browser is set to German. The names of element types and tiles stay in English, because they are part of the map file.

### Changed
- **People** On a person's page, organizers pick the languages the person speaks from the same list as on the volunteer form.
- **Team portal** The time an answer was saved is shown in the tournament's time zone.

## 2026-12-26

### Changed
- **Dashboard** Organizers and committees see the tournament as a timeline: progress, the day's schedule or the weeks to the start, and what needs them; final tally and podiums afterwards.
- **Leagues** Reorder, edit, delete and add leagues on the Choose leagues page, linked in the sidebar.

## 2026-12-24

### Added
- **People** A person's page keeps showing which requirements of their roles they do not meet.
- **Dashboard** A volunteer who does not meet a role's requirement is a to-do until it is solved or dismissed.
- **People** A "!" next to a volunteer's name, on the lists, schedules and the calendar, says which requirement they do not meet.
- **People** Volunteers pick the languages they speak from a list.
- **People** Volunteers can explain their days on the application, say which competing team they travel with and, at international tournaments, ask for a visa invitation letter.
- **People** Volunteers can ask for a bed in their application and say when they arrive and leave, or that they do not know yet. Organizers decide about the bed once the volunteer is accepted, and can filter the applications for those who do not know their journey yet.
- **People** Volunteers can change an application that still waits for a decision. Organizers see when it was last changed and which sections changed. A change during the hold ends the hold, and the application waits for a new decision.
- **People** The volunteer page lists the questions a volunteer asked, each with "Answered" or "Waiting for an answer".
- **People** "Volunteer at RoboCupJunior" on Home lists the tournaments that are not over, how long you can apply, and where to enter a join code.
- **People** The card of a tournament you volunteer at says how many things you still have to do, and leads to your volunteer page. The tournament page shows whether you are accepted, and as what.
- **People** Volunteer applications have a waiting list, for people you may take later. It starts with the longest wait, and you can approve, veto or put someone back to Waiting from there. The volunteer gets an e-mail and sees it on their volunteer page.
- **People** Beds have a waiting list of their own. Put a request on it when the beds are taken: the volunteer gets an e-mail, their application stays as it is, and you confirm a bed for them when one becomes free.
- **People** One contact page for everybody, linked at the bottom of every page. Ask a tournament, or choose "None / other" for a general question. Signed in, you see all your earlier questions and the answers there.
- **People** Your profile keeps what every volunteer application asks: name, gender, region, age, English, languages and T-shirt size. New applications start with these answers. They are kept when you save the profile, or send an application with "Retain my data" ticked, and you can delete them. The link "Profile" is in the sidebar.
- **People** You can apply to volunteer, or use a join link, without signing in first. We send you a link to confirm your e-mail address, and opening it sends your application. The link works for 3 days. After an hour, or in another browser, you sign in first.
- **People** The application asks for your region, and organizers can filter the applications by region and by age group.
- **People** Applications and your profile ask which RoboCup tournaments you have been to, from one list for the whole site, and what you were at each: participant, volunteer or organizer. You can add one that is not on the list.
- **People** International tournaments choose who sends visa invitation letters. Cvent: the volunteers who asked are in the Cvent file, with a new last column. The organizers: upload each letter under People, Visa letters; the volunteer gets an e-mail and downloads it from their volunteer page. A letter stays under Visa letters after the application is deleted.
- **Site admins** The list of past RoboCup tournaments is on Past tournaments.
- **Site admins** General questions from the contact page are on Questions. Answer them there, or hand them to a tournament.
- **People** Volunteer applications have a tab "Form". It shows the form as a new volunteer sees it, with its settings next to it. Choose the roles volunteers can pick, write an introduction above the form, and change the form's texts in each of the tournament's languages. The closing date, the days, T-shirts, dietary requirements and the privacy notice moved there from "Settings".
- **People** Declining a bed opens the e-mail to the volunteer. Change it and send it, or decline without an e-mail.
- **People** Volunteers can add their own dietary requirements to the ones in the list, and the Catering page counts them. A new box, "Other limitations", asks about mobility, hearing, vision and the like. Only the organizers and those who manage all volunteers see it.

### Changed
- **People** Past tournaments are no longer set up in each tournament's application settings. What volunteers had ticked is kept as "Volunteer". The people import takes any tournament name with its year.
- **People** The contact form and "Ask the organizers a question" are now the contact page. Old links still work. It asks for no subject and no league any more: a question by someone whose roles are all in one league is filed under that league.
- **People** A volunteer has one page per tournament with their application, checklist, accommodation, questions and "Retract your application". Sections with something to do are open. Old links still work.
- **People** "Your data" moved to your profile, with a card for each tournament you applied to. Old links still work.
- **People** With one application in a current tournament, the site opens on your volunteer page. With several, or with a team or a role in another current tournament, it opens on Home.
- **People** The volunteer application starts with the days and the T-shirt size and asks in plainer words, for example "How well do you speak English?".
- **People** A changed arrival or departure time no longer sends a confirmed bed back to the organizers; changed nights still do.

## 2026-12-14

### Added
- **Standings** Place a stage's standings on your tournament PDF template and print them as venue signs.
- **Fields** Print venue signs on tournament artwork.
- **Calendar** Public schedules and interviews now rotate on venue TVs.
- **Publishing** One publish-state pill, a shared publish dialog, and a preview of what the public sees.

### Fixed
- **Leagues** Renaming a league's code now renames its matches too.

## 2026-12-13

### Added
- **Badges** Print badges for committee members, participants, mentors and volunteers from Teams and People.
- **Stages** Withdraw a team from a stage or the whole tournament, and bring late teams in.
- **Scheduling** Schedule opens the Calendar with the match selected, with a tray by round and for played matches.
- **Calendar** Published-state chips, a field-type filter, per-match ripple shifts and selection fixes.

### Changed
- **Stages** Soccer stages are managed on the Stages step only.
