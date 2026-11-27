# People and accounts: one person record, standalone or slot manager

Status: approved 2026-11-20. Refs #551, #251, #282, #283, #188, #189, #397.

## Phases

1. **Standalone first** (user, 2026-11-20): Person, roles, role assignments, the referee add-on,
   the data migration, the People pages and the volunteer form. **Changed (user request
   2026-11-21):** the `people_source` setting ("Entered here" / "Slot manager", with
   `slot_manager_season`) now exists in phase 1, on the tournament create and settings forms,
   with a placeholder link (`settings.SLOT_MANAGER_URL`; empty shows "(link coming)") and no
   slot manager API calls. "Slot manager" hides Volunteer applications (its pages answer with a
   notice), the volunteer form points to the slot manager, and **the scoreboard serves no join
   links** (user, 2026-11-22): no default links are made, the Join links page, its new/edit/delete
   routes and `/join/<code>` answer with a notice pointing to the slot manager and create nothing,
   and the sidebar has no Join links item. The switch is per tournament and only read where links
   are served: no link field is ever written when it flips, so switching back to "Entered here"
   makes the links work as they did (a link organizers had switched off stays off).
2. **Slot manager:** the sync and the read-only fields, once the slot manager endpoints exist.
   The user builds those in `rcj-slot-manager`; the contract below is also saved there as an
   uncommitted draft (`docs/superpowers/specs/2026-11-20-scoreboard-people-api-design.md`).

The model fields the sync needs (`source`, `slot_manager_person_id`, `from_sync`,
`TeamContact.slot_manager_person_id`) come in phase 2 with the sync, not before.

## Why

Today one human can be up to five records in a tournament: a sign-in `User`, a `Volunteer`
(`core/models_volunteer.py`), a `soccer.Referee`, a `VolunteerRequest` and one or more
`StaffGrant` rows, tied together only by e-mail or an optional FK. There are two role vocabularies
(`VolunteerRole` labels and the fixed roles in `core/roles.py`) and two sidebar items
("Volunteers" and "Volunteer Accounts") with two permission gates. Every linking bug comes from
that split.

The scoreboard must also work in two settings:

- **Standalone:** the site admin sets up the tournament, adds people by e-mail and makes them
  committee; volunteers apply through a short form and are approved here.
- **With the slot manager** (`rcj-slot-manager`): teams, mentors, team members, volunteers and
  committee members come from there, and every account that comes from there can sign in.
  Volunteers are approved in the slot manager; the scoreboard committee assigns their roles.

## Goals

- One record per human per tournament: **Person**.
- One list of on-site roles per tournament; a role may carry one fixed permission set. Giving
  someone a role gives them its permissions.
- A tournament setting chooses where people come from: entered here, or the slot manager.
- One "People" area in the sidebar. The "Volunteer applications" page exists only in standalone
  tournaments.
- A read-only slot manager API contract the scoreboard pulls from.

## Non-goals

- Signing in through RoboCup's Keycloak (sso.robocup.org). Sign-in stays the e-mail link,
  matched by e-mail. Keycloak can come later; nothing here blocks it.
