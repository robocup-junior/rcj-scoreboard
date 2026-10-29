# Data protection and retention: open questions and decisions

A short log of what the scoreboard keeps about people, and what has been decided or is still
open. Add an entry (with its date) whenever a decision is made or changed.

## Decided

- **Audit log entries keep personal data of deleted volunteers and accounts.** Names and
  emails stay in the entries written before the deletion. Decided 2026-10-29: kept for now,
  to be revisited (see Open).
- **Team contacts' Discord/WhatsApp data** ([#384](https://github.com/robocup-junior/rcj-scoreboard/issues/384)):
  visible to staff only, the contact's consent is recorded, and the data is not deleted with
  the archive when the contact opted in. Two consent flags: consent to store Discord/phone at
  all, and a separate opt-in to keep them after the archive.
- **Team contact and mentor emails stay readable in the audit log** (host-only). Decided
  2026-10-29: it must be possible to trace, for example, why someone was not notified.
- **Open sign-up stays.** Anyone can request a login link and gets an account; permissions
  are granted separately.
- **Inspection photos** ([#380](https://github.com/robocup-junior/rcj-scoreboard/issues/380))
  are kept at their original resolution.
- **Masked fields in the audit log.** The log records that a value was set, changed or
  cleared, never what it was, for: referee notes, a volunteer's personal fields (gender, age,
  country, notes, preferences) and `Volunteer.external_id`. Other audited fields are stored
  as written.
- **Mail open and click tracking continues on archived tournaments.** Decided 2026-10-29:
  opens and clicks of mails sent for a tournament are still recorded after it is archived
  (the links are tracking links anyway). May change later (see Open).
- **Sport committees see volunteers' age, gender and preferences** on their sport's volunteer
  page. Decided 2026-10-29, intended: they plan the volunteers.

- **iCal calendar export and import** ([#411](https://github.com/robocup-junior/rcj-scoreboard/issues/411)).
  Decided 2026-10-29.
  - *Export feeds* (event, league, team, referee) contain team names, times and places only:
    no referee names on a team feed, no results, no contacts, no staff text or notes, and no
    draft or cancelled matches. A referee feed has the referee's own assignments and no
    co-referee names. The whole-event feed is a staff link (hosts create it).
  - *Links are bearer secrets.* Anyone with a link sees those times. The token is random,
    unique, revocable and rotatable at once, never put in a mail, never written to the audit
    log or to the application logs. The time a link was last used is stored (at most once an
    hour). Team links are created by the team's own contacts from My teams; hosts can list
    them to hand out, never referee links.
  - *Imported calendars* read only the title, start and end, place, category and recurrence of
    each entry. Descriptions, attendees, organisers, attachments and links are dropped on
    purpose. The feed address is a secret (a calendar's "secret address" works as a
    password): only hosts can see its host name, it is stored as text but never shown, never
    in an error message and never in the audit log (a change is logged as "replaced").
  - *Public or not.* A team feed also lists the lunch and blocked periods of its league, and
    info blocks only when they are public. New hand-made blocks are public by default (the
    choice sits at the top of the block form). Imported entries are staff-only unless the host
    sets the feed "public by default" or marks single entries public, because shared calendars
    often hold private entries. A per-entry choice survives later syncs.
  - *A held sync keeps the fetched entries* (title, time, place, category: never the address)
    on its history row so that "Apply anyway" applies exactly what the host saw, for up to ten
    minutes. The stored copy is cleared once a later attempt replaces it.

## Open

- **Retention of team contact and mentor emails in the audit log.** Whether and when those
  entries are eventually deleted (see Decided, 2026-10-29).
- **Mail tracking on archived tournaments.** Whether opens and clicks should stop being
  recorded once a tournament is archived (see Decided, 2026-10-29).
- **Self-service team accounts.** "Anyone may start a team" does not exist yet; to be designed
  later.
- **Audit log and deleted people.** Should entries of deleted volunteers or accounts be
  anonymised or expire after a set time? Today they are kept (see Decided, 2026-10-29).
- **GDPR deletion requests.** A `user delete` management command (remove or anonymise an
  account and its personal data on request) is deferred to this document; no command exists
  yet. It has to settle the audit log question above first.
