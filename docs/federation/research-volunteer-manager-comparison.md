# Research: volunteer manager, Supabase app vs. Stefan's Django branch

Date: 2026-10-08. Read-only comparison of (1) the live React + Supabase app
at `robocup-junior/rcj-volunteer-manager` and (2) branch
`feat/volunteer-manager` in this repo, to inform the port described in the
federation notes (layer 9). Decision taken: port (1) in full into a new
Django app on a new branch, lifting (2)'s CSV import, roles, assignments and
preferences into it. Nothing in (1) may be lost; flows need not be identical.

## A. What the Supabase app does

File references are into `rcj-volunteer-manager`; `schema_backup.sql` is the
production schema dump of 2026-07-11.

| Feature | Pages | Tables | Where | Notes |
|---|---|---|---|---|
| Volunteer profile | Profile, UserProfileView | `volunteers` (primary_email, region, gender, birth_year, tshirt_size, english_proficiency, other_languages, dietary_requirements, comments, past_robocup_events[], volunteer_statement, age_confirmed) | schema_backup.sql:249-267 | Owner-by-email via JWT; admin/exec view. Autosave with draft recovery (`useFormDraft`, EventApplication.tsx:33) |
| Event application | EventApplication | `volunteer_events` (acceptance_status, chair_confirmation_status, assigned_event_league_id, waiting_list_status, travel_plans, travelling_with_team, team_name, travelling_with_volunteer, volunteer_name, symposium_attending, needs_more_info, volunteer_notes, registration_status, details_to_chair_status, submitted_at) | :211-232 | One row per volunteer per event (UNIQUE :360). Field-level protection by trigger (see F) |
| League preferences | EventApplication | `volunteer_league_preferences` (rank 1 or 2) | :234-240 | |
| Role interests | EventApplication | `volunteer_role_interests` | :242-247 | within chosen leagues |
| Event leagues | EventApplication, LeagueChair | `event_leagues`, `leagues` | :119-124, 146-150 | |
| Support cases | Support, EventApplication | `support_cases` (type registration/accommodation/visa_letter, status not_requested→requested→in_progress→completed/not_needed/withdrawn, assigned_to_user_id, notes) | :176-185 | UNIQUE(volunteer_event_id, type) |
| Enquiries | Enquiries | `enquiries` (category league/accommodation/registration/general, league_id, status, assigned_to, staff_notes, emailed_at), `enquiry_messages` | migrations/add_enquiries.sql:47-80 | routed via chairs_league()/has_role() |
| Accommodation | AccommodationBooking, EventManagement | `accommodation_bookings` (1:1 with application; dates, room_preference, special_requests, submitted_at, data_consent, proof_of_travel_link, travel_mode), `accommodation_inventory` (building, room, bed_label, attributes jsonb, status), `accommodation_assignments` (1:1 both ways) | :36-70 | |
| Withdrawn applications | Applications | `withdrawn_applications`: copy of all application fields plus JSONB snapshots of volunteer, availability, leagues, preferences, role interests, support cases, booking; withdrawn_at/by/reason | :269-302 | immutable audit trail |
| Email | EmailLog, EmailTemplates | `email_log` (type, status queued/sent/failed/sending, sent_at, error, custom_message), `email_templates` (type UNIQUE, subject, body) | :97-117 | Edge functions send-email, process-email-queue, send-enquiry, reply-enquiry. Templates are global, not per event |
| Chair packets | LeagueChair | `chair_packets` (status pending/sent/acknowledged, content_snapshot jsonb, sent_at) | :72-81 | |
| Daily attendance | OnsiteOps | `daily_attendance` (date, checked_in, food_voucher_collected, recorded_by/at ×2) | :83-95 | UNIQUE(volunteer_event_id, date) |
| On-site check-ins | OnsiteOps | `onsite_checkins` (checkpoint registration_desk/ref_training, status present/absent) | :152-161 | |
| Availability | EventApplication | `volunteer_availability` (date, available) | :196-202 | |
| Local volunteers (LOC) | LocalVolunteers, InternationalVolunteersSummary | region match `volunteers.region` vs `events.host_region`, trimmed/lowercased | :521-560 | `loc` role is event-scoped this way |
| User roles | UserManagement | `user_roles` (role admin/exec/league_chair/support/onsite_ops/volunteer/loc, event_id, league_id) | :187-194 | `has_role()` ignores the scope columns |
| Exports | ExecDashboard, LeagueChair, Support, LocalVolunteers | CSV (Cvent format) | views | |
| Dashboards | Index, ExecDashboard, LeagueChair, Support, OnsiteOps, LocalVolunteers, VolunteerSummary | aggregates | src/pages | realtime via postgres_changes |

