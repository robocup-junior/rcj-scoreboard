# Referee match schedule views (public + "my matches") — design

**Status:** Spec #1 of 2. This spec is read-only schedule views plus the
`Referee ↔ User` link that both surfaces depend on. Scoped result-entry
(a referee may enter results only for *their* assigned matches) is deferred
to **Spec #2** and is explicitly out of scope here.

**Related:**

- `soccer/models.py` — `Referee` (~:1135), `MatchReferee` through-model
  (~:1381, reverse relation `referee.match_assignments`), `Match` (~:450).
- `core/referee_views.py` — existing Host/public referee CRUD + detail views.
- `core/tournament_urls.py:241-279` — where referee URLs are mounted.
- `core/tournament_views.py` — `HomeView` (~:35), `TournamentDashboardView`.
- `core/scopes.py` — `tournaments_visible_to`, `can_enter_results`,
  `can_edit_tournament`.
- `core/mixins.py` — `PublicOrMemberMixin` (~:50).
- `2026-06-17-referee-app-final-result-api-design.md` — that spec deliberately
  noted the domain `Referee` has **no** linked `User`. This spec adds that link
  (see §6, relationship to the capability-token flow).

## 1. Purpose

A referee currently has no way to see the matches assigned to them. The closest
external reference is catigoal's per-referee schedule page
(`catigoal.com/<SLUG>/matches?first_name=<first>&last_name=<last>`), which is a
public, no-login page filtered to one official.

We want two surfaces over the assignment data we already store
(`MatchReferee`):

1. **Public** — a per-referee schedule page anyone can open when the tournament
   is public, comparable to catigoal's link.
2. **Internal** — once a referee logs in, *their* upcoming matches are the first
   thing they see (a "Your upcoming matches" section on the home page, plus a
   per-tournament "My matches" view), with no need to know their own id.

Both surfaces are **read-only** in this spec: rows link into the match. The
ability for a referee to *enter results* for their own matches is Spec #2.

## 2. Locked decisions

- **`Referee` gains an optional `user` FK.** This is the only new schema. The
  request-time lookup that powers "my matches" is always via this FK — never by
  comparing emails at request time. Email is used only as the Host's *input* to
  find-or-create the account.
- **Host associates a referee with an account by typing an email** into the
  referee form; on save we `get_or_create` a `User` for that email (unusable
  password, magic-link only — the same onboarding the login flow already uses).
- **Public URL is id-based:** `/t/<slug>/referees/<id>/matches/`. No `?name=`
  query. Name search already exists on the referee list.
- **Public view is gated by `PublicOrMemberMixin`** — visible to anyone for
  public tournaments, 404 for private tournaments to non-members.
- **"Upcoming" = not finished** (scheduled or in-progress), start time ascending.
  A collapsed **"Past matches"** section (most-recent first) sits below.
  Matches with no start time group under "Unscheduled" and sort last.
- **Read-only.** No permission changes in this spec. `can_enter_results` is
  untouched.

## 3. Data model

Add to `Referee` (`soccer/models.py`):

```python
user = models.ForeignKey(
    settings.AUTH_USER_MODEL,
    on_delete=models.SET_NULL,
    null=True, blank=True,
    related_name="referee_records",
)
```

- `on_delete=SET_NULL`: deleting a `User` must not cascade-delete a referee
  record that carries availability/eligibility/conflict/assignment history.
- `related_name="referee_records"`: a `User` can be a referee in several
  tournaments, so this is reverse-many. The internal surface iterates
  `user.referee_records.all()`.
- **Constraint:** `UniqueConstraint(fields=["tournament", "user"],`
  `condition=Q(user__isnull=False), name="referee_one_account_per_tournament")`
  — at most one referee record per account per tournament; many nulls allowed.

Migration: add column + constraint. No data backfill (existing referees keep
`user=NULL` until a Host links them).

## 4. Association mechanism (Host links referee → account)

In `RefereeCreateView` / `RefereeUpdateView` (`core/referee_views.py`) add an
**email** field to the referee form (not a raw FK dropdown — Hosts think in
emails, and the account may not exist yet):

- On save, if email is blank → `user = None`.
- If email is present → normalize (lowercase, matching the `User.save()`
  override), then `User.objects.get_or_create(email=...)` with an unusable
  password. Assign the resulting user to `referee.user`.
- Validate the `(tournament, user)` uniqueness in the form's `clean()` so the
  Host gets a friendly error if that account is already another referee in this
  tournament (rather than an IntegrityError).
- The detail page (`RefereeDetailView`) shows the linked account's email (Host
  view only) so a Host can confirm/clear the association.

Pre-populating the form's email from an existing `referee.user` lets a Host
change or clear it on edit (clearing the email → `user = None`).

## 5. Public per-referee schedule view

`RefereeMatchesView` (new, in `core/referee_views.py`), mounted at
`/t/<slug>/referees/<id>/matches/` (name e.g. `tournament:referee_matches`),
gated by `PublicOrMemberMixin` (same visibility semantics as the rest of the
public surface: public tournament → anyone; private → 404 for non-members).

Query: `MatchReferee.objects.filter(referee=<ref>)` with
`select_related("match", "match__venue", ...)` and the team/league/stage joins
each row renders, split into **upcoming** and **past** by match status/start
time, ordered per §2.

Reachable from the public `RefereeDetailView` ("View schedule") and from the
referee list. Read-only — each row links to the match page.

## 6. Internal "my matches" surfaces

Driven by the logged-in user's `referee_records`:

- **Home page (`/`, `HomeView`)** — add a top section **"Your upcoming
  matches"**, rendered only when `request.user` has ≥1 linked referee record
  with future assignments. Cross-tournament (a person may referee in several
  tournaments). Each row links into the match. This is the "first thing on
  login" requirement.
- **Per-tournament "My matches"** — the §5 list auto-resolved to the logged-in
  user's referee record in *this* tournament (so they need not know their id).
  Linked from the sidebar when `request.user` has a referee record in the
  current tournament. If the user is a referee in this tournament but has no
  matches yet, show an empty state.

Both reuse the same row-rendering partial as §5.

**Relationship to the referee-app capability-token flow:** the
2026-06-17 spec mints a per-match token from an *Editor's* authenticated
session and explicitly did not link `Referee → User`. This spec adds that link
for scheduling/identity. It does **not** change the token flow. Spec #2 (scoped
editing) will decide whether a linked referee's per-match edit rights
complement or partially supersede the per-match token; that decision is
deliberately left open here.

## 7. What a match row shows

Date/time (tournament timezone), venue/table, league + stage/round, home vs
away team, the referee's **role** (main / assistant / reserve, from
`MatchReferee.role`), and match status. One shared template partial used by the
public view, the home-page section, and the per-tournament view.

## 8. Out of scope (→ Spec #2)

- Any change to `can_enter_results` or the Editor mixins.
- Inline result entry from the schedule views.
- Self-claim / invite emails for referees (Host-driven association only here).
- A whole-league "all referees, next match each" control-desk board.

## 9. Testing

- Model: FK nullability, `SET_NULL` on user delete, `(tournament, user)`
  uniqueness (allows multiple NULLs; rejects a second link).
- Form: email get-or-create (existing + new user), normalization, clearing
  email unlinks, duplicate-link friendly error.
- Public view: visible for public tournament to anon; 404 for private to anon
  and to non-member authed user; upcoming/past split and ordering; unscheduled
  grouping.
- Home section: shown only with future assignments; cross-tournament; hidden for
  users with no referee records.
- Per-tournament "My matches": auto-resolves to the right referee; empty state.
