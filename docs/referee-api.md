# The referee app API

The contract between the scoreboard and the referee app (`soccer-referee-app`). The app is
released separately, so a change here must keep old versions of the app working: add keys,
never rename or remove one. The code is in `soccer/api/`; its docstrings say how retries,
locks and crashes are handled.

## The token

A referee presses "Open in referee app" on a match page. That creates a token for this one
match and opens the app through `rcjrefmate://r/<token>` (`REFEREE_APP_DEEPLINK_SCHEME`),
because iOS does not open a Universal Link tapped on a page of the same domain. The page also
shows the https link. The app sends `Authorization: Bearer <token>` with every call.

- A token is valid for `REFEREE_TOKEN_TTL` (3 hours), takes one result and can be revoked on
  the match page. Its creator's right to edit the match is checked on every call.
- Whoever holds the link can submit the result until the token is used, expires or is revoked.
  That is accepted: the time is short, and a result entered by hand is never overwritten.
- The link is a secret. Its pages are sent with `no-store` and `no-referrer`, and the logs
  redact it.

## Calls

All under `/api/v1/soccer/`, JSON, with the trailing slash.

| Call | What it does |
|---|---|
| `GET match/` | The match of the token, with all the app needs to set itself up |
| `POST match/conditions/` | Marks inspection conditions as met before kick-off; repeatable, does not use up the token |
| `POST match/result/` | The final result; uses up the token |

A refusal is `{"ok": false, "reason": …}`:

| Status | `reason` | When |
|---|---|---|
| 401 | `unauthorized` | The token is unknown, expired or revoked, or its creator may no longer edit the match |
| 409 | `conflict` | The match changed since `version`; `current` holds its state |
| 409 | `terminal` | The match is no longer scheduled, for example because a result was entered by hand. The app must not send its result again. From `match/result/`, `current` holds the state |
| 409 | `consumed` | The token already took another result |
| 409 | `idempotency_key_reused` | The same key came with different content |
| 422 | `invalid` | `errors` names the fields |
| 423 | `archived` | The tournament is archived |
| 429 | `rate_limited` | Too many calls |

## `GET match/`

Every key is always present. A side whose team is not known yet has `null`, empty lists and the
inspection status `missing`. `{side}` is `home` or `away`.

| Key | Meaning |
|---|---|
| `match_code`, `match_number`, `status`, `version` | The match; send `version` back with the result |
| `{side}_team`, `{side}_team_id` | Name and id |
| `field` | The field's short name. `venue` is the same value for older apps |
| `scheduled_start`, `timezone` | ISO time or `null`; the tournament's time zone |
| `slot_duration_seconds`, `period_duration_seconds`, `half_time_duration_seconds`, `play_duration_seconds` | The times for the clock. `duration_seconds` is the slot, for older apps |
| `{side}_team_notes` | Notes for referees that the Soccer committee confirmed |
| `{side}_module_macs` | The MAC of each fielded robot's module in robot order, `""` for none |
| `inspection_mode` | `once`, `daily`, `every_game`, or `null` when the league has no inspection |
| `inspection_notices` | Texts for the referee to read out |
| `{side}_inspection_status` | The worst status of the side's robots: `missing`, `failed`, `conditional`, `pregame`, `ok` |
| `{side}_inspection_robots` | Per fielded robot: `robot`, `status` (as above, or `cleared` for a conditional pass whose conditions are settled), `note`, `can_play`, `needs`, `pregame_inspected`, `checklist` |
| `{side}_inspection_notes` | `robot` and `note` of the robots that have a note |
| `{side}_inspection_conditions` | Conditions of the robots that may not play: `id`, `robot`, `text`, `met` |
| `{side}_can_play`, `blocked`, `block_message` | The check before kick-off. `blocked` is true when no robot of a team may play and the league blocks |

`needs` holds `inspection`, `inspection_today`, `failed`, `conditions` or `pregame_inspection`.
Only conditions can be settled from the app. The rest is settled at the inspection desk.
Inspection is a check before kick-off: a score is never refused because of it.

## `POST match/conditions/`

Body: `{"conditions": [id, …]}` with ids from `{side}_inspection_conditions`. Other ids are
ignored. The answer has `confirmed` and the condition and block keys of `GET match/`.

## `POST match/result/`

| Field | Rule |
|---|---|
| `home_goals`, `away_goals`, `version` | Required, whole numbers from 0. Send the actual goals, not cut to the goal cap |
| `idempotency_key` | Required. One key per result, kept for all retries: a retry gets the first answer again |
| `comment` | Optional text, cut after 2,000 characters |
| `comment_teams` | Optional ids of the teams the comment is about |
| `home_confirmed`, `away_confirmed` | Optional booleans: the team agreed with the result |
| `device_submitted_at` | Optional ISO time with an offset. A value that cannot be read is ignored |
| `actual_modules` | Optional `{"home": [{"robot", "mac", "connected"}], "away": […]}`: the modules that played |

A changed `actual_modules` MAC is saved on the robot's module when the robot has exactly one,
no other module of the tournament has that MAC, and no result for a later match of the team
arrived before. Everything else in the report is skipped and logged. A bad report never refuses
the result.

The answer has the saved goals, points and `version`, `home_confirmed`, `away_confirmed`,
`warnings` (texts to show, the result is saved), `inspection_warning` when a robot was not
cleared, and `propagation_failed`. The result is saved also when `propagation_failed` is true.
