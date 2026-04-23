# Phase-1 sidebar IA wiring + tournament status pills

## Context

The current sidebar exposes 8 items (Home, Dashboard, Leagues, nested
League→Stage, Teams, Enter result, Sign out) but the app has ~44
unlinked URL routes. A per-view audit classifies 32 of those as
**READY** (complete view + full template, safe to deep-link with the
URL kwargs already in scope), 3 as **CONTEXTUAL** (small landing
adaptation needed), and 9 as **POST-ONLY** (action endpoints, not nav
targets). The gap is a navigation/discoverability gap, not a backend
build gap.

The design spec (`docs/superpowers/specs/2026-04-15-rcj-scoreboard-design.md:433`)
prescribes a per-tournament left nav with:
`Config · Venues · Leagues · Stages · Teams · Referees · Schedule · Matches · Standings · Publish`
— the current sidebar covers only Leagues, (nested) Stages, Teams.

Closed issue #50 ("Sidebar nav alignment with v3 linear-light mockup",
merged 2026-04-23, plan at
`docs/superpowers/plans/2026-04-23-sidebar-alignment.md`) established
the current rule: *don't render rows that don't have routes*. It cut
placeholder dead links. What it did not do — and no follow-up issue
tracked — is wire the 32 READY routes that already exist. This spec
closes that loop for Phase-1 eligible surfaces and adds the
tournament-phase pills the mockups require on the dashboard header.

