# Data protection and retention: open questions and decisions

A short log of what the scoreboard keeps about people, and what has been decided or is still
open. Add an entry (with its date) whenever a decision is made or changed.

## Decided

- **Audit log entries keep personal data of deleted volunteers and accounts.** Names and
  emails stay in the entries written before the deletion. Decided 2026-10-29: kept for now,
  to be revisited (see Open).
- **Team contacts' Discord/WhatsApp data** ([#384](https://github.com/robocup-junior/rcj-scoreboard/issues/384)):
  visible to staff only, the contact's consent is recorded, and the data is not deleted with
  the archive when the contact opted in.
- **Inspection photos** ([#380](https://github.com/robocup-junior/rcj-scoreboard/issues/380))
  are kept at their original resolution.
- **Masked fields in the audit log.** The log records that a value was set, changed or
  cleared, never what it was, for: referee notes, a volunteer's personal fields (gender, age,
  country, notes, preferences) and `Volunteer.external_id`. Other audited fields are stored
  as written.

## Open

- **Audit log and deleted people.** Should entries of deleted volunteers or accounts be
  anonymised or expire after a set time? Today they are kept (see Decided, 2026-10-29).
- **GDPR deletion requests.** A `user delete` management command (remove or anonymise an
  account and its personal data on request) is deferred to this document; no command exists
  yet. It has to settle the audit log question above first.
