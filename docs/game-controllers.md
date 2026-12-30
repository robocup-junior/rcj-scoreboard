# Game controllers: load a match and send its live score

A game controller (or any program that runs a match) loads its match from the scoreboard and sends its state while the match runs. Public pages, venue screens and stream overlays show it live. The final result waits on the tournament's Live feed page until an organizer confirms it.

The referee app has its own way in (`/api/v1/soccer/match/`), with a link for one match. Both fill the same live score and the same event log. If a referee phone reports a match, the phone's score counts and the controller's is not shown.

## Access

An organizer creates a token on the Live feed page (sidebar of the tournament). It is valid for a limited time and can be limited to one league and one field. Send it with every request:

```
Authorization: Bearer <token>
```

Browser tools can call the API from any origin.

## 1. Load a match

`GET /api/v1/live/matches/` lists the matches that can be loaded, the next one first. These are the published matches that the token may report, with both teams known and no result yet.

```json
{
  "ok": true,
  "tournament": "RoboCup 2027",
  "matches": [
    {
      "id": 4711, "code": "SSL#1:07", "league": "SSL", "stage": "Group A",
      "field": "Field 2", "start": "2027-07-02T10:15:00+02:00",
      "home": {"id": 31, "name": "ER-Force", "number": 5, "controller_name": null},
      "away": {"id": 44, "name": "TIGERs Mannheim", "number": null, "controller_name": "TIGERs"}
    }
  ]
}
```

`number` and `controller_name` are the team's number and name in the controller, if an organizer entered them on the Live feed page. Keep the match `id` and take over the team names. The code can change when a league is renamed; the id does not.

## 2. Send the state

`POST /api/v1/live/events/` with the whole state of the match, whenever something changes. If nothing changes, send the state again every 10 seconds, with the next `seq`. An update with the `seq` of the one before counts as a duplicate.

```json
{
  "v": 1,
  "source": "ssl-game-controller",
  "event_id": "ssl-game-controller-7f3a-42",
  "seq": 42,
  "sent_at": "2027-07-02T08:21:03.120Z",
  "subject": {
    "kind": "match",
    "match_id": 4711,
    "teams": [{"side": "home", "name": "ER-Force"}, {"side": "away", "name": "TIGERs Mannheim"}]
  },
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
| `event_id` | `<session>-<seq>`. The session is any text that is new each time the controller starts, for example its name and a random part. |
| `seq` | goes up with every update of the session |
| `sent_at` | the controller's time at the moment it read the match clock, ISO 8601 with milliseconds, not before the year 2000. Set the computer's clock before the match: when a controller restarts or a second one goes on with a match, the scoreboard keeps the update with the later time. |
| `subject.match_id` | the `id` of the loaded match |
| `subject.teams` | who plays on the controller's home and away side. The scoreboard turns the score round if the sides are swapped. If the match got other teams meanwhile, the update waits on the Live feed page until an organizer assigns it. |
| `state` | `pre`, `running`, `paused`, `half_time` or `finished` |
| `period` | free text. Words such as `second`, `extra`, `overtime`, `shootout` and `penalty` decide which period the pages show. |
| `clock` | seconds, with fractions if the controller has them; either value may be missing. Round a whole `elapsed_s` down and a whole `remaining_s` up. With whole seconds, send an update when the clock starts: the scoreboard then counts from that moment and stays within 100 ms. |
| `score` | the goals without a penalty shoot-out |
| `final` | `true` when the match is decided. Organizers see it once, also if the controller goes on sending the same final state. |
| `detail` | anything else, stored as sent. Shoot-out goals go into `detail.shootout`: `{"home": 3, "away": 2}`. |

No separate events are needed for goals or the clock. The scoreboard compares each state with the one before and logs what changed: goals, removed goals, clock starts and stops, changes of period and the end of the match. If an update is lost, the next one makes up for it. So a controller only has to send its newest state again after a failure, not the ones it missed. After a restart in a match, it sends nothing until it has the score back, because a score of 0:0 counts as goals removed. The exception is the `final` update: send it again until it is answered.

For the next match, load it and send its `match_id`. After a match has a result, updates no longer change its live score.

A controller that cannot load a match may leave out `match_id` and send `match_code`, or `field` and `teams`. The scoreboard then looks for the next open match of the two teams and stays with it for the rest of the session. If the same teams play again, start a new session or send the `match_id`. If it finds no match, the update waits on the Live feed page until an organizer assigns it. That also happens with a `match_code` that does not exist, and with a `field` that the scoreboard does not know when the two teams have more than one open match.

## Answers

| HTTP | Body | What to do |
|---|---|---|
| 202 | `{"ok": true, "subject": "<match code or null>", "status": "applied"}`; a final also has `"final": "staged"` | nothing. Other values of `status`: `duplicate`, `stale` (older than the last one) and `stored_unmatched` (no match found). |
| 400 | `{"ok": false, "errors": {"<field>": ["..."]}}` | correct the update; do not repeat it |
| 401 | `{"ok": false, "reason": "unauthorized"}` | the token is wrong, expired or revoked |
| 403 | `{"ok": false, "errors": {"subject": ["..."]}}` | the match is outside the token's league or field. With `__all__` instead of `subject`, the token has stored its last update (3,000 sessions and final results), and an organizer has to create a new one. |
| 423 | `{"ok": false, "reason": "archived"}` | the tournament is archived |
| 429 | `{"ok": false, "reason": "rate_limited"}` with `Retry-After` | wait that many seconds |

The limit is 120 requests a minute for each session, and 1,200 for all sessions of a token together. A body may have up to 64 KiB.
