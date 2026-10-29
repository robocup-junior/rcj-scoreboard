# Volunteer manager: roles only

Volunteers stop picking leagues and sub-leagues. A volunteer states what they would like to
do in free text, and a host assigns roles. The host-pickable league family (Soccer / Rescue /
OnStage) is a plain field on the volunteer.

Host-only throughout (`HostRequiredMixin`): the pages hold personal data and add no
permission of their own.

## Data (migration `core.0027`)

- `Volunteer`: profile, `preferences` (free text, up to 1000 characters), `league_type`
  (blank = not set, else one of `League.Type`), an optional login `user`, ticked
  `VolunteerEvent` experience.
- `VolunteerRole`: a **custom** role, a label only. Bound to a league or general (no league);
  displays as `<league abbrev> <name>` (`RMZ Judge`), general roles as the bare name.
  `VolunteerAssignment` links a volunteer to a custom role.
- No ranked preferences: a volunteer's wishes live in `preferences`.

## Built-in roles are the staff roles

The roles a volunteer can be given besides custom ones are exactly `core.roles.ROLES`. Giving
one is a `StaffGrant` on the volunteer's linked login account (linked or created from their
email when first needed): the same rows Users & roles edits, so nothing is synced. There is no
separate Referee role; the referee is the Scorekeeper role. Custom roles never appear on
Users & roles. `core/builtin_roles.py` holds the logic (assigning, holding, merging).

A custom role that means a staff role can be merged into it: its holders get the staff role
and the custom role is deleted.

## Volunteer form and list

- Role checkboxes are grouped: built-in roles, general roles, then each league's.
- Every list row has a league-type select and a role picker that autosave. The grid shows every
  role as a column, always clickable.
- Filters: search (incl. preferences), league type (incl. "none"), role, "no role assigned".
- Statistics (whole tournament): totals, assignments per role.

## Role setup

- Create: name + position + any number of leagues ticked → one role per league (none ticked =
  general role). A clash with an existing role in any ticked league rejects the whole form.
- Edit stays one role with one league select; a custom name may not equal a built-in label.

## CSV import

- Columns include `preferences` (free text) and `assigned_roles`.
- Roles resolve by built-in label, then `League · Role` (also `League - Role`, `League/Role`),
  then display label (`RMZ Judge`); an exact general-role name wins. Names the file invents
  become custom roles on confirm. An unknown name such as `Referee` is such a custom role.
