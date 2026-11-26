# Where a scheduling default comes from

This page says which setting wins when the same scheduling value is set in more than
one place. It describes the code as it is today (2026-11). It is for developers and
for organizers who want to know why a match has the length it has.

## The four places, from general to specific

**1. Template.** A new tournament starts from a setup template. The standard one is
`core/setup/setup_templates/rcj-standard.json` (soccer slot 40 minutes, no grid start, one
referee per match). `apply_template()` in `core/setup/apply_template.py` copies these values into
the tournament's stored schedule template once, when the tournament is created. The
template is not read again after that.

**2. Wizard choice.** The setup wizard's leagues step (`LeaguesStepForm` in
`core/forms/setup_wizard.py`, saved by `core/views/setup_wizard.py`) lets an organizer type a
soccer slot length and a grid start for all leagues. Those values are written into the
tournament's stored schedule template, replacing what the template set. Ticking a league
in the "own slot or grid start" box makes the wizard delete that league's own values
(`set_league_overrides(..., None)`), so the wizard can also undo a league-level setting.

**3. Stored config.** This is what the resolvers read at run time, most general first:

| Level | Model and field | Meaning when empty |
|---|---|---|
| Tournament | `ScheduleTemplate` (`soccer/models/schedule.py`), one per tournament: `default_match_duration`, `grid_anchor`, `referees_per_match`, `referees_per_match_max`, `rest_free_slots`, `default_period_duration`, `default_half_time_duration`, and others | Always set. The model default for the slot is 40 minutes. |
| League | `LeagueScheduleOverrides` (`soccer/models/schedule.py`), one per league: `match_duration`, `grid_anchor` | Null means "inherit from the tournament". The row is deleted when both are null (`set_league_overrides` in `core/forms/tournament.py`). |
| Stage | `SoccerStageConfig` (`soccer/models/config.py`): `referees_per_match`, `referees_per_match_max` | Null means "inherit from the tournament". These fields change how many referees a match gets. They do not change any time. A stage has no slot length. |

The tournament's values are edited on the schedule settings form (`ScheduleTemplateForm`
in `core/forms/tournament.py`). The league values are edited on the league form (the
"Slot length (minutes)" field, `match_duration_minutes`, in the same file).

**4. Per-match override.** `Match.duration` (`soccer/models/match.py`). Null means
"inherit from the league and tournament". It is set for one match only.

Wizard and template values are not a separate layer at run time. They are writes into
the stored config above. Once saved, they only matter as the values the next level
inherits from.

## Resolvers

Use these functions, not the fields, when you need an effective value.

| Question | Function | Order it checks |
|---|---|---|
| How long does this match reserve on its field? | `effective_match_duration(match)` in `soccer/schedule/autoplace.py` | `Match.duration`, then `LeagueScheduleOverrides.match_duration`, then `ScheduleTemplate.default_match_duration` |
| What is the league's grid step? | `league_slot(league)` in `soccer/schedule/autoplace.py` | League override, then tournament. A per-match value never changes it. |
| Slot plus live clock for one match | `effective_match_timing(match)` in `soccer/schedule/autoplace.py` | Slot from `effective_match_duration`. If two periods plus half-time do not fit in a short slot, the period is shortened. |
| Gap a team gets between two matches | `rest_gap(league)` in `soccer/schedule/autoplace.py` | `rest_free_slots` times `league_slot`. |
| Where the first slot of a day starts | `league_grid_anchor(league, window_starts)` in `soccer/schedule/autoplace.py`, which calls `resolve_anchor` in `soccer/schedule/grid.py` | League `grid_anchor`, then tournament `grid_anchor`, then the earliest field opening that day. |
| Minimum referees per match | `referees_per_match_for(stage)` in `soccer/schedule/autoplace.py` | Stage `referees_per_match`, then tournament. Returns the value and where it came from. |
| Minimum and maximum referees for the planner | `referee_staffing_for(stage)` in `soccer/schedule/autoplace.py` | Minimum as above. Maximum: stage, then tournament, then minimum plus one. Never above 5. |

The league page (`core/views/league.py`, around line 76) repeats the slot chain for its
display. Keep that in step with `effective_match_duration` if you change either.

## Example: the length of one match, at each level

Tournament "Spring Event", league X, match M in league X.

1. **Template only.** The tournament is created from `rcj-standard`. The stored tournament
   slot is 40 minutes. League X has no override and `Match.duration` is null. The
   resolver returns **40 minutes**.
2. **Wizard choice.** The organizer types 35 minutes in the wizard for all leagues. The stored
   tournament slot is now 35 minutes. League X still has no override. The resolver
   returns **35 minutes**.
3. **League level.** The organizer sets League X to 30 minutes on the league form. This writes
   `LeagueScheduleOverrides.match_duration = 30` for League X only. Every match in League
   X now resolves to **30 minutes**. Other leagues still get 35. The grid step for League X
   is also 30.
4. **Per-match.** The organizer sets M to 25 minutes. This writes `Match.duration = 25` for M
   only. M resolves to **25 minutes**. The other matches in League X stay at 30, and the
   grid step stays at 30.
5. **Wizard again, with League X ticked as "own values".** The wizard deletes League X's
   override. Match M still has its own 25 minutes, because a per-match value is not
   touched by the wizard. The other matches in League X go back to 35.

## Things to know

- A stage has no slot length. The stage level only affects referee counts.
- A per-match value is the only level the wizard never changes. Clearing it means setting
  `Match.duration` back to null on that match.
- A planned change (the data-model simplification) would fold `LeagueScheduleOverrides`
  into columns on `League`. When that lands, update the tables and the example on this
  page. The order of precedence stays the same.
