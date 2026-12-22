# Visibility matrix

Who sees what, by kind of thing and by output. Decided 2026-11-03 (decision #24, V1-V6).
`core/tests/test_visibility_matrix.py` runs every cell against the real readers. Keep this
table in step with that test's expectations by hand when either changes.

## The model

- **Two levels:** *internal* (staff only) and *published*. There is no "teams only" level.
- **Published** is what teams see (team portal, Home team cards), what notifications and calendar
  feeds carry, and what the public schedule and public pages list. Whether *anonymous* visitors
  reach any of it is the tournament's own **"public" switch** (`Tournament.is_public`).
- **The public** (visitors, and accounts with no role or link in the tournament) opens only the
  public pages of a public tournament: dashboard, sport overviews, league page, standings (a
  rescue league's standings show only the rounds and the Overall ranking its committee
  published, never a stage ranking), the full schedule, a team's schedule, the display, the volunteer
  request and join pages (`core.mixins.PUBLIC_PAGES`). Every other page (stage pages, All
  matches, team, field and referee pages, ...) answers them 404; people with a role or link
  keep the pages their role needs (decided 2026-11-19). A signed-out visitor gets the sign-in
  page instead of that 404, and of the 404 of a private or unknown tournament, so a session that
  ended leads back to the page (#570); a fetch call gets a JSON 401 (`core.sign_in`).
- **Per match.** `Match.visibility` and `Match.hide_placeholders`. Publishing or unpublishing a
  round or a stage is a bulk action over its matches (`soccer.publish.matches`); nothing is stored
  per round or stage. `Match.published_at` is the change marker (set on publish and republish,
  cleared on unpublish).
- **Publishing with unpublished changes (2026-11-04).** Publishing stores a *snapshot* of what
  teams and the public see: start time, duration, table, the two teams or placeholders,
  `hide_placeholders`, whether the match is cancelled and the referee assignments
  (`Match.published_snapshot`, `soccer.publish.snapshot`). Results and comments are not in it. The
  referees' own notices, their My matches list, their calendar feed and the full schedule (for
  people who cannot edit it) read the assigned referees from it: assigning or removing a referee
  on a published match is an unpublished change, and the referee sees it and is told when it is
  published. Someone who can edit the schedule sees the live assignments on the scheduling pages
  and on a referee's page. A match is in one of three states: *internal* (never published, or
  unpublished: the snapshot is removed),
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
  One exception: a soccer knockout stage's ranking (its places) stays internal until the
  league's final ranking is published; until then the public pages say it shows once published,
  and only the people who may publish it see it (decided 2026-12-11, S08b).
- **Stage completion is derived** from the matches (`core.stage_summary`, the award ranking).
  `Stage.status` is no longer read for Soccer. Rescue still reads it (V6), so the column stays.
- **Staff** (organizers and committees) see everything on their pages.
  **Referees** see their own assignments on their pages whatever the visibility (an internal
  match as it is, a published one as published); their calendar *feed* is a shareable link, so
  like the notifications it carries published items only.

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

- **Public schedule:** `core.teams.schedule.team_schedule(public=True)`, the public team page.
- **Team portal:** `team_schedule(public=False)`, the portal's "Coming up" and the Home team
  cards; the portal's calendar card reads `core.calendar.public.team_data` (published only,
  cancelled items shown as cancelled).
- **Staff pages:** the schedule and publish pages and the league page's "Up next" for an organizer, the team-event list, the event-block
  list, the stage standings.
- **Notifications:** the planner's providers (`core.notifications.items`,
  `core.team_events.notify`). Notifications only ever concern published items.
- **Team iCal:** the team's calendar feed (`core.ical.team`, `core.ical.team_events`,
  `core.ical.blocks`).
- **Referee iCal:** a referee's own feed (`soccer.calendar.ical`, `core.ical.team_events`). It follows
  the published version, `hide_placeholders` included (V8-9); the referee notices do the same.
- **Public pages:** what an anonymous visitor sees of a public tournament: the league page's
  "Up next", the big-screen display, standings, and the read-only calendar of the dashboard and
  the league page (`core.calendar.public.public_data`: published matches, runs of stages that are
  not drafts, published public calendar items that are not cancelled; no people).

Rescue runs are not in the table: Rescue keeps reading `Stage.status` for now (V6). Teams and
the public never see the runs of a draft stage (`core.calendar.public.published_runs`). Hosts
and the Rescue committee set a stage's status (Draft, Open, Complete) on its Rescue stage page.
Teams get no reminders for the runs of a draft stage, but the staff Reminders panels count them,
marked as draft: "every Match of Rescue Line (12, 8 in draft stages)"
(`core.notifications.reminders_describe`).
