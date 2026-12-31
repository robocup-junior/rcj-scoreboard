# Data protection and retention: open questions and decisions

A short log of what the scoreboard keeps about people, and what has been decided or is still
open. Add an entry (with its date) whenever a decision is made or changed.

## Decided

- **Archiving deletes no personal data for now** ([#692](https://github.com/robocup-junior/rcj-scoreboard/issues/692)).
  Decided 2026-12-17: deleting on archive is switched off. Since 2026-12-20 (#753) the switch is
  a site setting: Django admin (`/admin/`) → Site settings → "Archiving deletes personal data",
  off until a site admin ticks it, and each change is a site entry in the audit log (see
  `docs/deploy.md`). Archiving makes the tournament read-only and drops its
  queued mail, nothing more. Every archive deletion below (team contacts' Discord and phone,
  volunteers' details, their enquiries and the mail sent to them, unsent drafts, proofs of
  travel, visitors' follow addresses) runs only with the switch on. While it is off, archiving
  rewrites or deletes no audit log entry either. A visitor who follows a team again still has
  their address masked in the audit entries of the queued reminders that are deleted then,
  and a deleted enquiry (deleting an application deletes its enquiries) still has its subject
  masked in its entries, switch or not.
  The volunteer form texts still say what archiving deletes, and that promise is kept later:
  with the switch on, "Delete kept data" on an archived tournament's Archive page deletes what
  its archive kept, and the page shows how much that is.
- **Audit log entries keep personal data of deleted volunteers and accounts.** Names and
  emails stay in the entries written before the deletion. Decided 2026-10-29: kept for now,
  to be revisited (see Open).
- **Team contacts' Discord/WhatsApp data** ([#384](https://github.com/robocup-junior/rcj-scoreboard/issues/384)):
  - **Who sees it:** organizers, committees (the Soccer committee runs the results desk) and
    admins. A referee does not, not even for their own matches (2026-11-22). Never public, never
    in exports.
  - **Consent:** two flags on the contact. `consent_at` (with `consent_by` and
    `consent_source`) records consent to store the Discord handle and phone at all; a database
    constraint refuses a handle or phone without it. `keep_after_archive` is a separate
    opt-in to keep them after the archive (it needs consent too).
  - **Archive** (only with the site switch on, see 2026-12-17): archiving a tournament
    (the Archive page or the Django admin) deletes the
    handle, phone and consent of every contact without `keep_after_archive`, under the
    tournament row lock, in the same transaction. Unarchiving does not bring them back. The
    confirm page shows how many contacts are affected. In the Django admin, the help text of
    the archive checkbox says what archiving deletes, and a warning after saving says how many
    contacts it cleared.
  - **Audit log:** the values are masked (`[redacted]`); the log shows only that they were
    set, changed or cleared, and who cleared them on archive.
- **Team contact and mentor emails stay readable in the audit log** (organizer-only). Decided
  2026-10-29: it must be possible to trace, for example, why someone was not notified.
- **Team documents keep every version and every replaced file** (Documents, C-MAT-1). Decided
  2026-11-04: no cap on versions or kept files. Each save of a document is kept with its files,
  so a poster re-uploaded ten times takes ten times its size in storage (a file question may allow
  500 MB per file), until the tournament's data is deleted. Plan the volume for it.
- **An application sent without signing in waits for its address (#849).** The answers and the
  e-mail address are kept until somebody opens the mailed link, for 3 days at most. Organizers
  cannot see them. Opening the link creates the account if there is none, saves the answers as its profile and
  sends the application. The volunteer page leads to signing in first and offers this as the other
  way. The link signs in only where a sign-in link would: in the browser that sent the form,
  within an hour, and only until the person signs in another way. Otherwise the person signs in
  first. The regular notifications command deletes what was not confirmed. No page says
  whether an address has an account. The log masks the address and leaves the answers out.
- **Open sign-up stays.** Anyone can request a sign-in link and gets an account; permissions
  are granted separately.
- **Inspection photos** ([#380](https://github.com/robocup-junior/rcj-scoreboard/issues/380))
  are kept at their original resolution.
- **Masked fields in the audit log.** The log records that a value was set, changed or
  cleared, never what it was, for: referee notes, a person's personal fields (e-mail, gender,
  age, country, region, English level, T-shirt size, notes, preferences, languages, dietary
  requirements, other limitations, the symposium answer, the wishes, the application note, why they volunteer and what they wrote about themselves, the note about their days, the team they
  travel with and whether they stay with it, the arrival and departure times, the visa letter answer, the retraction reason), the RoboCup tournaments they have been to and what they were there, the days and
  times they can help, the person's values of the tournament's own qualifications
  (`PersonQualification.value`), `Person.external_id`, and the e-mail and reason of a deleted
  application's marker. From the release of #692 on, that covers everything archiving blanks; a
  past tournament or a time to help is logged as `[redacted]`, and an entry about when a
  person can help is named by the person alone. Entries written before stay as they are. A
  person's application status and other audited fields are stored as written.
- **Gender and age stay on Person.** Decided 2026-11-20 by the user: `Person.gender` and
  `Person.age` are kept (both optional, masked in the audit log; organizers and the committee of the person's sport see them, see "Sport committees see volunteers' age, gender and preferences"); the volunteer form
  asks for them.
- **When a volunteer can help, and the referee card (#588).** The days and times a volunteer
  can help are `PersonAvailability` windows on the Person (every volunteer, one list; referee
  planning and the referee calendar read it). A referee who applies also answers a referee card,
  stored on `Person.referee_answers`: organizations and regions (staff only), the leagues they
  can and want to referee, conflicts of interest as teams and a free text. Approval copies them
  to a new referee record once; an existing referee record is never changed by them (the
  committee owns it). The answers stay on the person afterwards. The Volunteer applications page shows them only
  until a referee record exists; afterwards what they add to the record is listed only on the
  person's page, in the Referee card, as "Updated" rows, for the committee to apply by hand. That list is what
  changed since the Soccer committee or an organizer last saved the person's page
  (`Person.referee_answers_decided` keeps that copy; a Rescue or OnStage committee's save does
  not advance it; `Person.application_decided` keeps the wishes and the volunteer's note as any
  decider last saw them; both are masked in the audit log), until the person is deleted. The free text goes into the person's notes, which only organizers read. The
  Volunteer applications page shows the answers only to organizers and the Soccer committee;
  another sport's committee or a fellow volunteer who decides the application does not see them.
- **One Person per human per tournament, and the volunteer application.** Decided 2026-11-21
  (people phase 1): the former volunteer, volunteer request and staff grant records of one
  human merge into one `Person` row per tournament (the referee hangs on it). The volunteer
  form stores on that row what the volunteer sends: names, gender and age (both kept, see
  2026-11-20), the region (one of the RoboCupJunior regions), the English level, the leagues they would like to help with
  (or General Volunteers), the ranked roles they wish for (optional), why they volunteer, `tshirt_size`, `languages` and
  `application_note`, an answer for each qualification the tournament adds (#683,
  `PersonQualification` rows, deleted with the application), plus `wishes_changed_at` (when an
  approved person last changed their wishes), `application_changed_at` and
  `application_changed_parts` (when a sent application was last changed, and the names of the
  changed sections, never the old or new answers). All of it is optional except the names and
  (without a join link) at least one
  preferred league. The
  Volunteer applications page is for organizers, league committees and, at an international
  tournament, the LOC: it
  shows the applicant's e-mail, region, age, days and times, languages and note (never gender),
  and the messages between them and the organizers: only those of enquiries the reader also sees on the
  Enquiries page.
  English level and qualification values show only in a role's warning (#683): after giving a role
  on the Groups page or on the People list, or by saving the person, when the person falls short of what the role asks. For a role they hold, the same
  warning stays on their page, on the dashboard's to-do list and behind the "!" next to their
  name (#696); only organizers see it, and the committee of the role's sport.
  Organizers and the LOC see every application; the LOC decides only those of its own region
  (a LOC group without a region decides none and does not open the Groups page). A
  committee member sees only the applications sent to their leagues, and the accepted volunteers
  of those leagues (and, while someone accepted has no league yet, those who wished for one of
  theirs). The Groups page shows them, and the General Volunteers, with names, wishes,
  days and roles, and no contact details. The tournament dashboard shows committees and the LOC
  the applications that wait for their decision. In the audit log the e-mail, gender,
  age, region, English level, languages, the wishes, the T-shirt size, the days and times, the note, the
  qualification values and the referee card's answers (and the copies the deciders last decided
  on) are masked; `wishes_changed_at`, `application_changed_at` and `application_changed_parts`
  are stored as written. The fields are kept with the
  tournament like the rest of the person. A person's notes are for organizers only: the person's
  page (the only page of a person, with the Referee card for a referee) shows them to organizers alone.
- **Mail open and click tracking continues on archived tournaments.** Decided 2026-10-29:
  opens and clicks of mails sent for a tournament are still recorded after it is archived
  (the links are tracking links anyway). May change later (see Open).
- **Notification mail is tracked, and says so** ([#184](https://github.com/robocup-junior/rcj-scoreboard/issues/184)).
  Decided 2026-10-29: reminders, change notices and welcome mails record that they were
  sent and, where the mail client allows, that they were opened (an image pixel) and that
  the schedule link was clicked. The maintainer wants to be able to show that a person was
  informed. Each message ends with a line saying this, and the delivery log (organizer-only)
  shows the result per message. "Opened" is approximate: some clients preload images, some
  block them, and a missing open proves nothing. No "delivered" signal exists without a
  provider callback; none is wired up. Open and click data of mails sent for an archived
  tournament keep being recorded, as for composed mail (see above).
- **Review digest mail** (reviewing design, 2026-11-13). A document reviewer gets one message
  at 23:59 tournament time when teams handed in newer versions of documents they review since
  their previous digest and they have not looked at them since, listing team, document and
  time. It goes to the account's address because of the
  reviewer role, not an opt-in: it ignores the schedule notification switches and has no
  unsubscribe link (the role is the grant; organizers remove it). It is tracked and says so,
  like other notification mail, and shows in the organizer-only delivery log.
- **Schedule-email consent** ([#184](https://github.com/robocup-junior/rcj-scoreboard/issues/184)).
  Decided 2026-10-29: an organizer may opt a team contact in on their behalf, minors included. The
  team form needs a second tick ("the contact, or their guardian for a minor, agreed"), and
  the record keeps the source, who recorded it, a note and the time. Each such address gets
  one welcome mail with a one-click opt-out when notifications are switched on. People can
  also opt in or out themselves (team portal, My schedule) and through the link in every mail.
  The opt-in is keyed by address and survives a contact re-import. Its secret manage token is
  never written to the audit log; opt-outs through the link are logged without an actor and
  marked `via: manage_link`. Withdrawing consent works on archived tournaments; switching it
  on again there is refused.
- **Who reads the notification log** (#184). Organizers see every delivery and the lookup for any
  address; a sport committee sees deliveries about teams of its sport's leagues (plus referee
  deliveries with `referees.manage` in soccer). The lookup shows the address's roles, consent
  record (source, who recorded it, when) and the last 20 messages. Addresses of visitors who
  follow a team are for organizers only.
- **Following a team by email** ([#184](https://github.com/robocup-junior/rcj-scoreboard/issues/184)).
  Decided 2026-10-29: visitors may follow a team once an organizer switches it on (off by default).
  The address is confirmed by a link (opened with a button, so mail scanners cannot confirm),
  every mail has a stop link, and followers get public schedule data only (no draft stages, no
  results). The form answers the same whether or not the address is known or a limit was hit;
  limits are 10 per hour per client, 3 per day per address and `FOLLOW_EMAILS_PER_HOUR` site
  wide. Follow records are not audit-logged (a stranger's address, like volunteers; they carry
  their own events trail), only organizers see follower addresses, and they are deleted when the
  tournament is archived (with the site switch on, see 2026-12-17). Follow mails are
  tracked like all notification mail.
- **The volunteer profile** ([#848](https://github.com/robocup-junior/rcj-scoreboard/issues/848)):
  one row per account (`VolunteerProfile`) with gender, region, year of birth, English level, languages,
  the RoboCup tournaments they have been to and what they were there, T-shirt size, dietary and
  special requirements, and their history with robotics. It is the first step of applying:
  a new application takes these answers over and asks only what the profile leaves open.
  Only the names, the region and the history with robotics are required. The page also lists the earlier tournaments on this site they volunteered
  at, with their roles; it is read from those tournaments and not stored again.
  - *When it is written:* when the volunteer saves the profile page, or sends a new application.
    So everyone who applies has one, and the form says so. An application filled in signed out
    makes a profile, but leaves an existing one as it is. The year
    of birth stays as the volunteer entered it, whatever age an application says.
    Changing a sent application leaves the profile alone, and the other way round.
  - *Who sees it:* only the volunteer sees the profile itself. The answers are read on the
    application. While there is a profile, whoever reads the application, league committees
    included, also sees the earlier public tournaments on this site where they were a volunteer,
    with their roles; private ones show only to the volunteer. A tournament takes the dietary and special requirements over only
    if it asks for them; until the volunteer has answered those questions once, the application asks.
  - *How long:* until the volunteer deletes it on the page, or the account is deleted. Deleting it
    there also deletes the no-shows recorded for the account (see "Retracted and no-show
    applications"). Archiving
    a tournament leaves it. In the audit log its answers are masked.
  - *Filters:* the applications list can be filtered by region and by age group. It shows the
    region and never the age; organizers and the sport committees, who open this list, see the
    age on the person's page.
- **Sport committees see volunteers' age, gender and preferences** on their sport's volunteer
  page. Decided 2026-10-29, intended: they plan the volunteers.

- **iCal calendar export and import** ([#411](https://github.com/robocup-junior/rcj-scoreboard/issues/411)).
  Decided 2026-10-29.
  - *Export feeds* (event, league, team, referee) contain team names, times and places only:
    no referee names on a team feed, no results, no contacts, no staff text or notes, and no
    draft or cancelled matches. A referee feed has the referee's own assignments and no
    co-referee names. The whole-tournament feed is a staff link (organizers create it).
  - *Links are bearer secrets.* Anyone with a link sees those times. The token is random,
    unique, revocable and rotatable at once, never put in a mail, never written to the audit
    log or to the application logs. The time a link was last used is stored (at most once an
    hour). Team links are created by the team's own contacts from the team portal; organizers can list
    them to hand out, never referee links.
  - *Imported calendars* read only the title, start and end, place, category and recurrence of
    each entry. Descriptions, attendees, organisers, attachments and links are dropped on
    purpose. The feed address is a secret (a calendar's "secret address" works as a
    password): only organizers can see its host name, it is stored as text but never shown, never
    in an error message and never in the audit log (a change is logged as "replaced").
  - *Public or not.* A team feed also lists the lunch and Avoid events of its league, and
    info blocks only when they are public. New hand-made blocks are public by default (the
    choice sits at the top of the block form). Imported entries are staff-only unless an organizer
    sets the feed "public by default" or marks single entries public, because shared calendars
    often hold private entries. A per-entry choice survives later syncs.
  - *A held sync keeps the fetched entries* (title, time, place, category: never the address)
    on its history row so that "Apply anyway" applies exactly what an organizer saw, for up to ten
    minutes. The stored copy is cleared once a later attempt replaces it.

- **Retracted and no-show applications** (#590, decided 2026-12-09):
  - *Deleting an application always goes through the organizers.* A volunteer's "Retract
    application" only asks (with an optional reason) and can be cancelled while it is pending;
    an organizer deletes the application on the person's page ("Delete application"), whether
    or not a request is pending.
  - *What stays:* deleting it keeps a marker with the volunteer's first and last name, e-mail
    (lowercased), the kind (retracted, or did not show up), the reason they gave (or the
    organizer's), the date and the organizer who recorded it. Nothing else.
  - *Why:* so the organizers do not spend volunteer coordination again on people who retracted
    or did not show up. Legal basis: legitimate interest, Art. 6(1)(f) GDPR. The application
    form and the retract form say so in one sentence.
  - *Who sees it:* only this tournament's organizers, on the person's page and on Volunteer
    applications of a later application with the same e-mail. Not committees, not other
    tournaments (see #602).
  - *How long:* kept until deleted by hand for now; automatic deletion is #601.
  - *Audit log:* the marker's e-mail and reason are masked like a person's.
  - *An accepted volunteer who did not come* is marked as a no-show instead ("Mark as no-show" on
    the page Check-in): the application stays, as withdrawn, with the date, who marked it, the
    reason and whether the volunteer said so in advance. The organizers, those who manage all
    volunteers and the LOC mark it, undo it and see the list; league committees do not.
    The organizers of later tournaments the volunteer applies to see it with the application, and
    the LOC does unless the tournament they missed is private. If they had no account when it was
    recorded, it stays at that tournament. A confirmed bed, with its proof of travel, stays with the
    no-show until the organizers or the LOC free it on the Accommodation page. Undoing it deletes the record. A volunteer who
    deletes their profile deletes every no-show recorded for their account, at whichever
    tournament; one without a profile asks the organizers of that tournament to delete it, who undo
    it. The reason is masked in the audit log and
    blanked at the archive for those without "Retain my data"; the rest stays with the
    application and is deleted with it.

- **Enquiries: the contact page and e-mails to the tournament** (#690,
  proposed 2026-12-13, to be confirmed by the owner):
  - *What is kept:* the sender's name and e-mail address as they typed them or as the e-mail
    said, the subject, the text of each message, the staff's replies and notes, the status
    and who took it. Of an e-mail only the text is kept (cut after 20,000 characters): no
    HTML, no attachments (the enquiry says "attachment not kept").
  - *Who sees it:* organizers see every enquiry. A volunteer's question is seen by everyone
    who manages volunteers; an enquiry about a league by those who manage that league's
    volunteers. The person who asked sees their own questions and the replies, never the
    staff notes. Not other tournaments. A question sent with "None / other" has no tournament:
    the site admins read it (#847). When they hand it to a tournament, it is seen there like any
    other enquiry and leaves their page. The person who asked learns the name and the mailbox of
    that tournament only if it is public, they can see it, or they have a volunteer record there.
    The e-mail that tells the site admins of a new one names only its topic.
  - *A sender's address proves nothing.* An e-mail or a form entry whose address belongs to
    a volunteer is shown with that volunteer, with the note that a sender's address can be
    forged. Only a reply to one of our e-mails (its signed Message-ID) joins an existing
    enquiry.
  - *How long:* deleting an application deletes its enquiries. With the site switch on (see
    2026-12-17), archiving also deletes enquiries from volunteers who did not tick "Retain my
    data". Other enquiries stay until the tournament is deleted. Questions without a tournament are not deleted
    automatically; a site admin deletes them.
  - *Audit log:* the log masks the sender's name, address and subject in field changes. It
    never records message text. Entries about an e-mail show its subject as their label. Those
    about a question from the contact page show only its number, because that page asks for no
    subject and the enquiry shows the start of the message instead. Deleting an enquiry
    replaces that label with "[redacted]" on all its entries, whatever the site switch says.
    With it off, archiving deletes no enquiry, so their labels stay as they were.
    A question without a tournament writes no entry: not when it is sent, answered or deleted.
    Its entries start when a site admin hands it to a tournament.
  - *Mailbox access:* the server operator names the tournaments that may use each address in
    `ENQUIRY_MAILBOXES`. Only those tournaments can choose or share the inbox. The password
    stays in the deployment settings. It is not in the database, the audit log or any page.
    To avoid importing the same message twice, the app keeps its Message-ID or, if missing,
    its IMAP UID with a hash that identifies the mailbox and folder generation.

- **Volunteer privacy notice and the two opt-in boxes** (#692, proposed 2026-12-14; archive
  blanking, the start from earlier answers, the notice draft and who must tick it decided by
  the owner 2026-12-15):
  - *What is asked:* the volunteer form and the join-link form show a privacy notice and two
    boxes, both unticked: "Retain my data and my volunteering record for easier sign up in the
    future" and "Notify me of other RoboCup and related events that are looking for
    volunteers". To send either form, a volunteer must tick that they have read the notice,
    unless they already confirmed the text the tournament shows now. This applies to someone
    who already has a record at the tournament too, whether they applied themselves or the
    organizers entered them with their e-mail address. "Your data" on the profile page offers the same
    tick without requiring it.
  - *What is kept:* on the volunteer's record of that tournament: which text of the notice they
    confirmed and when, and since when each box is ticked. Every saved text of a notice is kept
    and never changed, so the record names the words that were read. A tick is refused when the
    post does not name the words the page showed (a hidden field of the form), or names other
    words because the text changed while the page was open. The form comes back with the text
    shown now and the choices as sent; nothing is saved until that text is confirmed.
  - *How long:* the answers are part of the application: deleting it deletes them, and the
    marker of a deleted application (#590) keeps none of them. A tournament's notice texts stay
    until the tournament is deleted, the site's for good.
  - *Archive* (only with the site switch on, see 2026-12-17): archiving a tournament
    (the Archive page or the Django admin) blanks the
    personal details of every volunteer there without "Retain my data", including people the
    organizers entered or imported, under the tournament row lock in the same transaction.
    Blanked: the contact address, the id from an imported CSV, gender, age, country, region, English
    level, languages, T-shirt size, dietary requirements, special requirements, the symposium answer, notes,
    preferences, the application
    note, why they volunteer and what they wrote about themselves, the retraction reason, the preferred leagues, the wishes, the referee answers (and the copies a decider last saw), the past
    tournaments they worked at, their availability, their custom qualifications and the warnings kept with their decisions
    (they quote the age, the level and the qualification values). Kept: the
    name, the sign-in account, the status and roles, the referee record and its matches, the
    decisions and comments on the application, the Cvent registration, the check-ins on site
    and the food vouchers collected, and the two answers. A database trigger also clears the
    dietary answers when a tournament changes to archived, even when something other than the
    app writes the change. Match records do not change. Archiving also deletes every
    application draft of the tournament that nobody sent, and every application whose address was
    not confirmed, with "Retain my data" ticked or not: they were never sent, so the tick was
    never given.
    It also deletes the enquiries linked to a volunteer without "Retain my data", with their
    messages, and the e-mails sent to that volunteer: the replies to those enquiries and the
    mail the volunteer mail log lists to them, also to an address they have since changed
    (decided 2026-12-17). Each such mail records the volunteer it went to; mail from before
    that record counts by the address they applied with or their account's, matched against
    the tournament's current volunteers. Mail of an application deleted before the archive
    keeps its row, with its volunteer link cleared. An enquiry from a sender who is no
    volunteer stays, and so does such mail to an address that a volunteer with "Retain my
    data" also uses. The archive page
    says how many volunteers it will blank, how many drafts and how many e-mails it will
    delete; it lists the enquiries it will delete (last message, sender, subject, status,
    number of messages) and marks those still waiting for an answer, which does not stop the
    archive. The message after archiving says how many it did. Archiving in the Django admin
    gives the same counts as a warning after saving. Unarchiving does not bring anything back.
    Nobody is e-mailed. The activity log records that each field was cleared and who archived
    (`archive_purge`), never a value before or after: every blanked field is masked there
    (decided 15 Dec 2026). Entries written before the release keep what they held (see "Audit
    log and deleted people" under Open). The entries about the deleted enquiries and e-mails
    stay, with the subject and the address masked. Those who ticked "Retain my data" keep
    everything. Withdrawing that tick after the archive blanks nothing; the volunteer asks the
    organizers, as for any deletion.
  - *The next tournament:* the answers are stored per tournament. A volunteer's first form
    at another tournament starts with the boxes as they answered them last (the record whose
    answers changed last, where withdrawing a box is a change); they can change them before
    sending, and the answer is stored for that tournament only. Leaving both boxes clear
    on the first submission counts as an answer even if there is no notice. A saved draft
    starts from its own boxes.
  - *"Notify me" is a record only:* nobody can read a list of these people or write to them
    yet (see Open).
  - *Minors:* no guardian step; the organizers review each application. The age field allows
    10 to 120, a rule from before #692.
  - *Who writes the notice:* a site admin sets the site's text in the Django admin; until then
    a built-in draft is shown. A confirmation keeps the wording that was read. Since Shape 84 a
    later change of the draft in the code replaces the earlier one on the site at once, unless an
    admin saved a text of their own; whoever confirmed the earlier one keeps that record and is
    shown that the notice changed.
    A text an admin saves always replaces the kept draft, even when a volunteer confirms the
    draft at the same moment. The admin counts a line break once, as the Settings page does,
    and refuses the text the site already shows, so the same words never get a second row.
    A tournament's organizers may replace it with their own text
    (Volunteer applications, Form). A blank site text with no tournament text means no
    notice is shown and none is confirmed.
    The tournament's own text can have translations. The record says which language the person
    read, and "Your data" shows the text in it. A corrected translation is asked again only of
    those who read it. A changed main text is asked again of everyone, except of those who read
    a translation that an organizer marked as "This translation still fits".
  - *A changed notice:* nobody is blocked. Volunteers can read the exact text they confirmed
    under "What is recorded" on "Your data". That page and their
    checklist say that the text changed since they confirmed it, and they can confirm the new
    one there. An organizer can send one e-mail about it (Volunteer applications, Form,
    with the number of recipients shown before sending; the owner decided this 2026-12-15): to
    every volunteer of the tournament who confirmed an older text and has an address. It is the
    saved text "Privacy notice changed" and links their page "Your data". A volunteer gets it
    once per text; the site never sends it on its own, and an archived tournament refuses it.
  - *A tournament copied from another* ("Copy the setup of"): starts with the other
    tournament's own notice text, saved as its own; its organizers can change it, and its
    volunteers confirm the copy. Nobody is e-mailed. A tournament on the site's notice is
    copied onto the site's notice.
  - *Who sees the answers:* the volunteer on "Your data", where they also change them, and
    whoever may open the person's page (organizers, and a sport's committee for the people of
    its sport), read-only. Not other tournaments. Anyone with a record at the tournament opens
    their own "Your data" there, whether the tournament is private or archived and whether
    their application was rejected, and can withdraw a box.
  - *Archived tournaments:* withdrawing a box works; ticking one or confirming the notice
    there is refused.
  - *Not asked:* people the organizers entered or imported, and applications from before the
    notice, have no answer. Their pages say "not asked".
  - *Audit log:* a changed answer is logged like any other change to the volunteer's record.
    The log never holds what archiving blanks: those fields are masked (see "Masked fields in
    the audit log").

- **Check-in: check-ins, food vouchers and dietary requirements** (Shape 6, decided by the
  owner). Three switches of a tournament (Volunteer applications, Rules), all off until its
  organizers turn them on.
  - *Check-ins and vouchers* are records of the tournament: who was checked in at which point on
    which day, who collected a food voucher on which day, when and by whom. The organizers, those
    who manage all volunteers (`tournament.volunteers.manage`), the LOC, the league committees and
    whoever has a role the organizers ticked "Can check volunteers in" on record and see them on the
    page Check-in, for every accepted volunteer: any desk checks anyone in. A committee or someone
    with such a role sees names, days, check-ins and vouchers there, no e-mail address and no
    dietary requirements, as on the Groups page. Volunteers get a reminder the day before their
    first day, set-up days included, and one on a day they are not checked in, if the organizers set a time. A check-in or a voucher counts as having helped: the application can no longer be
    deleted, as retracted or as did not show up. Archiving keeps them, like the status and roles.
  - *Dietary requirements* (`Person.dietary`, a list of fixed choices, and `dietary_note`, the
    volunteer's own entries, up to 200 characters) *and special requirements* (`other_limitations`, up
    to 500 characters: mobility, hearing, vision and the like, so health data) are asked on the volunteer and join-link forms only while the tournament asks
    for them. Only organizers, the LOC and those who manage all volunteers see them, on the
    application and the person's edit form; no other page lists them with a name. The catering page gives the counts
    per choice and per own text, without names, for the caterer; it never shows the special
    requirements. They are masked in the
    audit log, blanked at the archive for those without "Retain my data", and deleted with the
    application. The built-in privacy notice says who sees them.

- **Cvent system registration and the symposium** (Shape 7, decided by the owner). Only an
  international tournament registers its accepted volunteers there. The volunteer form asks "Will
  you attend the RoboCup Symposium?" (a setting) and whether they need a visa letter. Both are off
  until ticked.
  - *Who sees them:* the organizers (the execs), on the Cvent registration page
    (`core.people.registration.works_cases`). The LOC sees neither the page nor the file. The visa letter answer also shows on the application, to
    those who can see it (see "The days and the team").
  - *What leaves the site:* the Cvent file, a CSV of the accepted volunteers who are not registered
    yet, without the local ones (the LOC registers them), those who come with a team (they
    register with it) and those with a problem the organizers have not settled, and of those registered whose request for a visa letter was in no file yet:
    last and first name, e-mail, the league or sport they work in, country, when they applied, the
    case's state and when it last changed, and the visa letter answer. An organizer downloads it and
    uploads it to Cvent or sends it to the slot manager. The site sends it nowhere by itself.
  - *What comes back:* the list of who registered, exported from Cvent. It is read once and not
    kept; a row that does not match keeps the name or address Cvent has with the case, which the
    archive blanks for those without "Retain my data" and the audit log masks.
  - *The case:* requested, sent (when and by whom), registered (when and by whom). Marking
    someone registered sends them the text "Registered in Cvent" at once. The case is a record
    of the tournament: archiving keeps it. It is deleted with the application. It also keeps
    whether a file sent to Cvent said that they asked for a visa letter; the audit log masks that.
  - *The symposium answer* is shown to the same people and grants nothing. It is masked in the
    audit log, blanked at the archive for those without "Retain my data", and deleted with the
    application.
  - The built-in privacy notice names Cvent and what is passed on. The transfer happens for
    every volunteer accepted at an international tournament but the local ones and those who come
    with a team.

- **The days and the team** ([#841](https://github.com/robocup-junior/rcj-scoreboard/issues/841)).
  The volunteer form asks for an optional note about the days and whether the volunteer travels
  with a competing team, and its name. It also asks when they arrive and leave, or that they do not
  know yet, and, where the tournament offers beds, whether they stay with that team
  ([#842](https://github.com/robocup-junior/rcj-scoreboard/issues/842)). Whoever can see the volunteer's application reads them, and
  the visa letter answer. All of them are masked in the audit log, blanked at the archive for those
  without "Retain my data", and deleted with the application.

- **Visa letters** ([#851](https://github.com/robocup-junior/rcj-scoreboard/issues/851)). Where a
  tournament's organizers send the visa letters, they upload one PDF (at most 10 MB) for each
  accepted volunteer who asked. Such a letter can hold passport details.
  - *Who sees it:* the volunteer, with the account the letter was sent to, and whoever manages all
    volunteers. The letter's record keeps that account. While the volunteer is linked to another
    account, neither account opens the letter until the organizers upload it again. Uploading
    a letter for a volunteer without an account links the account of their address, and creates it
    if there is none. An access-checked view serves the file, never a public media URL. The e-mail
    to the volunteer links to their volunteer page and does not carry the letter.
  - *Kept* for everyone, "Retain my data" or not and whatever the site switch says, at the archive
    and also when the application is deleted: the letters are records of the tournament (decided
    by the owner, 2026-12-29). The letter of a deleted application is listed on the page "Visa
    letters" under the volunteer's name, and only those who manage all volunteers open it. The
    privacy notice says so, and so does the volunteer page of someone who has a letter, where they
    retract the application.
  - *Deleted:* when the organizers replace or remove it, and with the tournament. Deleting the volunteer's account keeps the letter, without its link to the account;
    then only those who manage all volunteers open it.
  - *Audit log:* the file and its name are masked.
  - Where Cvent sends the letters, the Cvent file says who asked, and the scoreboard holds none.

- **Accommodation and proof of travel** (Shape 4, decided by the owner). While a tournament
  offers beds, a volunteer ticks in their application that they would like accommodation support.
  Once accepted, an organizer or the LOC opens a form for them; at an international tournament the
  bed is confirmed only once their registration is complete. It
  asks how they travel, the days, the room they prefer, special requests, and a proof of travel
  (files or a link, asked and required only for a flight or a train; only drivers give their
  travel times).
  - *Who sees it:* the volunteer, and those who confirm beds: whoever manages all volunteers and,
    at an international tournament, the LOC (`core.people.accommodation.confirms_beds`). Nobody
    else. The tick also shows on the application, to those who can see it. The files are served
    only by an access-checked view, never from a public media URL.
  - *Mail:* the LOC can write to the tournament's volunteers from Mail,
    one, several or all, without "Email teams of the league and read the outgoing messages": they
    send at once, with no drafts and no scheduling. Their mails take the normal send path and are
    listed in Outgoing messages, where the organizers see them, and the LOC the emails to
    volunteers (`core.mail.compose_views._LocMailMixin`). A league committee sees there which
    automatic emails went to the volunteers of its league and whether they arrived, but cannot
    open them.
  - *Email volunteers:* the organizers and the LOC also write to people who were not accepted or
    withdrew, one at a time. An organizer can tick "Can email volunteers" on one of the
    tournament's own roles; whoever has it sees the names of the accepted volunteers there and
    writes to them. Only the organizers and the LOC give someone such a role.
  - *Files:* at most 10 per request and 50 MB each, stored under `MEDIA_ROOT`. The volunteer
    deletes any of them at any time.
  - *Deleted:* the proof (files, link and its note) when the volunteer no longer needs a bed,
    when the application is retracted or deleted, and at the archive for everyone, "Retain my
    data" or not (with the site switch on, see 2026-12-17). The archive also blanks the
    free note, the room and how they travel, and the arrival and departure times on the person, for those without
    "Retain my data"; the nights and the decision stay as a record of the tournament. Declining
    an application keeps its bed request, because an approver can take the decline back; the
    confirmers do not see it meanwhile.
  - *Audit log:* the notes, times, link and file names are masked: the entry says who asked
    or decided and which nights were asked and confirmed (the beds are counted by night), never
    which ticket.
  - *Consent:* the form says who sees the proof and when it is deleted, and whoever asks for a bed
    ticks that they agree.
  - *Backups:* every backup run copies all uploads, artwork and proof included, into a media
    snapshot beside its database dump (`backup_nightly`, `docs/runbook-restore.md`). A snapshot
    is deleted with its dump: five-minute ones after one hour, hourly ones after 48 hours, daily
    ones once they are no longer the last copy of one of the latest 30 days or of one of the
    latest 12 completed months with backups. A proof deleted from the scoreboard can therefore
    stay in the local backups for about 13 months, and longer when some of those months have
    no backup. The optional encrypted off-site copy moves deleted files
    into dated version folders that the scoreboard never prunes; their retention is whatever
    the operator sets on the remote.

## Tournament downloads

Hosts can download a private ZIP from Tournament settings before or after archiving.
The copy includes internal results, referee names and assignments, every submitted
version of a team's document answers with the files and inline images it handed in,
every submitted review with its scores, comments and reviewer name (the full name,
or the e-mail address when no name is set, as the review pages show organizers), and
every submitted interview score with its comments, interviewer name and the team's
interview result. For a review or score marked as a conflict of interest the copy
includes the reason the reviewer or interviewer gave, and it says when one was
unassigned. The owner decided on 2026-12-16 and 2026-12-17 that judging is part of the
competition record. Drafts and scores or reviews not yet submitted stay out. A
handed-in file missing from storage is skipped and listed in the ZIP's README. The
audit CSV lists actions, actor and object IDs, and changed field names. It leaves out
record descriptions and field values, which may contain personal data even after
deletion. The JSON snapshot includes selected competition fields and excludes login
credentials, contact records, private notes and other uploaded files. Updates and
deletions on the server cannot change a copy a host has downloaded.

## Open

- **Retention of team contact and mentor emails in the audit log.** Whether and when those
  entries are eventually deleted (see Decided, 2026-10-29).
- **Mail tracking on archived tournaments.** Whether opens and clicks should stop being
  recorded once a tournament is archived (see Decided, 2026-10-29).
- **Notification records.** The delivery log, its tracking events and the opt-in records
  are kept with the tournament and are not purged by the archive. Whether and when to delete
  them is open. A visitor's follow-by-email address is deleted on archive, and so is the
  address in the mail rows sent to it (confirmation, reminders, change notices); the rows
  stay without an address. Both only with the site switch on (see Decided,
  2026-12-17).
- **Self-service team accounts.** "Anyone may start a team" does not exist yet; to be designed
  later.
- **Audit log and deleted people.** Should entries of deleted volunteers or accounts be
  anonymised or expire after a set time? Today they are kept (see Decided, 2026-10-29).
- **GDPR deletion requests.** A `user delete` management command (remove or anonymise an
  account and its personal data on request) is deferred to this document; no command exists
  yet. It has to settle the audit log question above first.
- **Consent when a contact row's person changes.** The organizer records the new person's consent
  in the same edit; review whether a separate confirmation from the contact is needed.
- **Notifications are on by default.** Notifications are on by default; depending on how we
  notify, some form of authorization or consent may be needed. Review before production.
- **Writing to the people who ticked "Notify me of other events"** (#692). Who may read that
  list or write to them, and for which events? Today nobody can: there is no list and no mail.
  A follow-up issue will settle it.
- **Who may edit the site's notice text** (#692). Today a site admin in the Django admin; a
  tournament's organizers replace it for their tournament.