Out of scope for this spec: Referees UI (#43), Schedule UX (#42),
tournament-wide Standings aggregator, Public views (#30), Archive +
export (#45), Audit log UI (#40), membership admin UI. Each has (or
should have) its own issue + spec; this spec takes none of them on.

## Goals

1. Tournament dashboard renders status pills derived from the
   existing data model: visibility (`Public`/`Private`), phase
   (`draft` / `in progress` / `complete`, computed from stage
   statuses), and frozen-stage count (`❄ n frozen` when any
   entries are frozen).
2. Sidebar exposes the READY host-config surfaces without adding
   new views: Tournament **Settings** (edit).
3. Each **League detail page** surfaces its per-league resources
   with clear CTAs: Teams (existing), **Venues**, **Stages admin**,
   **Import teams**. These are page-level affordances, not new
   sidebar rows, matching the Linear-Light mockup's "per-league
   resources" pattern.
4. Each **Stage detail/standings page** surfaces its per-stage
   actions with clear CTAs: **Manage entries** (seeding), **Progress**
   board, **Advance** (when eligible), **Unfreeze** (when frozen).
   Page-level affordances; no new sidebar rows.
5. All new affordances are permission-gated on the existing
   `can_edit_tournament` / `can_enter_results` predicates — viewers
   never see a link that 403s on click.
6. Zero new views, zero URL changes, zero model schema changes.
   One small model helper (`Tournament.get_phase()`) + one extracted
   helper (`Stage.is_frozen`) are the total backend delta.

## Non-goals

- New views for Referees, Schedule, per-league Matches index,
  tournament-wide Standings, Audit, Export, Archive, Membership.
- Changes to URL routing (no new routes, no renames).
- Changes to the nested `League → Stage` sidebar tree below the
  tournament row — its structure stays exactly as it is today.
- Mobile/responsive polish beyond what the existing Linear-Light
  tokens already provide.
- Revisiting issue #50's "only render rows that have routes" rule —
  this spec respects it and only adds rows whose routes already exist.

## Architecture

### Backend additions (minimal)

**`Tournament.get_phase()`** — method on `core.models.Tournament`.

```
Returns one of: "draft", "in_progress", "complete".

Rules (derived from Stage.status ∈ {draft, open, complete}):
- "complete"    — tournament has at least one stage AND every stage
                  is `complete`.
- "draft"       — tournament has zero stages, OR every stage is
                  `draft`.
- "in_progress" — otherwise (any stage `open`, OR any mix of `draft`
                  + `complete` where work has started but not
                  finished).
```

Lives next to `is_archived`/`_sync_archived_at` in `core/models.py`.
Pure query — one aggregation over the tournament's stages. Tests pin
each branch of the truth table.

**`Stage.is_frozen` property** — extract the existing
`_stage_has_frozen_entries()` helper in `core/stage_entry_views.py`
onto the `Stage` model as a property that delegates to the same
`self.entries.filter(frozen_at__isnull=False).exists()` query. Moves
the logic to its owner and makes it reusable from templates. The
existing helper becomes a thin forwarder (`return stage.is_frozen`)
so call sites stay byte-stable for the initial commit; follow-up
cleanup can inline it.

**`Tournament.frozen_stage_count`** — property returning the number
of stages that have ≥ 1 frozen entry. **One aggregated query**:

```
StageEntry.objects
  .filter(stage__league__tournament=self, frozen_at__isnull=False)
  .values("stage").distinct().count()
```

Used on the dashboard header. Per-stage `is_frozen` checks on the
league-detail page (N stages in view) are cheap enough at dashboard
render (each hits one index on `StageEntry.frozen_at`) for Phase 1;
if the league has many stages we revisit with a prefetch.

**Advance eligibility** reuses the existing `_populate_gate()` helper
in `core/stage_entry_views.py:113`: button visible iff the stage has
a `soccer_config.seed_source_stage` set AND zero Match rows on the
target stage. For the stage_standings page the same predicate
applies; expose it via a `can_advance_from_source(stage)` pass-
through function (or hoist `_populate_gate` to a public name) —
pick whichever leaves the existing module untouched.

### Context processor updates

`core.context_processors.nav` already computes
`nav_can_enter_results` by reusing cached facts. Add:

- `nav_can_edit_tournament: bool` — mirrors `can_enter_results` but
  stricter (host-only): reuses `user.is_superuser`, `membership_role`,
  `is_region_admin` — no new queries.
- Gates the **Settings** sidebar row.

Existing `nav_tournament_leagues` stays unchanged.

### Template changes

**`templates/_sidebar.html`** — add one row under the tournament's
team-count row, below `Enter result`:

```
{% if nav_can_edit_tournament %}
  <a class="side-item ..."
     href="{% url 'tournament:edit' slug=tournament.slug %}">
    <span class="icon">⚙</span>
    <span>Settings</span>
  </a>
{% endif %}
```

No nested changes. No other sidebar edits.

**`templates/tournament/dashboard.html`** — extend the header block
with a pills row, rendering:

- `● Public` (green `ok`) or `● Private` (muted) from `is_public`
- `● <phase>` from `tournament.get_phase()` — color coded:
  `draft` muted, `in_progress` accent orange, `complete` green
- `❄ n frozen` (amber `warn`) only when `frozen_stage_count > 0`
- `● Archived` (burgundy `emphasis`) only when `is_archived` — cheap
  addition since the field already exists; no enforcement implied

Pills are plain spans with token classes; the Linear-Light palette is
already loaded.

**`templates/core/league_detail.html`** — add a "Resources" actions
row at the top of the page (not a tab), host-gated:

- **New team** → `tournament:team_create`
- **Import teams** → `tournament:team_import`
- **Venues** → `tournament:venue_list`
- **New stage** → `tournament:stage_create`
- **Edit league** → `tournament:league_edit`

The existing stage list on this page gets per-row actions it doesn't
have today: **Edit**, **Delete**, **Manage entries**, **Progress**,
**Advance** (gated by `can_advance_from_source(stage)` — stage has
`soccer_config.seed_source_stage` set AND no match rows yet),
**Unfreeze** (when `stage.is_frozen`). All reuse existing URL names.

**`templates/soccer/stage_standings.html`** — add a stage-actions
row: **Manage entries**, **Progress**, **Advance** (when
`can_advance_from_source(stage)`), **Unfreeze** (when
`stage.is_frozen`). Host/editor gated.

Everything is existing URL names. No new view functions.

### Styling

Pills and action rows use the existing Linear-Light tokens
(`accent`, `ok`, `warn`, `emphasis`, `mute`). No new CSS tokens.

## Permissions

| Affordance                          | Predicate                   |
|-------------------------------------|-----------------------------|
| Settings sidebar row                | `can_edit_tournament`       |
| Status pills                        | visible to anyone who sees the dashboard |
| League-resources row (all actions)  | `can_edit_tournament`       |
| Stage-actions row (entries, advance, unfreeze, edit, delete) | `can_edit_tournament` |
| Stage-actions row (progress)        | (same gating as standings — `PublicOrMember`) |

No new permission functions. Everything reuses `core/scopes.py`.

## Testing

1. `test_tournament_phase.py`
   - Empty tournament → `draft`
   - All stages `draft` → `draft`
   - Any stage `open` → `in_progress`
   - All stages `complete` & at least one league with stages → `complete`
   - Tournament with no leagues → `draft`

2. `test_sidebar_links.py` additions
   - Host sees **Settings** row; editor does NOT; viewer does NOT
   - Settings row links to `tournament:edit`
   - (existing six tests stay green)

3. `test_dashboard_pills.py` (new)
   - Public tournament renders `Public` pill; private renders `Private`
   - Each of the three phase values renders the matching label
   - `frozen_stage_count > 0` renders the snowflake pill; zero does not
   - `is_archived=True` renders the archived pill

4. `test_league_detail_actions.py` (new)
   - Host sees all resource-row links; editor sees edit-capable subset
   - Non-member 404s (existing behaviour; regression guard)

5. `test_stage_actions.py` (new)
   - Advance link visible only when `can_advance_from_source(stage)`
     is True (seed source set + zero matches)
   - Unfreeze link visible only when `stage.is_frozen`
   - All gated by `can_edit_tournament`

## Rollout

Single PR — all three template edits + the two model helpers + the
context processor addition + the five test modules — because the
changes are coupled (the pills use the helper; the sidebar row uses
the context-processor flag; the league-detail actions share the
gating with the sidebar row). Splitting would produce intermediate
commits that render partial UI.

## Follow-up issues (filed after this spec lands)

1. **Meta-sidebar-coverage** — tracker listing the 32 READY routes
   and their current sidebar exposure; closes the loop from #50 so
   future feature PRs have a checklist. Not a build issue — a
   documentation issue.
2. **Tournament-wide Standings aggregator** — the view this spec
   does not add. Wait for user demand before scoping.
3. **Tournament membership admin UI** — host-facing invite/remove
   screen. `TournamentMembership` model is complete; only UI missing.

## Open questions

None at spec time — every affordance added here uses an existing
route + template pair, an existing permission predicate, or a
derived-from-existing-field helper. Codex review may uncover
concerns during implementation; this spec gets a "historical"
banner if so, matching the repo's convention.
