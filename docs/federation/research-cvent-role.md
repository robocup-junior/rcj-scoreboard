# Research: Cvent's role in rcj-slot-manager

Date: 2026-10-08. Read-only reading of `robocup-junior/rcj-slot-manager`
(`slots/cvent_api/`, `slots/models/`, `cvent_config.yaml`, CLAUDE.md,
docs/) to answer: is Cvent the system of record, or a required system that
slot-manager steers? Feeds federation layer 15.

## Verdict

**Required-but-steered.** Slot-manager holds the authoritative state for
team identity, participants, the registration workflow, payment
reconciliation and decline/remind actions. Cvent is authoritative only for
RSVP status, custom-question answers, orders/payments and email delivery.
`docs/cventbot/cvent_integration_plan.md` says "Cvent is source of truth for
registration data", which in practice means RSVP state and questionnaire
answers, not identity.

## Data flow

| Entity | Direction | Trigger | Authoritative |
|---|---|---|---|
| Team | local → Cvent (contact upsert + invite) | user clicks Import (`importer.py:201-469`) | slot-manager; `Slot.cvent_attendee_id` is the child key |
| Participant | Cvent → local (`ParticipantSeasonProfile` from custom-question answers, passport data) | nightly sync (`ops/refresh_cvent_event.py:67-298`) | hybrid: local identity, Cvent answers |
| RSVP status | Cvent → local | nightly sync | Cvent |
| Decline | local → Cvent (attendee status Declined) | admin action | slot-manager |
| Payments | local → Cvent (POST transaction) | admin form (`importer.py:475-593`) | slot-manager reconciles offline charges |
| Validation fields | local → Cvent internal questions | nightly writeback (`bulk.py:93-166`, `_fetch.py:742 get_cvent_updates`) | slot-manager computes |
| Invitations, reminders, regrets, letters | local orchestrates, Cvent sends | admin action / scheduled | slot-manager decides, Cvent delivers |

Keys: `Slot.cvent_attendee_id` (unique), `ParticipantSeasonProfile.cvent_attendee_id`,
`PaymentReconciliation.cvent_attendee_id`. Teams originate locally; the Cvent
attendee is created as a child of the local team.

## Writes to Cvent

Contact upsert, custom-field update, invite (POST attendee), send email,
decline attendee, validation writeback, post transaction. All are
human-triggered (UI button, form) or human-scheduled (cron, "Sync now").
CLAUDE.md line 17 forbids autonomous writes to external systems.

## What only Cvent provides

Event registration UI and RSVP, custom-question answers, orders/payments,
email delivery, invitation lists (Junior Teams, Major Teams, Organization,
Volunteers). Not unique any more: certificates (now generated in slot-manager,
#862, #871), team identity, volunteer rosters (#214 looks at Supabase).

## If the hub owns qualification and registration

- Still pushed to Cvent: qualified registrations (contact + attendee),
  payment transactions while Cvent bills, optionally email orchestration.
- Still read: orders/payments, RSVP status while participants RSVP there,
  custom-question answers until the hub collects them itself.
- Needs redesign: nightly sync, participant profile sync, payment
  eligibility filtering (`payment_eligibility.py`), validation writeback,
  invitation-list management.
- Cvent stays a hub-side adapter; nodes never talk to it.

Related issues: #862 (closed: no certificate links to Cvent), #871, #214,
#609 (re-point a team's Cvent invitee). No open issue targets decoupling,
but slot-manager has been reclaiming Cvent's roles piece by piece.
