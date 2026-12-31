# Game controllers: load a match and send its live score

A game controller (or any program that runs a match) loads its match from the scoreboard and sends its state while the match runs. Public pages, venue screens and stream overlays show it live. The final result waits on the tournament's Live feed page until an organizer confirms it.

The scoreboard has the only list of teams and matches. A controller always loads its match before it reports it, and names teams by the scoreboard's ids. What a controller program calls a team is stored on the scoreboard too, so every machine gets it from there.

The referee app has its own way in (`/api/v1/soccer/match/`), with a link for one match. Both fill the same live score and the same event log. If a referee phone reports a match, the phone's score counts and the controller's is not shown.

## Access

An organizer creates a token on the Controllers tab of the Live section (in the sidebar, under Soccer). It is valid for a limited time and can be limited to one league and one field. Send it with every request:

```
Authorization: Bearer <token>
```

Browser tools can call the API from any origin.

## 1. Load the matches and teams

`GET /api/v1/live/matches/?controller=ssl-game-controller`

`controller` is the name of the program, the same on every machine and in every version. It is also the `source` of the updates.

```json
{
  "ok": true,
  "tournament": "RoboCup 2027",
  "teams": [
    {"id": 31, "league": "SSL", "name": "ER-Force", "controller_team": null},
    {"id": 44, "league": "SSL", "name": "TIGERs Mannheim",
     "controller_team": {"name": "TIGERs", "number": 8, "extra": {}}}
  ],
  "matches": [
    {
      "id": 4711, "code": "SSL#1:07", "league": "SSL", "stage": "Group A",
      "field": "Field 2", "start": "2027-07-02T10:15:00+02:00",
      "home": {"id": 31, "name": "ER-Force"},
      "away": {"id": 44, "name": "TIGERs Mannheim"}
    }
  ]
}
```

- `teams` has every team of the leagues that the token may report, also teams without a match. `controller_team` is what this program calls the team, or `null` if no machine has said so yet.
- `matches` has the matches that can be loaded, the next one first. These are the published matches that the token may report, with both teams known and no result yet.
- Keep the ids. A team can be renamed and a match can get another code, but its id stays.

The list changes during a tournament: matches are added, moved or cancelled, and knockout matches get their teams. Ask again every 30 seconds while the program runs, and send the `ETag` of the last answer as `If-None-Match`. If nothing changed, the answer is `304` without a body. Without a connection, go on with the last list. Keep it in a file, so that a restart without a connection works too.

If the loaded match changes or leaves the list, show that to the operator, except after the controller has sent its final state: a match with a confirmed result always leaves the list. Before the start of the match, the operator can load it again. After the start, a controller never changes the match or its teams by itself.

An organizer can change the teams of a match while it runs. The controller then shows the operator the old and the new team, with one button "Show <new team>". Until he presses it, the controller goes on with the old ids. Afterwards it sends the new ids. Nothing else in the controller changes: score, clock, period and cards stay, and so do a team number and the robots that depend on it.

## 2. Say what the program calls a team

`PUT /api/v1/live/teams/44/`

```json
{"controller": "ssl-game-controller", "name": "TIGERs", "number": 8, "extra": {}, "replace": false}
```

| Field | Meaning |
|---|---|
| `controller` | as above |
| `name`, `number` | what this program calls the team: a name of up to 120 characters, a whole number from 0, or both |
| `extra` | optional: what else the program needs for the team on another machine, such as a short name, a network address or jersey colours. An object of up to 20 keys and 2 KiB. A key has 1 to 40 of the characters `a-z`, `0-9` and `_`. A value is a text, a number, `true`, `false`, `null`, or a list of these. Organizers see it as plain text; do not send secrets. |
| `replace` | `true` only if the operator said that the new value is right for every machine |

The scoreboard compares only the fields that are sent, and adds those that it does not have yet. If one of them differs from the stored value, or another team of the league already has that name or number, it answers `409` and changes nothing. With `replace`, it takes the new values and removes them from the other team. So two machines cannot overwrite each other in turns.

A controller finds its own team for a scoreboard team in this order:

1. The operator's answer on this machine, if the scoreboard's `controller_team` has not changed since.
2. The scoreboard's `controller_team`, if this machine has a team with that name or number, or if it holds everything that the program needs for the team (for example the number, and the colours in `extra`). A team that is missing from the files of this machine is then playable without a question.
3. A team with the same name on this machine. Upper and lower case do not matter.
4. Ask the operator, once.

If the scoreboard has no `controller_team` for the team yet, the controller sends it at two moments only: right after the operator's answer, and when a match is loaded whose team it found by the same name. It repeats a request that got no answer. If the scoreboard has one that does not exist on this machine, the operator's answer stays on this machine, unless the operator chooses to change it for all.

An organizer can remove a wrong `controller_team` on the Controllers tab of the Live section. It is `null` in the next list then. The controller forgets its own answer for the team too, does not send the old value again, and asks the operator when it needs the team.

## 3. Send the state

`POST /api/v1/live/events/` with the whole state of the match, whenever something changes. If nothing changes, send the state again every 10 seconds, with the next `seq`. An update with the `seq` of the one before counts as a duplicate.

```json
{
  "v": 1,
  "source": "ssl-game-controller",
  "event_id": "ssl-game-controller-7f3a-42",
  "seq": 42,
  "sent_at": "2027-07-02T08:21:03.120Z",
  "subject": {"match_id": 4711, "home": 31, "away": 44},
  "state": "running",
  "period": "first_half",
  "clock": {"elapsed_s": 312, "remaining_s": 288},
  "score": {"home": 2, "away": 1},
  "final": false,
  "detail": {}
}
```

