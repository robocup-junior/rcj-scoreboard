> Superseded by `2026-11-07-documents-cabinet-design.md` for portal actions and Cabinet scope.

# Team contacts, account access and team schedules

This PR connects team contacts to mail, Rescue portal access and a view across a
mentor's teams. It covers issues #249 and #250, and the first usable parts of
#206, #272 and #295.

## Contacts and mail

Each team has contacts with an email, an optional name and a mentor/member kind.
Email addresses are normalized to lowercase and are unique within a team,
including database writes. Hosts and the committee can manage contacts through
the existing private team form. The same PII permission protects roster displays.

The migration copies the existing mentor email and valid addresses found in
Members. It keeps the original columns for reference. The team form and Django
admin show those previous details read only. CSV updates preserve existing free
text Members, but can extract addresses supplied by a legacy import.

CSV retains its existing header contract and accepts an optional `contacts`
column. Each line in a quoted cell is `kind | optional name | email`. A nonempty
cell replaces the contact list, so preview shows every resulting address. A blank
cell keeps contacts. When no contacts are supplied, valid addresses in the legacy
mentor and Members cells add missing addresses without changing existing contact
names or kinds. Addresses longer than the contact email field allows stay only
in the preserved legacy text. The form can remove every contact.

Mail sends one separate message per contact per selected team. It deduplicates
addresses within each team, and offers mentors only. A mentor registered for two
selected teams receives both messages because each contains that team's variables
and private link. Removing a contact removes it from future mail. The retained
legacy columns are not a mailing fallback.

## Portal identity and revocation

Private links keep working without login. Account access uses the existing
email magic-link sign-in. An active account may open a Rescue team's portal when
its current email matches a current contact, regardless of contact kind. Contacts
receive no staff capabilities. Existing staff capabilities still apply to staff.

Account requests use the reserved `account` marker in the existing portal URL.
Every request checks the current address against current contacts. All portal
links, upload URLs and POST redirects preserve this marker. Account users never
receive the reusable private token. Cabinet downloads check this access too, and
keep their existing own-team/broadcast-folder rules. Existing inline document
image URLs continue to use their separate image keys.

The My teams page is available from Home and the account portal. It lists only
teams linked to the signed-in email, including teams across tournaments. It shows
upcoming activity and recent results. It does not display other contacts.

Hosts can confirm Regenerate link to rotate the token on the existing profile.
GET only displays the confirmation. POST invalidates all previous private portal
links without deleting submissions, answers, files or bookings. Contact account
access continues. Removing an email immediately ends its account access and does
not revoke a private link that person already holds. Hosts can rotate that link
separately.

## Team schedules and host shortcuts

The tournament landing has a team picker. Team names on roster pages link to the
same schedule. This page follows existing tournament visibility: anonymous users
need a public tournament, and signed-in users retain the app's current tournament
visibility. It shows times, fields, rounds, stages and soccer opponents. It omits
draft-stage events, result status, scores, maps, comments, contact details and
portal tokens. Public upcoming/past ordering depends on time rather than hidden
result state. Cancelled appointments are omitted from this public schedule.

The Rescue portal and My teams reuse the schedule renderer. These private views
can include the team's draft-stage appointments, result statuses, completed soccer
scores (with the linked team first) and signed Rescue scores. Times use the tournament's configured timezone.
Upcoming activity appears first, then unscheduled activity and recent activity.
Soccer byes do not require attendance and are omitted.

Hosts and authorized Rescue committee members get Open team portal and Copy
portal link on team pages, team Cabinet folders and Cabinet team lists. Open uses
account mode. Copy returns the private link. Only hosts see Regenerate link.
Actions are limited to Rescue teams. Existing Cabinet host access across sports
is retained while the global portal decision in #293 remains open.

## Remaining work

- #206 still needs standings and inspection summaries
- #272 interview rows need the interview models from #178
- #295 still needs the global Cabinet/portal scope decision from #293

## Verification

Tests cover contact normalization and migration extraction, private form writes,
CSV replacement, per-team mail delivery, account scoping, immediate removal,
deadlines, upload/download access, link rotation and schedule visibility. Existing
portal-token tests continue to exercise anonymous link access.
