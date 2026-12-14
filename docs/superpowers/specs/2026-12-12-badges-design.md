# Badges: kinds, other badges and a server PDF (design)

Date: 2026-12-12. Status: built in branch `pr/W22-badge-kinds-pdf`, on main after #638.

## Intent

A host prints the name badges for a tournament from one place and gets the same sheets on every
computer. Every badge says what its wearer is (committee member, participant, mentor, volunteer,
or a kind the host adds, such as press), and each kind looks different on the sheet, so a door
volunteer can tell them apart at a glance. People who hold no role in the app (a sponsor, a
journalist) get a badge too.

## How it works today

#638 added **Print badges** to Teams and People. The button opens the list's preview
(`?badges=1`) with the same filters: Teams makes one badge per roster contact of the leagues the
user may read contacts in (`teams.pii.view`), or a write-in badge for a team without contacts;
People makes one badge per listed person with the roles that page shows. A pick list chooses the
badges; the size, the paper and "One badge per page" are typed in; the browser lays out HTML
badges and prints them. The output depends on the browser, its print settings and its fonts, and
every badge looks alike apart from its role line. Badges are keyed by row position, so the
picked set changes when the list changes.

## Goals

1. **A kind on every badge.** A badge kind is a tournament row with a name, a colour and optional
   artwork. Every tournament starts with four built-in kinds: Committee member, Participant,
   Mentor and Volunteer. Hosts can rename and restyle them and add their own (Press, VIP); a new
   kind needs no code. A built-in kind can't be deleted, nor can a kind that a badge still uses.
2. **Kinds from the roster.** A team member's contact is a Participant; any other contact (mentor,
   coach, parent) is a Mentor. A team without contacts gets a Mentor badge when it has a mentor
   name, else a Participant write-in. A person who holds a committee role in the page's sport (in
   any sport on the tournament-wide list) is a Committee member; everyone else on People is a
   Volunteer.
3. **Other badges.** On Badge setup a host adds badges for people without a role: a name, two
   free lines and a kind. They print with the People badges on the tournament-wide list when no
   league, sport, role or "unassigned" filter is set; the search matches their name and lines.
4. **One PDF from the server.** The server renders the badges with ReportLab and an embedded font,
   so every print station gets the same file. The preview is that PDF, shown in the page; the
   pick list and its count stay, and **Open PDF** opens it in a tab for printing. Badges are
   keyed by what they belong to (contact, team, person, other badge), not by row position.
5. **Artwork per kind.** A kind's artwork (PNG, JPEG or a one-page PDF, flattened to an image)
   fills the badge. Without artwork the badge gets a band in the kind's colour, or a default grey
   band when no colour is set. The name, the team or sport line and the kind or role sit on top.
6. **Size and paper per tournament.** Badge setup stores the badge size (default 90 × 55 mm,
   25–500 mm), the paper size and margin (default A4, 10 mm) and "One badge per page". The
   preview starts from these and can change them for one print without saving. Custom paper
   sizes and one badge per page stay: label printers need them.
7. **Crop marks.** When more than one badge fits on a page, short marks outside the grid show
   where to cut. One badge per page has none.
8. **The same gates.** Team member names print only for the leagues where the user holds
   `teams.pii.view`, as in #638. People badges need `volunteers.manage`; Badge setup needs
   `tournament.settings`. Printing works on an archived tournament (it writes nothing); setup is
   locked there.

## Non-goals

- A reprint button per row: a reprint is the pick list narrowed to one name.
- QR codes, photos, certificates and table name plates.
- Fonts or text positions per kind: the face layout is fixed.

## Schema

`BadgeKind`, `CustomBadge` and `BadgeLayout` are part of core `0001_initial`: there are no new
migration files until the first production deploy. A database migrated before this change is
wiped (`down -v`) and migrated fresh (`docs/deploy.md`).