- Writing assignments back to the slot manager.
- Team self-registration (#524).
- Judge pages for Rescue and OnStage (#296).
- Changing how CatiGoal imports matches.

## Anti-goals (a failure even if it works)

- One human ending up as two staff records in one tournament (for example a referee who also
  applied as a volunteer). A mentor who also volunteers is one Person plus one team contact
  (different sides), linked through the same slot manager `person_id`.
- Data from the slot manager edited here and silently overwritten by the next update.
- Passport data, birth dates or other fields the slot manager whitelist leaves out
  (slot manager ADR 0009) being stored here.
- An applicant getting any permission before someone approves them.

## Approaches considered

- **A. Merge the two pages, keep the records.** Cheapest, but the five-records problem stays and
  the slot manager import would have to write to `Volunteer`, `Referee` and `StaffGrant`
  separately. Rejected.
- **B. One Person record per tournament, referee as a soccer add-on.** Chosen by the user.
- **C. One person record shared across tournaments.** Profiles would carry over, but
  `docs/data-protection.md` deletes personal data per tournament and the slot manager works per
  season anyway. Rejected.

## Decided

### Data model

**Person** (new, `core`), one per human per tournament:

- `tournament`, `user` (nullable until first sign-in), `email` (nullable: CatiGoal referees
  arrive with a name only), `first_name`, `last_name`, `notes` (organizers only).
- `source`: `local` or `slot_manager`.
- `slot_manager_person_id` (the slot manager's account id; nullable), plus the other
  slot-manager ids the sync needs (application id).
- `status`: `applied`, `approved`, `declined`, `removed` (`removed` = gone from the slot manager
  feed; history kept, permissions not in effect, sign-in to the tournament's staff pages gone).
- Application fields (filled by the form or by the slot manager): ranked role wishes (up to
  three; the existing `preferred_roles` shape `{rank, role_name, league}` from the slot manager,
  role ids for the local form), days available, T-shirt size, languages, a short note.
- Profile fields the volunteer list already holds and the slot manager sends (country, English
  level, past tournaments ticked) move over from `Volunteer`, and so do `gender` and `age`:
  gender and age stay (user, 2026-11-20); the volunteer form asks for them, both optional.
- `external_id` (phase 1): the id from the system a CSV came from, carried over from
  `Volunteer.external_id`. The volunteer CSV import keeps matching on it, then e-mail, so
  re-imports update people instead of duplicating them. In phase 2 the slot manager sync uses
  `slot_manager_person_id` instead.
- Unique: `(tournament, Lower(email))` only where e-mail is set, `(tournament, user)` where
  user is set, `(tournament, external_id)` where set; phase 2 adds `(tournament,
  slot_manager_person_id)`.

**CSV imports (phase 1):** the volunteer CSV import writes Person (and role assignments for its
role columns); the referee CSV import writes Person plus the referee add-on, matching an existing
person by e-mail first, then by normalised name as today. Both keep their preview/confirm flow.

**Role** (replaces `VolunteerRole`): per tournament, what someone does on site ("Maze judge",
"Registration desk", "Soccer referee"). Optional sport and optional league; optionally carries
one permission set key from `core/roles.py` (`soccer.committee`, `rescue.inspector`, ...); a
soccer role may be marked "referee". The permission sets stay fixed in code, guarded by
capabilities, as decided on 2026-10-20. *(Call: sport on the role, so committee approval can
follow it; a role with neither sport nor league is decided by organizers only.)*

**The referee role carries no permission set** (user, 2026-11-22): it is the built-in soccer
role marked "referee" and nothing else. A referee edits the result of their own assigned
matches (through the referee add-on, as before this change) and sees nothing more: results entry
for every match and the teams' contact details (Discord, phone) belong to the **Soccer
committee**, which holds them with its other soccer capabilities. There is no separate results
desk or scorekeeper role. Because it has no permission set, giving the referee role needs no
e-mail address and no sign-in account, a Referee wish is pre-ticked on approval without
granting anything beyond refereeing, and it is never a default role.

Only organizers create roles, edit them, or set and change a role's permission set (changing it
re-permissions everyone holding it). Assigning stays gated by the permission set, as
`grantable_roles` (`core/scopes.py`) does today: a sport committee may assign roles without a
permission set or with a non-committee set of its own sport; organizers may assign every role.

**Default roles and join links:** the tournament's default roles (today `default_roles_excluded`
and `grant_default_roles`) become a list of Role ids, given to a person added without an explicit
pick. A join link's preset roles become Role ids too. The same assignment gate applies to both.
*(Call.)*

**RoleAssignment** (replaces `VolunteerAssignment` and `StaffGrant`): person, role, granted_by,
`from_sync` (true when the slot manager sync created it). `core/scopes.py` computes capabilities
from the assignments of people with `status=approved`. The sync only adds and removes
assignments with `from_sync`; local ones are never touched. A `removed` person keeps all
assignments on record, they just stop applying; if the person returns to the feed, they apply
again. *(Call.)*

**Referee** stays the soccer add-on, now one-to-one with Person. It keeps experience,
past tournaments, organizations and regions, availability, league eligibility, team conflicts and
`MatchReferee`. Its name, `login_email`, `user` and `notes` move to Person; `login_roles` is
dropped, because role assignments hang on the Person and need no parking field before sign-in.
Match assignment, "My matches" and the referee app keep working as they do; they reach the user
through the person. Assigning a role marked "referee" creates the add-on (eligible leagues from
the role's league, or all soccer leagues); the referee pages and CatiGoal can still create a
referee directly, which creates the Person (without e-mail for CatiGoal names) and assigns the
tournament's referee role. Removing the last referee role keeps the add-on but sets it inactive,
because `MatchReferee` protects it; but the role cannot be taken (Everyone grid, person form,
referee form, referee import) while the referee still has matches to play: the error names
how many and asks to reassign them first. *(Call.)*

**Unchanged:** site admin (`is_superuser`), region admins, hosts (`TournamentMembership`), team
contacts (`TeamContact`) and the team portal. Teams from the slot manager write their people as
team contacts (mentor, member); `TeamContact` gets `slot_manager_person_id` so the sync can
match them and the conflict-of-interest rule can see a mentor who also referees. *(Call.)*

`Volunteer`, `VolunteerAssignment`, `VolunteerRequest`, `VolunteerRole` and `StaffGrant` are
removed without copying their rows (clean cutover, no compatibility layer; see "Left to the
builder").

### Tournament setting

`Tournament.people_source`: "Entered here" or "Slot manager", with the slot manager season year.
Chosen in the create form and in tournament settings. *(Calls:)* On the first sync after
switching to the slot manager, existing local people are matched by e-mail and become
`slot_manager`; unmatched ones stay `local`. Switching back is allowed; everyone stays, as
`local`, and the slot manager fields become editable. The sync matches by `person_id` first,
then e-mail, so an e-mail change in the slot manager updates the person instead of creating a
second one.

### Standalone

- Organizers (and the site admin) add a person by e-mail with roles. Making someone committee
  needs organizer rights, as today.
- Volunteers apply at the tournament's volunteer page. **They sign in first**: they enter their
  e-mail, get the sign-in link, the account is created on first use (open sign-up as today), and
  they land back on the form. The account has no permissions until approved.
- Form: first and last name, up to three ranked role wishes (from the tournament's roles), days
  available, T-shirt size, languages, note.
- The Person is created when the form is sent, not at sign-in. A signed-in user with no Person
  sees only the form. Someone an organizer already added gets their record updated with the
  application fields; their status and roles stay as they are (an approved person never drops
  back to `applied`). *(Call.)*
- Organizers decide every application; a sport's committee decides applications that wish for a
  role of that sport (the rule the current waiting-for-approval queue uses).
- Approving opens a role picker pre-filled with the first wish: approve and assign is one step.

### With the slot manager

- Everyone the slot manager sends becomes a Person (staff side) or a team contact (team side)
  and can sign in with the e-mail link.
- Volunteers arrive approved with their ranked wishes; the committee assigns roles here on the
  Everyone page.
- Committee members arrive with the tournament's committee role of their league family's sport
  (assigned with `from_sync`). Chair and member get the same permissions. *(Call.)* The league
  family's sport comes from the `event/` endpoint.
- Fields that come from the slot manager are read-only here, marked as such; roles, notes and
  referee data are local.
- No "Volunteer applications" page and no volunteer form.

### Navigation

"Volunteers" and "Volunteer Accounts" become one sidebar group:

```
People
    Everyone
    Volunteer applications      (standalone only, badge = waiting)
    Join links                  (standalone only)
```

- **Everyone:** every person with their roles; role assignment; in slot manager mode, the source,
  last update time and an "Update now" button.
- **Volunteer applications:** three tabs, each its own URL (navigation, not a saved filter, so a
  saved "Declined" view never hides new applications): Waiting for approval, Approved, Declined.
  Columns: name, ranked wishes, days, action (Approve with role picker, Decline). Search and
  filters inside a tab follow `docs/DESIGN.md` § Filters and tables.
- The sport-scoped volunteer lists stay, as views of the same people.
- Wording: "People" and "Volunteer applications" go into `docs/GLOSSARY.md`, replacing the
  "Volunteer Accounts" entry and closing the "volunteer application / volunteer form" conflict.

### Slot manager API contract (proposed to the slot manager)

Read-only, `Authorization: Bearer <SCOREBOARD_API_TOKEN>` (already exists in the slot manager,
`volunteers/api.py`). The scoreboard fetches each list in full and compares by id. An id that
disappears sets the person to `removed`.

| Endpoint | Contents |
|---|---|
| `GET /api/v1/<year>/event/` | name, start and end date, leagues `[{id, name, family, sport: soccer\|rescue\|onstage}]` |
| `GET /api/v1/<year>/teams/` | `[{id, name, institution, league_id, country, people: [{person_id, first_name, last_name, email, role: mentor\|student\|chaperone}]}]`; active participations only |
| `GET /api/v1/<year>/volunteers/` | exists; add `person_id` to each volunteer |
| `GET /api/v1/<year>/committee/` | `[{person_id, first_name, last_name, email, league_family, position: chair\|member}]` |
| `GET /api/v1/<year>/roles/` | exists |

`person_id` is the slot manager account id, the same across all lists, so a mentor who also
volunteers is recognised as one human (and the conflict-of-interest rule can use it). Never sent:
passport data, birth date, gender, accommodation, dietary needs, internal notes.

### Data protection

Team members are often minors. Importing their e-mail addresses so they can sign in stores more
personal data about minors than today's team contacts. `docs/data-protection.md` gets the new
fields, and Person data is deleted with the tournament's other personal data.

## Left to the builder

- Model and field names beyond the ones above; whether `soccer.Referee` keeps its name.
- The data migration: decided at build time (Ruling AS), the people tables start fresh instead
  of merging `Volunteer`, `Referee` and `VolunteerRequest` into Person. Core 0083 deletes the
  old rows and core 0084 gives every tournament the built-in roles, keeping its default-role
  exclusions and join-link roles; `docs/deploy.md` lists what organizers set up again.
- How "Update now" runs (in the request with a timeout, like the CatiGoal refresh, plus a
  management command for cron).
- Splitting the work into PRs and the order of the cutover.
- Test updates (`test_glossary_words`, `test_role_link_crawl`, `test_access_matrix`, the join and
  referee tests).
