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
- **Publishing with unpublished changes (2026-11-04).** Publishing stores a *snapshot* of what
  teams and the public see: start time, duration, table, the two teams or placeholders,
  `hide_placeholders`, whether the match is cancelled and the referee assignments
  (`Match.published_snapshot`, `soccer.published`). Results and comments are not in it. Only
  the referees' own notices read the assigned referees from it: assigning or removing a referee
  on a published match is an unpublished change, and the referee is told when it is published.
  The referees' pages and feed show their live assignments of published matches. A match is in
  one of three states: *internal* (never published, or unpublished: the snapshot is removed),
  *published* (the snapshot equals the working values) and *published, with unpublished changes*
  (they differ). Staff pages show the working values and mark the difference; every reader in
  the table below, notifications included, reads the snapshot. Saving a published match changes
  only the working values and sends nothing. "Publish changes (N)" (per stage, round or
  tournament, in the publish table) copies them into the snapshot, and that is the moment
  followers are told: the planner compares each person's last known state with the snapshot.
- **Team events** use the same two values (`TeamEvent.visibility`). Their old "teams" level
  became *published*.
- **Event blocks** keep their yes/no `public` flag: *public* means published here. Only
  information blocks depend on it; lunch and Avoid events always show on team calendars.
- **Standings and results are public** and never hidden by visibility (live updates come later).
- **Stage completion is derived** from the matches (`core.stage_summary`, the award ranking).
  `Stage.status` is no longer read for Soccer. Rescue still reads it (V6), so the column stays.
- **Staff** (organizers, committee, scorekeepers with schedule rights) see everything on their pages.
  **Referees** see their own assignments on their pages whatever the visibility; their calendar
  *feed* is a shareable link, so like the notifications it carries published items only.

## The table

`yes`: shown. `no`: not shown. `n/a`: the output has no such thing. `named`: a slot with no team
shows its placeholder ("Winner SF1"). `generic`: it shows "Opponent to be decided".
`published`: the match as it was published (the snapshot). `working`: the match as staff are
editing it now.

| Kind of thing | Public schedule | Team portal | Staff pages | Notifications | Team iCal | Referee iCal | Public pages |
|---|---|---|---|---|---|---|---|
| Match, published | yes | yes | yes | yes | yes | yes | yes |
| Match, internal | no | no | yes | no | no | no | no |
| Match, published, with changes not published | published | published | working | published | published | published | published |
| Placeholder slot, shown (published match) | named | named | named | named | named | named | named |
| Placeholder slot, hidden (published match) | generic | generic | named | generic | generic | generic | generic |
| Team event, published | yes | yes | yes | yes | yes | yes | yes |
| Team event, internal | no | no | yes | no | no | no | no |
| Event block, information, public | n/a | n/a | yes | n/a | yes | no | n/a |
| Event block, information, staff only | n/a | n/a | yes | n/a | no | no | n/a |
| Standings and results (of an internal match) | n/a | n/a | yes | n/a | n/a | n/a | yes |

Columns, and the reader each one runs:

- **Public schedule:** `core.team_schedule.team_schedule(public=True)`, the public team page.
- **Team portal:** `team_schedule(public=False)`, My teams and the team portal.
- **Staff pages:** the schedule and publish pages and the league page's "Up next" for an organizer, the team-event list, the event-block
  list, the stage standings.
- **Notifications:** the planner's providers (`core.notifications.items`,
  `core.team_events_notify`). Notifications only ever concern published items.
- **Team iCal:** the team's calendar feed (`core.ical.team`, `core.ical.team_events`,
  `core.ical.blocks`).
- **Referee iCal:** a referee's own feed (`soccer.ical`, `core.ical.team_events`). It follows
  the published version, `hide_placeholders` included (V8-9); the referee notices do the same.
- **Public pages:** what an anonymous visitor sees of a public tournament: the league page's
  "Up next", the big-screen display, the public events list, standings.

Rescue runs are not in the table: Rescue keeps reading `Stage.status` for now (V6) and its
behaviour is unchanged.

## Documents, Cabinet, portal and Surveys

Not part of the published/internal table: access follows the capability per league
(`documents.scope.leagues_for`, `documents.portal.can_view_as_team`). `DOCS_CONFIGURE` sets up
documents; `TEAM_RESOURCES` runs the Cabinet and surveys; `DOCS_REVIEW` reviews. Every team has a
portal (a private link, made with the team). `yes`: the leagues where the person holds the
capability (a host or superuser: every league). `no`: 404/403 or no sidebar entry.

| Who | Documents hub, hand-ins, mail texts | My reviews | Cabinet | Surveys | View as team | Own team portal |
|---|---|---|---|---|---|---|
| Host, superuser | yes, every league | yes | yes, every league | yes | yes, every team | n/a |
| Sport committee (Rescue or Soccer) | yes, its sport's leagues | yes | yes, its sport's leagues | yes | yes, its sport's teams | n/a |
| Reviewer (`DOCS_REVIEW` only) | no | yes, assigned documents | no | no | no | n/a |
| Team contact (signed in) | no | no | no | no | no | its teams' portals |
| Private link holder | no | no | no | no | no | that team's portal |
| Public | no | no | no | no | no | no |

- The sidebar shows Documents and Cabinet to hosts and, per sport, to holders of the capability
  (`core.sports` tools, `_sidebar.html`); Document types (the library) is for superusers.
- View as team opens the portal with the team's view; writes are saved for the team and
  audited with the staff user as actor. A banner says so, and says when a gate is closed for teams.
- Closed gates (deadline, disabled document, closed survey) still let staff through.
