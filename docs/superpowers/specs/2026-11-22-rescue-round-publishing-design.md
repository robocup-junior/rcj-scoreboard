# Rescue: publish round scores, publish the overall ranking

Date: 2026-11-22. Branch `feat/public-site` (PR #555). Refs #287, see #270.

## Intent

Reviewer question on #555: venue screens and visitors could only see a whole Rescue stage ranking through the per-stage "Disclose publicly" switch. The user wants finer, safer control: nothing is public by default; the committee publishes the scores of chosen rounds, and separately the league's overall ranking. Stage rankings (ranks, sums of best runs) are never public.

## How it works today

- `rescue.RescueRun` has `stage`, `round` (tournament-wide `RescueRound`, e.g. "R1"), `team`, `score`, `raw_score`, `normalization_group`, `status`.
- `rescue.RescueRankingConfig` (one per stage): `count_mode` (sum / mean normalized per group), `best_n`, `disclose` (makes the stage ranking public).
- The league's Overall ranking: `rescue/ranking_overall.py:compute_overall`, weights in `documents.RankingSettings.overall`, shown on the Ranking page.
- `core.League.final_ranking_published_at`: soccer's "publish the final ranking" switch.
- Public: the league's full standings page (`soccer:league_standings`) shows every disclosed rescue stage ranking; stage pages answer 404 to the public.

## Goals

1. **Publish rounds (committee), inside the existing cards.** Ranking page → Runs tab (`templates/rescue/ranking_page/runs.html`) already has one collapsible card per league with a section per run stage, each with its run-counting form (`save_runs`, autosaved via `data-rank-form`). No new card: each stage section's form gains a "Published rounds" row with one checkbox per round that has runs in that stage (R1, R2, …). Ticked = that round's scores of that stage are public. Nothing ticked by default. It saves like the rest of that form (autosave, `<noscript>` Save), and the public state is visible as a pill next to each ticked round.
2. **League settings at the top of the same league card** (one small form, same autosave pattern):
   - *Scores shown as*: "Points" (the run's score) or "Normalized" (normalized per normalization group, the same rule the ranking uses).
   - *Several runs in one round* (rerun): "Best run counts" or "Last run counts". Only the counting run is shown publicly, and the internal stage ranking counts only that run per round too, so public and internal agree.
3. **Public round tables.** On the league's full standings page, one card per stage with at least one published round: rows = teams (team name), sorted alphabetically by team name; columns = the published rounds in round order; cell = the counting run's score in the chosen display, "—" when the team has no scored run in that round. No sum, no rank.
4. **Publish the overall ranking.** A "Publish overall ranking" / "Unpublish" button in each league's existing card on the Ranking page's Overall tab (no new card), stored in `League.final_ranking_published_at`. When set, the public full standings page shows the Overall ranking (rank, team name, total) above the round tables.
5. **Remove the per-stage "Disclose publicly" switch** (`RescueRankingConfig.disclose`, `RescueDiscloseForm`, its template parts and the public path that shows disclosed stage rankings). Schema changes go into a new numbered migration (`rescue/0019_…`), as the repo does for existing apps (see `docs/deploy.md`); no data migration is needed because nothing is published after the change.

## Non-goals

- Team codes (team names for now; maybe later).
- Live updates, venue display mode, per-day publishing.
- Soccer publishing is unchanged.

## Anti-goals

- An unpublished round's score reaching the public, including through the overall ranking before it is published.
- Two publishing controls for the same data.

## Approaches considered

- **A. Per (stage, round) publish flags plus a league overall switch (chosen).** Matches the committee's mental model (rounds), keeps stage rankings internal.
- B. Keep per-stage disclose and add "up to round N". Rejected: the user wants round tables, not rankings.
- C. Tournament-wide round publishing. Rejected by the user: each league's committee publishes on its own.

## Decided by the user

- Publishing per league and round, as checkboxes inside the existing Runs-tab league cards (no new card).
- Public tables list round scores only, no sums, sorted by team, not by score; team names for now.
- Score display (points or normalized) and the rerun rule (best or last run of a round) are per-league settings.
- The per-stage switch goes; one switch publishes the overall ranking.
- Into #555.

## Builder's calls

- Settings and flags live on a new per-league model (e.g. `RescuePublishing`: league, `score_display`, `rerun_rule`, published (stage, round) pairs) or on `RescueRankingConfig`; pick the smaller clean shape.
- Only scored/signed, non-cancelled runs count.
- Overall publish reuses `League.final_ranking_published_at`; the public overall is computed live while published.
- Rows sorted by team name, case-insensitive.

- Demo and tests: the shared demo DB (ports 8003 and 8005) gets the new migration through `migrate` on the 8003 container; right after, merge `feat/public-site` into `feat/team-home` so 8005 runs code that matches the schema. Local test runs after the migration use `--create-db` once.
## Tests (few feature tests)

- Committee ticks R1 of a stage: the public full standings shows R1 scores with team names; R2 (unticked) is absent; with nothing ticked the stage shows nothing publicly.
- Rerun rule: a team with two runs in R1 shows the best or the last per setting.
- Display "Normalized" shows normalized scores.
- Overall: absent publicly until published, present after.
- A user without rights in the league cannot publish (403/404).