Enums (schema_backup.sql:18-33): acceptance_status (pending, pending_chair,
accepted, denied, withdrawn); chair_confirmation_status (confirmed, tbc,
denied, withdrawn, local_confirmed, local_tbd, other_role);
registration_status (not_required, local_rego, not_started, in_progress,
submitted, confirmed, issue); details_to_chair_status (to_go_to_chair,
details_sent, na); waiting_list_status (none, waitlisted); email_type
(welcome, visa_letter, registration, accommodation_info,
loc_volunteer_approved, reminder, other, application_received,
application_reminder, loc_application_received, loc_welcome).

Events (`events`, :126-144): name, slug, start/end dates, form_close_date
(single deadline), timezone, volunteer_form_intro, role_descriptions_url,
accommodation_form_intro/start/end/enabled, event_email, host_region.

## B. What Stefan's branch does

`git show origin/feat/volunteer-manager:core/models_volunteer.py` etc.
18 commits, all 2026-09-30, ~4.4k lines, migration `core/0020` (number
collides with other branches).

| Model | Fields | Scope |
|---|---|---|
| VolunteerRole (:31-77) | tournament, league (nullable = general role), name, position | tournament; UNIQUE per (tournament, league, name) |
| VolunteerEvent (:79-104) | tournament, name, year | past events for experience tracking |
| Volunteer (:106-238) | tournament, external_id, first/last name, email (normalised), gender, age 10-120, country, english_proficiency, experience M2M, notes ≤1000, user FK, assigned_league | tournament; UNIQUE (tournament,user), (tournament,email), (tournament,external_id) |
| VolunteerLeaguePreference (:240-270) | volunteer, league, rank 1-20 | form shows top 2 |
| VolunteerRolePreference (:314-335) | volunteer, role | unranked wish list |
| VolunteerAssignment (:337-357) | volunteer, role | what they got, several allowed |

CSV import (`core/csv_import_volunteer.py`): columns id, first_name,
last_name, email, gender, age, country, english_proficiency, experience,
league_preferences, role_preferences, assigned_roles, notes; `_Catalog`
matching external_id → email → name, case-insensitive, with an `_Ambiguous`
sentinel so nothing is silently overwritten; "League · Role" parsing with
·, / and - separators; upload → preview → confirm with session storage
(`core/views/volunteer.py:150-200+`).

Views: list with filters q/base/league/role/unassigned and staffing counts,
CRUD, inline assignment, autosave, statistics per sub-league. Forms with
proxy fields and validation (2nd choice ≠ 1st, role wishes within chosen
leagues). Tests: access control (host-only), filters, CSV round trip, forms,
factories.

Not present: events/applications, status workflow, scoped roles, email,
support, enquiries, accommodation, check-in/attendance, LOC, dashboards,
drafts.

## C. #189 requirements vs. the two

The Supabase app meets roughly 90% of #189. Gaps: three separate deadlines
(application open, waitlist start, final close) are a single
`form_close_date`; no Rescue-CMS reviewer handoff; some email automation
(acceptance/waitlist/denial sends) is manual. Stefan's branch covers ~20%:
profile fields (missing tshirt_size, dietary_requirements, other_languages,
volunteer_statement), staffing and CSV.

## D. Mapping Supabase → Django (for the port)

Naming trap: Supabase `volunteer_events` **is the application**; Stefan's
`VolunteerEvent` is a past event. Use `VolunteerApplication` for the former
and keep `PastEvent`/experience for the latter.

- `volunteers` → node-wide `Person` profile (federation layer 7). Keep
  `region` as text on import, then map to `Region`. Add tshirt_size,
  dietary_requirements, other_languages, volunteer_statement, age_confirmed,
  birth_year (replace age). comments → notes (allow 2000).
