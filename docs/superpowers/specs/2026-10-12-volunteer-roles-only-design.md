# Volunteer manager: roles only

Volunteers stop picking leagues and sub-leagues. They rank roles; the league family
(Soccer / Rescue / OnStage) follows from their first league-bound role unless a host
overrides it.

## Data (migration `core.0025`)

- `Volunteer.assigned_league` and `VolunteerLeaguePreference` are removed.
- `Volunteer.league_type`: blank = automatic, else one of `League.Type`. Seeded from the
  removed `assigned_league` so a host's earlier placement survives.
- `VolunteerRolePreference.rank` (1 = first choice, unique per volunteer). Existing rows are
  ranked in creation order.
- Effective type = `league_type` if set, else the `league_type` of the league of the
  best-ranked preferred role that has a league (general roles are skipped). Computed in SQL
  (`with_league_types()`), so filters and sorting always agree with the preferences.
- Roles store only their name; they display as `<league abbrev> <name>` (`RMZ Judge`), general
  roles as the bare name.

## Volunteer form

- No league selects. Preferred roles are checkboxes grouped by league; the click order is the
  ranking (badges 1, 2, 3; unticking closes the gap). A hidden `role_order` field carries the
  order; without JS the page order is used.
- `league_type` select: "Auto (from 1st preferred role)" + the three types.

## List

- Every row has a league-type select (Auto shows the derived type) that autosaves.
- Table role picker shows general roles, roles whose league matches the row's effective type,
  and anything already ticked. Grid shows every role column, always clickable; preferred cells
  show the volunteer's rank.
- Filters: search, effective league type (incl. "none"), role with a wished/assigned toggle,
  "no role assigned".
- Statistics (whole tournament): total, without a role, with 2+ roles; assignments per role,
  grouped by league plus general roles.

## Role setup

- Create: name + position + any number of leagues ticked → one role per league (none ticked =
  general role). A clash with an existing role in any ticked league rejects the whole form.
- Edit stays one role with one league select.

## CSV import

- `league_preferences` column removed; `role_preferences` is ranked by its order.
- Roles also resolve by their display label (`RMZ Judge`); an exact general-role name wins.