| Field | Meaning |
|---|---|
| `source` | the name of the program, as `controller` above |
| `event_id` | `<session>-<seq>`. The session is any text that is new each time the controller starts, for example its name and a random part. |
| `seq` | goes up with every update of the session |
| `sent_at` | the controller's time at the moment it read the match clock, ISO 8601 with milliseconds, not before the year 2000. Set the computer's clock before the match: when a controller restarts or a second one goes on with a match, the scoreboard keeps the update with the later time. |
| `subject.match_id` | the `id` of the loaded match |
| `subject.home`, `subject.away` | the ids of the teams that play on the controller's home and away side, usually those of the loaded match. If they are the other way round than on the scoreboard, also because an organizer has swapped them since, the scoreboard turns the score round. |
| `state` | `pre`, `running`, `paused`, `half_time` or `finished`. `paused` means that the match clock stands. If the referee stops the play and the clock runs on, send `running`: the pages count while it is `running` and stop on everything else. |
| `period` | free text. Words such as `second`, `extra`, `overtime`, `shootout` and `penalty` decide which period the pages show. |
| `clock` | seconds, with fractions if the controller has them; either value may be missing. Round a whole `elapsed_s` down and a whole `remaining_s` up. With whole seconds, send an update when the clock starts: the scoreboard then counts from that moment and stays within 100 ms. |
| `score` | the goals without a penalty shoot-out, on the controller's sides |
| `final` | `true` when the match is decided. Organizers see it once, also if the controller goes on sending the same final state. |
| `detail` | anything else, stored as sent. Shoot-out goals go into `detail.shootout`: `{"home": 3, "away": 2}`. |

No separate events are needed for goals or the clock. The scoreboard compares each state with the one before and logs what changed: goals, removed goals, clock starts and stops, changes of period and the end of the match. If an update is lost, the next one makes up for it. So a controller only has to send its newest state again after a failure, not the ones it missed. After a restart in a match, it sends nothing until it has the score back, because a score of 0:0 counts as goals removed. The exception is the `final` update: send it again until it is answered.

For the next match, load it and send its `match_id`.

The two ids say who plays. They may be any two teams of the match's league. The live score has the names of these teams on every page. The planned match, the schedule and the standings stay as they are.

- If the operator changes a team in the controller, it asks "Show <team> for this match on the scoreboard?" With yes, it sends the new id; with no, it goes on with the old one. The match-up of section 2 does not change.
- `status` is `other_teams` while other teams play than planned. That is no error. Ask the operator again only when the planned teams change again.
- An organizer can also set the playing teams on the Controllers tab of the Live section. Then the answer has `"shown": {"home": 44, "away": 31}`, on the controller's sides. Show it to the operator. The next change of the ids that the controller sends counts again.
- A final result for other teams than planned waits for an organizer, who says which planned team gets which goals.

An organizer can enter or correct the result by hand at any time. From then on, updates no longer change what the scoreboard shows, and every answer has the result: `"result": {"home": 2, "away": 1}`, on the controller's sides; the goals are `null` for a forfeit without goals. Show it to the operator. If the organizer opens the match again, the next update counts again.

## Answers

| HTTP | Body | What to do |
|---|---|---|
| 200 | `{"ok": true, ...}` | the list, or the stored `controller_team` |
| 202 | `{"ok": true, "subject": "<match code>", "status": "applied"}`; a final also has `"final": "staged"`, a match with a result `"result": {...}`, and a match whose playing teams an organizer has set `"shown": {...}` | show the last two to the operator. Other values of `status`: `duplicate`, `stale` (older than the last one) and `other_teams`. |
| 304 | none | the list is unchanged |
| 400 | `{"ok": false, "errors": {"<field>": ["..."]}}` | correct the request; do not repeat it |
| 401 | `{"ok": false, "reason": "unauthorized"}` | the token is wrong, expired or revoked |
| 403 | `{"ok": false, "errors": {"subject": ["..."]}}` | the match or team is outside the token's league or field. With `__all__` instead of `subject`, the token has stored its last update (3,000 sessions and final results), and an organizer has to create a new one. |
| 404 | `{"ok": false, "errors": {"subject": ["..."]}}` | the match or team is missing from this tournament, or the match is unpublished |
| 409 | `{"ok": false, "reason": "differs", "controller_team": {...}}` or `{"ok": false, "reason": "taken", "team": {"id": 31, "name": "ER-Force"}}` | show it to the operator; send it again with `replace` only if the operator says so |
| 423 | `{"ok": false, "reason": "archived"}` | the tournament is archived |
| 429 | `{"ok": false, "reason": "rate_limited"}` with `Retry-After` | wait that many seconds |

The limit is 120 updates a minute for each session, and 1,200 for all sessions of a token together. Lists and team names have a limit of their own, 120 requests a minute for each token. A body may have up to 64 KiB.

## The option --scoreboard

A game controller that is also used without this scoreboard does all of this only when it is started with `--scoreboard https://<address of the scoreboard>`. Without the option, it makes no request, shows nothing new, writes no file and logs nothing about it.

The token comes from the environment variable `SCOREBOARD_FEED_TOKEN`, because other users of the computer can read a command line. `SCOREBOARD_MATCH_ID` can name the match to load for a start without an operator. Neither variable has an effect without the option. If the option is there and the token is missing, the program says so and does not start.
