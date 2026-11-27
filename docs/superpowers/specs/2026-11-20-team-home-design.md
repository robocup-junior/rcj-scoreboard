# Team home: team cards for contacts, direct portal landing for members

Date: 2026-11-20. Branch `feat/team-home`, built on `feat/public-site` (PR #555, the new Home with tournament cards). Refs #206.

## Intent

Mentors and team members are the largest group of signed-in users, and today they have to find their team through a separate "My teams" page. Signing in should put them where they work:

- a mentor (or coach, parent, any adult contact) sees all of their teams at a glance on Home and opens a team's portal in one click;
- a student lands straight in their team's portal.

## How it works today (facts the design builds on)

- No mentor account type exists. A contact is a `TeamContact` row (`core/models.py`) with `email` and `kind`; `kind` is `member`, `mentor` or a host-defined `ContactKind` (Coach, Parent…). Access comes from `core/team_contacts.py:linked_teams(user)`, which matches the email and ignores the kind.
- A `Team` belongs to one league, so one league to one tournament. "The same team in two tournaments" is two `Team` rows that share a contact email.
- After sign-in, `core/landing.py:post_login_url(user)` decides the landing page; a stored `next` always wins (`core/views/auth.py:verify_view`).
- The team portal (`documents/portal.py`, namespace `portal`, `t/<slug>/team/<team_pk>/`) has Overview, Submissions, Handouts and Schedule tabs. The calendar link (`ical/_personal_link.html`) sits on the Schedule tab; hosts rotate and revoke it there.
- "My teams" (`core:my_teams`, `core/views/my_teams.py`) shows a card per linked team with the email-reminder toggle (`notifications/_toggle.html`, `own_toggle`) and the calendar link (its own route `core:my_team_calendar`).

## Goals

1. **Landing after sign-in.** Straight to the team portal when ALL of these hold; otherwise Home:
   - every `TeamContact` row for the user's email has kind `member`;
   - those rows are on exactly one team (so one tournament);
   - the user has no other role or link anywhere (no staff role, referee record, volunteer link, judge, reviewer, pending request).
   - A stored `next` still wins.
2. **"Your teams" on Home** for every signed-in user with linked teams, above "Your tournaments":
   - one card per linked team: status pill (live / upcoming / past, same helper as the tournament cards), team name, league, **tournament name always shown**, next scheduled item or "Nothing scheduled yet";
   - the card opens the team portal in the same tab;
   - past tournaments fold away like the tournament cards' "Show past tournaments".
3. **"Stay up to date" card on the portal Overview tab:**
   - email reminders on/off for the signed-in person's own email (`own_toggle`, posting to `tournament:my_notifications` with `next` back to the portal); hidden for staff viewing as the team and when `own_toggle` returns nothing (archived, notifications off);
   - the calendar link moves here from the Schedule tab (one place only), shown to contacts and to staff viewing as the team; hosts keep rotate/revoke (`host_only` / `is_host` as today);
   - the Schedule tab keeps the schedule itself.
4. **Remove "My teams":** the page, `core:my_team_calendar` and `MyTeamCalendarView` (the portal's `portal:calendar` covers it), the "My teams" task row on Home, and repoint the portal's "Switch team" link to "← Your teams" (Home). Update texts that mention My teams (team form help text, `ical/links.html`, `docs/data-protection.md`, docstrings). `my-teams/` answers 404.

## Non-goals

- No new account type, no member sign-up, no change to who gets access (`linked_teams` stays as is).
- No team registration (#524), no mentor-wide results/inspection dashboard beyond the cards (rest of #206).
- The public team page (`tournament:team_schedule`, follow card) is unchanged.

## Anti-goals

- A student with a second job at the tournament (referee, volunteer) being trapped in the portal: they land on Home.
- Duplicate controls: the calendar link must exist in one place in the portal.
- Staff viewing as the team switching their own email reminders by accident.

## Approaches considered

- **A. Team cards on Home + landing rule in `post_login_url` (chosen).** Reuses the Home card grid and the existing landing hook; removing My teams leaves one place to find teams.
- B. Keep "My teams" as the hub and only redirect there after sign-in. Rejected: the user wants Home to be the hub and My teams gone.
- C. A team chooser page for members with several tournaments. Rejected: Home with team cards already is that chooser, so a second page would duplicate it.

## Decided by the user

- Only kind `member` lands directly in the portal; mentor, coach, parent and other kinds get Home with team cards.
- A member with two teams in the same tournament gets Home with team cards to pick from.
- The calendar link and the email reminders live in a card in the team portal.
- "My teams" is removed.

## Builder's calls (marked as such in review)

- "Your teams" sits above "Your tournaments"; a contact's tournament still also appears as a tournament card.
- Team card opens in the same tab.
- The calendar link card goes on the Overview tab; the Schedule tab drops its copy.
- "Switch team" becomes "← Your teams" linking to Home.
- Card layout, wording and the next-item line follow the existing tournament card and `docs/DESIGN.md`.

## Tests (user rules: few feature tests, URL access and input to visible outcome)

- Sign-in landing: member with one team lands in the portal; mentor lands on Home; member in two tournaments lands on Home; member who is also a referee lands on Home; `next` wins.
- Home shows a team card per linked team with the tournament name, and it links to that team's portal.
- Portal Overview: a contact turns reminders on and off; staff viewing as team see the calendar link but no reminder switch.
- `my-teams/` answers 404; tests pinning My teams are removed or repointed.