- `volunteer_events` → `VolunteerApplication(person, tournament)` with the
  five status enums as CharField choices, travel fields, submitted_at;
  UNIQUE(person, tournament).
- `events` → `Tournament` (plus a volunteer-settings object: form intro,
  role descriptions URL, accommodation settings, event_email, host_region
  → `Region`). Deadlines: keep one close date first, add waitlist/final
  later.
- `event_leagues` → existing `League` per tournament.
- `user_roles` → additional roles on `TournamentMembership` (admin, exec,
  league_chair with league, support, onsite_ops, loc).
- `support_cases`, `enquiries` + `enquiry_messages`, `accommodation_*`,
  `email_templates`, `email_log`, `chair_packets`, `daily_attendance`,
  `onsite_checkins`, `volunteer_availability`, `withdrawn_applications` →
  one model each, same fields; enums → choices; JSONB → JSONField.
- Preferences: use Stefan's `VolunteerLeaguePreference` (rank ≤ 20) and
  `VolunteerRolePreference`, re-pointed at the application.

## E. Migration

- Volume: schema dump has no data; expect per event roughly 3-7k
  applications, 5-10k league preferences, 2-5k role interests, 200-800
  support cases, 300-1200 bookings, 50-200 enquiries, 500-2000 email log
  rows, 500-1500 attendance rows, 1-2k check-ins, 100-300 withdrawals.
- Identity: profiles are linked to logins by email (case-insensitive).
  Match `lower(primary_email)` to `Person.email`; create missing people;
  flag ambiguities for manual review.
- Preserve verbatim, never recompute or re-trigger: all status columns,
  `assigned_to_user_id`, staff notes, `submitted_at`, chair packet
  `sent_at`, attendance and check-in rows, the whole `email_log` (do not
  retry failed sends), enquiry status, withdrawn snapshots.
- Consent: only `accommodation_bookings.data_consent` exists; import it as a
  consent row with the migration date and a note. Everything else is asked
  fresh under the federation consent model.
- Cut over between events, never mid-cycle.

## F. Business rules living in Postgres that the port must reproduce

- `has_role(user, role)` (:491) — role check, ignores event/league scope.
  Port as scoped membership checks and fix the scope while doing so (#118).
- `chairs_league(user, league)` (:449) — league chair for a league. Used by
  chair packets, enquiry routing, chair email access.
- `chair_can_see_volunteer(volunteer)` (:432) — chair sees volunteers whose
  application is assigned to one of their leagues.
- `loc_can_access_volunteer(volunteer)` (:521) and
  `loc_can_manage_volunteer_event(application)` (:542) — `loc` role for the
  event and `volunteer.region == event.host_region` (trimmed, lowercased).
- Trigger `prevent_applicant_support_case_staff_write` (:564) — applicants
  may only insert with status `requested`; may not change status,
  assignment or notes.
- Trigger `prevent_volunteer_self_status_update` (:592) — applicants may not
  change acceptance_status, chair_confirmation_status,
  assigned_event_league_id, registration_status, details_to_chair_status,
  waiting_list_status; and autosave may not revert registration_status to
  not_required/not_started once staff started processing
  (`VOLUNTEER_CONTROLLED_REGISTRATION_STATUSES`, EventApplication.tsx:43).
  Applicants may edit travel_plans, travelling_with_*, team_name,
  volunteer_name, symposium_attending, needs_more_info, volunteer_notes.
- Trigger `queue_application_received_email` (:614) — after insert of an
  application, queue `application_received`.
- RPC `queue_draft_application_reminders(event)` (:636) — queue
  `application_reminder` for pending applications with no submitted_at.
- Policy groups: role-based (admin/exec/support on accommodation, attendance,
  templates, roles), owner-by-email (bookings, support cases, own emails),
  role-scoped (chair packets, LOC email log). Reproduce as queryset filters
  plus a permission test matrix (who can see/edit what, per role).

## G. Risks

- Email: Supabase edge functions are serverless; the node needs its own
  queue worker (the cron container pattern from slot-manager fits).
- No row-level security in Django: every rule above becomes view/queryset
  code; cover with a test matrix, not spot checks.
- Open security items in the Supabase app to not carry over: #192 (policies
  `TO public`), #183 (edge function trusts unverified JWT).
