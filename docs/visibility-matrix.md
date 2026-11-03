# Visibility matrix

Who sees what, by kind of thing and by output. Decided 2026-11-03 (decision #24, V1-V6).
`core/tests/test_visibility_matrix.py` runs every cell against the real readers, and fails if
this table and the code disagree.

## The model

- **Two levels:** *internal* (staff only) and *published*. There is no "teams only" level.
- **Published** is what teams see (team portal, My teams), what notifications and calendar
  feeds carry, and what the public schedule and public pages list. Whether *anonymous* visitors
  reach any of it is the tournament's own **"public" switch** (`Tournament.is_public`).
- **Per match.** `Match.visibility` and `Match.hide_placeholders`. Publishing or unpublishing a
  round or a stage is a bulk action over its matches (`soccer.publishing`); nothing is stored
  per round or stage. `Match.published_at` is the change marker (set on publish and republish,
  cleared on unpublish).
- **Team events** use the same two values (`TeamEvent.visibility`). Their old "teams" level
  became *published*.
- **Event blocks** keep their yes/no `public` flag: *public* means published here. Only
  information blocks depend on it; lunch and blocked periods always show on team calendars.
- **Standings and results are public** and never hidden by visibility (live updates come later).
- **Stage completion is derived** from the matches (`core.stage_summary`, the award ranking).
  `Stage.status` is no longer read for Soccer. Rescue still reads it (V6), so the column stays.
- **Staff** (hosts, committee, scorekeepers with schedule rights) see everything on their pages.
  **Referees** see their own assignments on their pages whatever the visibility; their calendar
  *feed* is a shareable link, so like the notifications it carries published items only.

## The table

`yes`: shown. `no`: not shown. `n/a`: the output has no such thing. `named`: a slot with no team
shows its placeholder ("Winner SF1"). `generic`: it shows "Opponent to be decided".

| Kind of thing | Public schedule | Team portal | Staff pages | Notifications | Team iCal | Referee iCal | Public pages |
|---|---|---|---|---|---|---|---|
| Match, published | yes | yes | yes | yes | yes | yes | yes |
| Match, internal | no | no | yes | no | no | no | no |
| Placeholder slot, shown (published match) | named | named | named | named | named | named | named |
| Placeholder slot, hidden (published match) | generic | generic | named | generic | generic | named | generic |
| Team event, published | yes | yes | yes | yes | yes | yes | yes |
| Team event, internal | no | no | yes | no | no | no | no |
| Event block, information, public | n/a | n/a | yes | n/a | yes | no | n/a |
| Event block, information, staff only | n/a | n/a | yes | n/a | no | no | n/a |
| Standings and results (of an internal match) | n/a | n/a | yes | n/a | n/a | n/a | yes |

Columns, and the reader each one runs:

- **Public schedule:** `core.team_schedule.team_schedule(public=True)`, the public team page.
- **Team portal:** `team_schedule(public=False)`, My teams and the team portal.
- **Staff pages:** the league page's "Up next" for a host, the team-event list, the event-block
  list, the stage standings.
- **Notifications:** the planner's providers (`core.notifications.items`,
  `core.team_events_notify`). Notifications only ever concern published items.
- **Team iCal:** the team's calendar feed (`core.ical.team`, `core.ical.team_events`,
  `core.ical.blocks`).
- **Referee iCal:** a referee's own feed (`soccer.ical`, `core.ical.team_events`).
- **Public pages:** what an anonymous visitor sees of a public tournament: the league page's
  "Up next", the big-screen display, the public events list, standings.

Rescue runs are not in the table: Rescue keeps reading `Stage.status` for now (V6) and its
behaviour is unchanged.
