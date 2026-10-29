# Data protection and retention: open questions and decisions

A short log of what the scoreboard keeps about people, and what has been decided or is still
open. Add an entry (with its date) whenever a decision is made or changed.

## Decided

- **Audit log entries keep personal data of deleted volunteers and accounts.** Names and
  emails stay in the entries written before the deletion. Decided 2026-10-29: kept for now,
  to be revisited (see Open).
- **Team contacts' Discord/WhatsApp data** ([#384](https://github.com/robocup-junior/rcj-scoreboard/issues/384)):
  - **Who sees it:** hosts, committees, admins and scorekeepers. Never public, never in exports.
  - **Consent:** two flags on the contact. `consent_at` (with `consent_by` and
    `consent_source`) records consent to store the Discord handle and phone at all; a database
    constraint refuses a handle or phone without it. `keep_after_archive` is a separate
    opt-in to keep them after the archive (it needs consent too).
  - **Archive:** archiving a tournament (the Archive page or the Django admin) deletes the
    handle, phone and consent of every contact without `keep_after_archive`, under the
    tournament row lock, in the same transaction. Unarchiving does not bring them back. The
    confirm page shows how many contacts are affected.
  - **Audit log:** the values are masked (`[redacted]`); the log shows only that they were
    set, changed or cleared, and who cleared them on archive.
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
