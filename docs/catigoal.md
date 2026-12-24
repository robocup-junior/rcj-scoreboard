# Importing tournaments from CatiGoal

CatiGoal (`catigoal.com`) is the legacy "RCJ Soccer CMS" many events
are published on. The importer (`soccer/catigoal/`) pulls a published
tournament — leagues, stages, teams, venues, referees and matches —
from CatiGoal's public read API and creates it here, normally as
**scheduled fixtures to be played and scored in this app**. The full
design (API reverse-engineering, stage classification, planner/
committer architecture) is in the spec:
[`docs/superpowers/specs/2026-06-12-catigoal-match-ingest-design.md`](superpowers/specs/2026-06-12-catigoal-match-ingest-design.md).
This page is the operator's guide.

## Web import (preview → confirm)

- **Where:** sidebar → *Import from CatiGoal*, i.e.
  `/tournaments/import-catigoal/`.
- **Who:** a region admin (or superuser) — the import creates a
  Tournament, so it is gated like tournament creation; the region
  picker only offers regions you administer.
- **Flow:** fill in the CatiGoal tournament code (the code in the
  CatiGoal URL, e.g. `RCJI25`), pick a region, optionally set a
  default country, timezone override, points scheme, visibility, and
  whether to import already-played scores. Submitting fetches the
  live feed and shows a **preview** (counts + warnings); nothing is
  written until you **confirm**. Confirm re-fetches and re-plans, so
  a feed that changed between the two steps is re-checked.
- **Refresh:** an imported tournament's dashboard has a
  *Refresh from CatiGoal* button (`POST /t/<slug>/refresh-catigoal/`,
  host-level permission). It re-runs the import with the settings
  persisted at import time — no form, no preview — and reports
  new / updated / unchanged match counts.

## CLI import

```sh
uv run python manage.py import_catigoal RCJI25 --region <region-slug> --dry-run
```

Flags (see `--help`):

| Flag | Meaning |
|---|---|
| `slug` (positional) | CatiGoal tournament code, e.g. `RCJI25` |
| `--region` (required) | Region slug the tournament is created in |
| `--dry-run` | Print the plan summary + warnings, write nothing |
| `--default-country XX` | ISO-2 fallback for teams whose country can't be parsed |
| `--timezone IANA` | Timezone override (required if the feed omits one) |
| `--actor-email a@b.c` | User recorded as importer (default: first superuser) |
| `--base-url URL` | CatiGoal host (default `https://catigoal.com`) |
| `--replace-imported` | Allow merging into a tournament that has local non-CatiGoal matches |
| `--import-scores` | Import CatiGoal goals as completed results instead of empty fixtures |

Always start with `--dry-run`: it prints per-entity create/update/skip
counts and every warning, so you can see what a real run would do.

## Re-import & idempotence

Re-running an import (CLI, web, or the refresh button) against an
already-imported tournament is safe and is the intended way to pick
up feed changes:

- Everything is keyed on CatiGoal identity stored in `external_ref`:
  the tournament by its CatiGoal slug (so a locally renamed
  tournament is still found), teams by CatiGoal team id, matches by
  CatiGoal match number. Leagues/stages/venues/referees go through
  `get_or_create` — re-importing never duplicates them.
- Each match carries the feed's `last_published` stamp; an unchanged
  feed row is **skipped** (a re-import of an unchanged feed is a
  near-zero-write no-op), a changed one is **updated** in place, a
  new one is **created**.
- **Results played here are never overwritten**: match updates only
  sync fixture fields (teams, time, venue, officials, …) while the
  local row is still in the `scheduled` state. Once a result has
  been reported in this app, a re-import leaves it alone.
- **Officials** follow the feed only where the feed changes them on a
  match that is still scheduled. A referee assigned here stays, a pinned
  assignment is never changed, and an official taken off here is not put
  back.
- The **stage format** (rounds, legs, bracket) is set when the stage is
  created. A refresh leaves it as you set it, and only raises the number
  of Swiss rounds when the feed has more.
- Hand-added local matches are never touched, but a full import into
  a tournament that has them requires the explicit
  `--replace-imported` / merge acknowledgement (the refresh button
  implies it, since a refresh only ever writes CatiGoal-keyed rows).
- Feed restructuring is handled conservatively: a renamed stage is
  adopted in place only when the evidence is unambiguous; existing
  stages are never renumbered (match codes embed the stage order).

