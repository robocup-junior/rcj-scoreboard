# Public site and low-role view (design)

Status: decided with the user on 2026-11-18. Calls marked *(my call)* are mine; the user asked to be asked only the critical questions.

## Intent
- Visitors without an account, and staff below the committee level, should land on an inviting overview of tournaments, not a staff workspace.
- Opening a tournament should show what matters to a visitor or helper:
  - what the tournament is
  - when and where it happens
  - where your team plays
  - how to help
  - for helpers: their own tasks
- The staff-only clutter goes: Visibility, hours and time zone, the "order N" of leagues, Schedule/Fields buttons, and the leagues tree in the sidebar.

## Out of scope (separate project, later)
- The account lifecycle:
  - an "ended" state for tournaments
  - refusing login when all of a person's tournaments are over (committee excepted)
  - a "with slot manager / standalone" setting that controls login, and SSO

  This belongs with #551, #283 and #188.

## Decisions
1. **Which tournaments a signed-in person sees** (user decision). The public ones plus their own, own first.
   - "Own" means any of:
     - a host membership
     - a staff grant (committee included)
     - a reviewer row
     - a linked referee record
     - a volunteer linked by a host
     - a team contact email on a team
     - a pending volunteer request
   - Region admins also see their region's tournaments, and site admins see all *(my call)*.
   - A private tournament without such a link answers 404 to a signed-in person, as it does to an anonymous visitor. This fixes #522 and makes the "Private: visible only to you and members" help text true.
2. **Home page, for everyone:**
   - Removed: the "Join a tournament" code box (organizers hand out QR codes and links), "Organize a tournament", "Official duties", and the table.
   - New: tournament cards in two groups, "Your tournaments" (signed in, if any) and "Tournaments" (public, minus your own).
   - Each group is ordered Live now, then Upcoming (soonest first), then Past (newest first, the first 6 shown, the rest behind "Show past tournaments") *(my call)*.
   - Signed-in people see a compact "Your tasks" strip above the cards *(my call: these are today's useful home lines)*:
     - reviews to do
     - interviews to do, once interviews land
     - upcoming matches
     - pending volunteer requests
   - Organizers keep "+ New tournament" in the page head. Others get a small footer line, "Organizing a tournament? Request one", linking to the existing request page *(my call)*.
3. **Tournament card:**
   - a colour band per sport mix
   - name
   - a status pill: Live now (today within the dates) / Upcoming (in N days) / Finished, plus Archived
   - dates, region
   - sport chips with league counts ("Soccer · 4 leagues")
   - team count
   - your role pills on your own tournaments (Host, Soccer committee, Referee, Reviewer, Team contact…)
   - private marked with a lock

   The whole card is the link. There is no image field; I add none now *(my call; an upload can come later)*.
4. **Sidebar:**
   - Below committee (no committee grant, not host, region admin or site admin):
     - no sidebar on Home
     - inside a tournament, only the Dashboard plus the entries their roles give (My matches, My reviews, My inspections, My interviews, Enter results, Calendar, Messages where their caps allow)
     - Leagues, Teams, Fields and the whole leagues/sports tree are hidden
     - their pages stay reachable through those entries and the dashboard
   - Committee and above keep today's sidebar.
5. **Tournament page for the public and below committee:**
   - **Hero:** name, status pill, dates, region, sport chips, and the description (`Tournament.description`, now shown prominently, with line breaks kept).
   - **Removed** for these audiences: the top-right buttons, the Properties panel (Visibility, hours, time zone) and "order N" on leagues.
   - **"Find your team":**
     - a type-to-search box listing every team as "<name> · <league>"
     - picking a team opens its schedule page
     - it works without JavaScript as a plain select with a Show button
     - the user approved this chooser explicitly, so the allow-list entry is fine
   - **Leagues** as small cards: sport, name, team count, and a link to standings or results where a public page exists.
   - **"Other calendar items":** kept, restyled.
   - **"Help at this tournament":** the volunteer card, generalised. It names the open helper roles, links to the volunteer request, and is hidden from people who already hold a role.
   - **Signed-in people below committee** additionally see a "Your tasks here" panel first. It holds the same lines as the home strip, for this tournament.
   - Committee and above keep today's dashboard (to-do list, wizard and so on). The Visibility strip stays for hosts, since they need it.
6. **Tests:** few and useful, per the user's rules.
   - URL access: a private tournament is 404 for unrelated signed-in people and 200 for linked ones; the home lists show the right cards per person.
   - Input: the team search picks a team and lands on its schedule.
   - No tests of wiring or structure.

## Look
- Cards use the existing tokens in `static/css/rcj-theme.css` (panel radius, `--accent`, pills).
- A grid of cards with `minmax(280px, 1fr)`, at most 3 columns.
- The status pill uses `--success` (live), `--accent` (upcoming) or `--muted` (finished).
- The public tournament page is one column with the hero first; the team finder sits just below the hero, because it's the most used action.