One operational side effect: a refresh bumps `Match.version` only on
the scheduled fixtures whose fields it actually changes. A row whose
feed was re-published without a fixture change keeps its version (its
`external_ref` bookkeeping is written without a bump), so a referee
result posted against the pre-refresh version is accepted. Against a
row the refresh did change (e.g. a team reassignment), that result is
rejected with a 409 conflict like any other stale write (#205, #148).
The preview's match **Update** count is an upper bound: it counts every
row CatiGoal re-published, and the committed result reports the rows
that turned out unchanged as skipped. The bookkeeping-only write has an
audit entry like any other change, but does not touch `updated_at`.

## Goal cap: actual vs counted scores (#433)

A league's `goal_diff_cap` (default 10) decides what a game counts for in the standings;
results store the actual goals. An imported or replayed score is stored exactly as the feed
gives it and is treated as the **actual** score, so:

- If CatiGoal published scores it had **already cut** to the cap (a 15:3 shown as 13:3), they
  are stored as 13:3. They sit at the cap, so the standings count them unchanged, and the
  original actual goals are lost. The replay's standings comparison is then correct, but the
  match pages show 13:3 as the actual result.
- If the feed carries the real scores, the standings count the capped score and can differ
  from CatiGoal's own table when CatiGoal did not cap. The replay report shows such a team's
  goals as a difference, which is the signal to check the league's cap.
- The "points do not fit the score" and "score exactly at the cap" confirmations are for
  hand entry (grid, match form, Ctrl+K popup, referee app warning). Import and replay do not
  prompt; they write what the feed says.

## Replaying a past event (end-to-end check, #385)

Two commands run a finished CatiGoal event through the scoreboard and report where the
scoreboard would have done something different:

```sh
# GETs only: the public feed plus the public standings pages. Real names: keep it private.
uv run python manage.py catigoal_replay_export GO2026 /private/go2026.json
# Creates a NEW tournament (default slug replay-<code>), DEBUG only.
uv run python manage.py replay_catigoal /private/go2026.json --report-md /private/report.md
```

The replay walks the event in CatiGoal's time order. For each Swiss round it generates the
round, compares the pairing, puts CatiGoal's real pairing in place, auto-places it, enters
the real results and compares the table. A "Finals" stage with a final and a third-place
match (no semi-finals) becomes one knockout stage in the "Final and third place" format. Each difference is labelled
`bug`, `rule` (different but valid), `unsupported`, `data` (a CatiGoal artefact, e.g. a
table published before later corrections) or `info` (scheduling and referees). Results
missing from the feed are recovered from the published standings.

`--anonymise` on the export replaces team, school and referee names. The anonymised German
Open 2026 data is `soccer/tests/data/go2026_replay.json`; its slow test runs with
`RUN_SLOW_TESTS=1 uv run pytest soccer/tests/test_replay_catigoal.py`.

Tiebreaks (#432): each league has an ordered `tiebreak_order` (goal difference, goals
scored, head-to-head; default goal difference then head-to-head). CatiGoal used different
orders in different leagues, so a league entry in the replay JSON may carry
`"tiebreak_order": [...]`; without it the default applies and the report lists the
difference (German Open 1vs1 Lightweight: CatiGoal ranks the level top two by goals
scored). A bye counts as the league's `bye_home_goals` (default 10, i.e. 10:0 and 3
points); set it to 0 to reproduce CatiGoal's live 0:0 byes.

## Configuration

There is none — no settings or environment variables. The client
(`soccer/catigoal/client.py`) issues unauthenticated GETs to
`https://catigoal.com/rest/v1/<SLUG>/{matches,leagues}?format=json`
via stdlib `urllib`. The only override is the CLI's `--base-url`;
the web flow always uses the default host. Fetch timeout is 30 s on
the CLI and 20 s in the web views (the fetch runs inside the
request, so a degraded CatiGoal host surfaces as a form/flash error
rather than tying up a worker).

## Troubleshooting

- **"Could not fetch the CatiGoal feed …"** — network failure,
  timeout, HTTP error or a non-JSON response from the CatiGoal host.
  Check the tournament code (it must be published on CatiGoal), and
  that the host is reachable from the server. Nothing was written;
  just retry.
- **"N team(s) have no resolvable country; pass --default-country
  XX"** — some team affiliations don't parse to an ISO country, and
  both the CLI and the web preview refuse to proceed until a default
  country is chosen (web form field / CLI flag). The affected teams
  are listed in the warnings; the default is only applied to those,
  so pick the most common one and correct any stragglers in team
  management after the import.
- **"CatiGoal published no timezone for …"** — the feed's start
  times are naive wall-clock; without a timezone the whole schedule
  would be read as UTC and shift. Supply `--timezone Europe/Rome`
  (or the form's timezone picker). A *timezone_mismatch* warning
  means your override differs from what CatiGoal published — clear
  it unless the feed's timezone is actually wrong.
- **"Tournament has local non-CatiGoal matches; pass
  --replace-imported to merge."** — the target tournament contains
  hand-built matches. Re-run with `--replace-imported` (CLI) or tick
  the merge checkbox (web); local matches are left untouched either
  way.
- **"A tournament with slug '…' already exists and is not a CatiGoal
  import"** / **"already exists in a different region"** — the
  importer refuses to merge into a foreign tournament or to update a
  CatiGoal import from the wrong region. Rename/delete the clashing
  local tournament, or re-import from the owning region.
- **"stage '…' did not classify; its matches were NOT imported"** —
  a stage name the classifier doesn't recognise (see the spec's
  stage taxonomy). The rest of the import proceeds; either rename
  the stage on CatiGoal to a recognised pattern and re-import, or
  build that stage locally.
