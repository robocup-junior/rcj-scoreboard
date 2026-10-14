# Team and volunteer accounts, and CMS integration (exploration)

**Status:** proposed: open decisions (draft PR). This is an exploration with a recommended first step, not a full design.
**Date:** 2026-10-14
**Source:** 2026-10-13 soccer + rescue walkthrough (decisions D-AUTH-10-1, D-AUTH-11-1, D-AUTH-11-2, D-AUTH-12-1, D-AUTH-02-2); issue drafts AUTH-09, AUTH-10 (now including PUB-09), AUTH-11, AUTH-12; AUTH-08 only where it touches volunteer import.
**Related specs:** [`2026-09-30-league-scoped-access-navigation-design.md`](2026-09-30-league-scoped-access-navigation-design.md), [`2026-04-17-scopes-permissions-design.md`](2026-04-17-scopes-permissions-design.md), `docs/superpowers/specs/2026-10-08-federation-design.md` on branch `docs/federation-proposal` (layers 7–9: people, federated sign-in, volunteers), `docs/superpowers/specs/2026-10-12-volunteer-roles-only-design.md` on branch `origin/feat/volunteer-manager-v2`.
**Depends on / blocks:** D-AUTH-02-2 depends on the role list in [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`). This spec blocks part of [2026-10-14-team-facing-features-design.md](2026-10-14-team-facing-features-design.md) (`docs/spec-team-facing-features`): reviewers from volunteers (D-AUTH-07-2 option C) and option C of D-RDOC-08-1 (soccer portal access after AUTH-10; the suggested B does not wait on this spec). It shares the team-portal mockup with [2026-10-14-public-tournament-site-design.md](2026-10-14-public-tournament-site-design.md) (`docs/spec-public-site`). Team import from the registration system (#188) is not designed in any of the eight specs; when it is, it writes into the team contacts defined here.

## Summary

Teams reach their portal only through a secret link, and that link can't be revoked from the UI. A team stores one mentor email plus a free-text "Members" field. Volunteers may have to register in up to three systems: the registration CMS, a volunteer manager, and the scoreboard. The meeting agreed on the goals: more than one email per team, a portal link that keeps working, volunteers who are imported rather than re-registered, and roles that grant access when someone assigns them. It did not agree on the architecture. Marek: "I'm not convinced we know what we want at this point" (1:48:34).

So this spec does three things:
1. It names which "CMS" is meant each time, and asks for that to be confirmed first (Step 0).
2. It specifies the two pieces that need no decision: **several contacts per team** (AUTH-09) and a **"Regenerate link"** button for the team portal (the link-only part of AUTH-10).
3. For the five open decisions, it lays out the options against the work that already exists (the federation proposal, the volunteer-manager-v2 branch, a 2026-10-14 port plan in the CMS repo, and two planned scoreboard building blocks: volunteer requests and the view-only REFEREE membership). It suggests a first step that keeps the scoreboard side independent of whichever system ends up owning volunteers.

## Step 0: which "CMS"? Confirm this first

The meeting used "CMS" for two different systems. Every decision below reads differently depending on which one is meant.

| Where | What was said | System this spec assumes | Evidence |
|---|---|---|---|
| 21:04 | "this Open Rescue button … goes into the transplanted rescue CMS features" | **Rescue CMS** (`rcj-rescue-cms`), whose features PR #219 ported | `rescue/management/commands/import_cms.py:1-10` names `rcj-rescue-cms-1` as the source |
| 22:54–23:14 | "Mentor name and mentor email should probably be integrated with the CMS … the entire import of the team" | **Registration system.** For international events this is the RoboCup Federation CMS (`rcj-slot-manager`, #188). For regional events it is unknown | #188 "API to get registered teams from rcj-slot-manager" |
| 1:23:31 | "That's how we did it in the last few years … the only authentication is the link" | **Rescue CMS** (team token) | `rescue/models.py:57-65`: the token "mirrors the source CMS's `Team.document.token`" |
| 1:47:25–1:52:35 | "an API in the CMS that we can pull the list of volunteers from", "the CMS can become an SSO provider", "port it into being a CMS sub-function … three systems to two" | **RoboCup Federation CMS** (`rcj-slot-manager`) | Its README is titled "RoboCup Federation CMS". Its OIDC client id defaults to `cms.robocup.org` (`rcj_slot_manager/settings.py:324`). A VM → SM port plan dated 2026-10-14 is on its branch `origin/dbscoach/volunteer-manager-port-plan`. The rescue CMS's `users` are operator accounts, not a volunteer table (`import_cms.py:131`) |

**Assumption used below:** in AUTH-11 and AUTH-12, "the CMS" is the RoboCup Federation CMS (repo `robocup-junior/rcj-slot-manager`), shortened here to **SM**. The rescue CMS is meant only where this spec says "rescue CMS".

Three questions to confirm before any of D-AUTH-11-1, D-AUTH-11-2 or D-AUTH-12-1 is decided:
- **Q0-a:** Is "the CMS" in the 1:47–1:52 discussion SM? If it's another system (a regional registration tool, or the rescue CMS), Step 0 and D-AUTH-11/12 need rewriting.
- **Q0-b:** SM runs international (RoboCup Federation) events. What do regional tournaments on the scoreboard use for team and volunteer registration? Every path below needs a non-SM fallback for them.
- **Q0-c:** Is SM's Keycloak login (`SSO_ENABLED`, `sso.robocup.org`) live in production? Its roadmap lists it under "Coming next" (#115 in that repo). This changes D-AUTH-12-1.

**Outcome:** _pending_

## Decisions

| ID | Question | Options | Meeting leaning | Suggested default | Decided by | Unblocks |
|---|---|---|---|---|---|---|
| D-AUTH-10-1 | How does a team reach its portal? (also answers D-PUB-09-1) | A) link only · B) link + email sign-in for registered team emails · C) sign-in only | A now, link always works (1:24:25); B floated (1:23:31) | **B, staged:** A + Regenerate now; sign-in after AUTH-09 | rescue + maintainers | AUTH-10 sign-in part; option C of D-RDOC-08-1 ([2026-10-14-team-facing-features-design.md](2026-10-14-team-facing-features-design.md) (`docs/spec-team-facing-features`)) |
| D-AUTH-11-1 | Where does the volunteer manager live? | A) port into the CMS · B1) scoreboard, v2 branch · B2) scoreboard, full port (federation proposal) · C) separate system | A, "three systems to two" (1:51:02–1:52:07), but "not convinced" (1:48:34) | **A as the working assumption**, scoreboard keeps a thin import target; confirm Q0 first | all | AUTH-11, AUTH-12, D-AUTH-02-2, D-AUTH-07-2 |
| D-AUTH-11-2 | How do volunteer records get into the scoreboard? | A) API pull by CMS id · B) CSV import · C) self-service requests | start with an API pull (1:48:18–1:48:34) | **B first, keyed by CMS id; A once the CMS has an endpoint; C kept for walk-ins** | maintainers + CMS maintainers | AUTH-11; AUTH-07 option C |
| D-AUTH-12-1 | How do CMS users sign in to the scoreboard? | A) CMS as OIDC provider · B) magic link + match by email/CMS id · C) both · D) scoreboard joins RoboCup Keycloak (new) | SSO, "one system feel" (1:49:46–1:50:44) | **B now, C later** with the IdP the CMS settles on (A or D) | maintainers + CMS maintainers | AUTH-12 |
| D-AUTH-02-2 | How do volunteer roles relate to the hardcoded permission roles? | A) each volunteer role maps to one fixed permission role · B) separate · C) volunteer roles are the fixed list | assigning a role grants access (1:00:46, 1:52:35) | **A**, as a `grants` field on each volunteer role | all | AUTH-02/03 role assignment ([2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`)), AUTH-11 |

### D-AUTH-10-1: How does a team reach its portal?

**Context.** Rescue teams reach Document submission, Surveys, Cabinet and Reservations through one link that contains a 43-character token. Hosts copy it from Documents → Team access, and the welcome email inserts it as `${portal_url}`. At 1:22:52 someone asked: "And is this public, or is it behind a login where the team has to authenticate as itself?" The answer was: "the only authentication is the link. What we can probably also do is authenticate against the email that is part of the registration" (1:23:31), and "we could even import all of the team member emails and make sure that those all log in as the same team" (1:23:56). After testing it logged out: "It should work with just the link" (1:24:25).

![Before: Team access, with Open and Copy link but no way to revoke](../../design-review-2026-10/accounts-cms-integration/pub-before-document-public-checkbox.png)

*Before (main): Documents → Team access. "Open" and "Copy link" per team. Nothing revokes a leaked link.*

Code on `main` (727d055):
- `rescue/portal.py:43-64`: `TeamPortalMixin`. "The token IS the entire security boundary." It deliberately skips `PublicOrMemberMixin`, so the link works on private tournaments too. It is rescue-only.
- `rescue/models.py:52-80`: `RescueTeamProfile.access_token` (`secrets.token_urlsafe(32)`). `regenerate_token()` at `:78` has no caller outside tests.
- `templates/rescue/document_teams.html:74-75`: "Open" / "Copy link", built by `rescue/documents.py:766`.
- `core/mail_views.py:144-158`: mail stores the tokened URL in `OutboundEmail.click_map` and sends a click-tracking redirect (`MailClickTrackingView`, `:442-454`). After a regenerate, links in mail that was already sent lead to a 404. That is the point of revoking, but hosts need to be told.
- `core/views/auth.py:48-62, 65-90`: the magic-link login creates a passwordless user for any valid email and binds the link to the requesting browser. A team sign-in can reuse it as is.

**Options.**
- **A) Link only (today).** No model change. Add a "Regenerate link" action (ready now, see Proposed design §2). Downside: a forwarded link gives full write access until a host notices. A mentor with three teams has three links to find in their mail.
- **B) Link, plus sign-in with any email registered for the team.** Needs AUTH-09 contacts first. A signed-in user whose email is a contact of a team sees that team under "My teams" and opens its portal. The link keeps working (meeting decision, 1:24:25). Data model: none beyond AUTH-09. UI: a "My teams" list (account menu and tournament dashboard) and an "Who can sign in" list on the team page. Effort: S–M on top of AUTH-09. This also gives #206 (mentor view across teams) its team ↔ person mapping.
- **C) Sign-in only, links retired.** Conflicts with the decision at 1:24:25. Teams would need working email before an event, and minors' devices are often shared. Not recommended.

![After (mockup): the portal opened through its link, with a "private link, do not share" banner](../../design-review-2026-10/accounts-cms-integration/pub-after-portal.png)

*Proposal (mockup, from the set in [2026-10-14-public-tournament-site-design.md](2026-10-14-public-tournament-site-design.md) (`docs/spec-public-site`)): the portal shows a "private link, do not share" banner. The "Your schedule" card belongs to D-PUB-06-1 in [2026-10-14-public-tournament-site-design.md](2026-10-14-public-tournament-site-design.md) (`docs/spec-public-site`), not to this spec.*

**Suggested default:** _(proposal, not decided)_ **B, staged.** Ship A's "Regenerate link" now. Add email sign-in as soon as AUTH-09 contacts exist. It costs little because the magic link already exists, and nobody objected to it in the meeting.

**Outcome:** _pending_

### D-AUTH-11-1: Where does the volunteer manager live?

**Context.** "How much do we duplicate, and how much do we spill over into the CMS … Do we just import the people by email, or have an API in the CMS that we can pull the list of volunteers from?" (1:47:25). Marek: "I'd start with that, yeah… I'm not convinced we know what we want at this point" (1:48:34). Later: "I will have Claude dust off the thing where I had it go through the volunteer manager and port it into being a CMS sub-function … then at least we're down from three systems to two" (1:51:02). Rescue added that if the volunteer manager moves into the CMS, the scoreboard's league assignment and chair review can go: volunteers are auto-assigned to leagues by the role they picked, and committee members then assign the roles that grant access (1:52:02–1:52:35).

**What exists today. These efforts point in different directions:**

| Work | Where | What it does | Direction |
|---|---|---|---|
| Live volunteer manager (VM) | `robocup-junior/rcj-volunteer-manager` (React + Supabase) | Profiles, applications, selection, support, accommodation, email, on-site check-in. Holds one round of real volunteers | the system being replaced |
| Stefan's v2 branch | `origin/feat/volunteer-manager-v2` (2026-10-12, no PR) | Tournament-scoped `Volunteer`, host-configurable `VolunteerRole` (`1bf9b4b`), ranked role preferences, assignments, CSV import with `external_id` | **B1:** in the scoreboard |
| Federation proposal | `docs/federation-proposal`, layer 9 (2026-10-08) | "Port into a new Django app (`volunteers`) on a new branch, not on Stefan's branch". Retain all VM functionality; split `Volunteer` into a node-wide `Person` plus a per-tournament `VolunteerApplication` | **B2:** in the scoreboard, full port |
| SM port plan | SM branch `origin/dbscoach/volunteer-manager-port-plan` (2026-10-14, draft revision 2, nothing implemented) | Port VM into SM as a `volunteers` app. Recorded so far: allauth signup, per-league "volunteer manager" grant, email-code login, all VM events imported | **A:** in the CMS |
| Volunteer request | planned scoreboard building block | A public sign-up to referee that a host approves or denies. Refereeing is the only role it covers; other volunteer roles are #189 | an entry path, not an owner |

Issue #189 lists the full volunteer journey, and #190 describes the scoreboard as a "central entry point" that imports from a "Volunteer system → volunteers/judges".

**Options.**
- **A) Port into the CMS (SM).** The CMS owns application, selection, support, accommodation and volunteer email. The scoreboard only receives accepted volunteers with their league and preferred roles, and assigns access roles. Scoreboard data model: a thin import target (see Proposed design §4). Most of v2's application-side features would not be needed. Its import, role and assignment parts would be. Migration: none in the scoreboard. Effort here: M. Effort in SM: the port plan's 9 phases. This conflicts with the federation proposal's layer 9, so if A is chosen, layer 9 should be updated.
- **B1) Scoreboard, v2 branch as is.** Volunteers are per tournament. Hosts configure roles. There are no applications, email, support or on-site flows (the federation comparison puts v2 at about 20% of #189). Volunteers still register in SM or VM for travel and accommodation, so the "three systems" problem remains. Effort: v2 is ready for review; its migration (`core/0024`) is renumbered at merge time.
- **B2) Scoreboard, full port (federation layer 9).** One system for volunteers. This is the largest effort: 24 VM tables, email queue, support and accommodation. It also needs the federation's `Person` model. Long-term this has the fewest systems. In the short term it delays everything else.
- **C) Keep VM as a separate system.** It stays three systems unless the registration CMS and VM merge on their own.

**Suggested default:** _(proposal, not decided)_ **A, as the working assumption, but only after Q0 is confirmed.** It matches the meeting leaning and the port plan that is already moving. Treat it as a working assumption, not a final answer, until the federation proposal is discussed, because B2 reverses it. In either case, build the scoreboard side so it doesn't care where volunteers come from: an import target keyed by an external person id (Proposed design §4). Then switching from A to B2 later only changes the source. **Don't merge v2's application-side features in the meantime.** Its CSV import, role and assignment models are the parts worth keeping.

**Outcome:** _pending_

### D-AUTH-11-2: How do volunteer records get into the scoreboard?

**Context.** "if we have the volunteers in the CMS, and they have an ID in the back end … then we can just pull the people, and then we can check which of the people have already logged in to the scoreboard. Because we have a volunteer table, which will be, or should be, consistent across tournaments" (1:48:40). The meeting leaned towards starting with an API pull.

**What exists.** Neither candidate CMS has a volunteer or team API today. SM's only machine API is `GET /api/v1/regions/`, with a shared bearer token, on its unmerged branch `feat/junior-regions-api` (`ed7259e1`). In the scoreboard:
- `core/models.py:83`: `User.external_ref` (JSON) can hold a CMS person id. Nothing writes it.
- `rescue/management/commands/import_cms.py:131`: the rescue-CMS import deliberately skips `users`.
- v2 branch `core/csv_import_volunteer.py`: matches on `external_id`, then email, then name, with an `_Ambiguous` sentinel. Upload → preview → confirm.
- The SM team sync (#188) has not been designed yet. The open questions are the same here: which endpoints, how they authenticate, a one-off import or a repeated sync, how renames and withdrawals are handled, and where the credentials live.

**Options.**
- **A) API pull from the CMS, matched by a stable CMS person id.** No re-typing, and re-runs update people. Needs a new endpoint in SM (the regions API shows the pattern: bearer token, read-only), and that endpoint can only exist once volunteers live in SM (D-AUTH-11-1 = A). UI: "Sync volunteers from CMS" on the volunteer page, with the same preview → confirm step as CSV. Effort: M here, M in SM.
- **B) CSV import.** Works today against any source: a VM export, an SM export, or a regional spreadsheet. It's manual, and only as fresh as the last upload. Data model: whatever the import target is (§4). v2's importer already does most of it.
- **C) Self-service volunteer requests** (a planned building block: a public sign-up to referee that a host approves or denies). Good for walk-ins and small regional events: someone scans the QR code, asks, and a host approves. It doesn't scale to hundreds of pre-selected volunteers, and it repeats registration, which is what the meeting wants to avoid.

**Suggested default:** _(proposal, not decided)_ **B first, keyed by the CMS person id. A as soon as the CMS has an endpoint. Keep C for walk-ins and regional events.** This differs from the meeting leaning on purpose. An API pull is the goal, but the endpoint doesn't exist yet. If the CSV path uses the same keys and the same preview → confirm screen, then A later only changes how the file arrives.

**Outcome:** _pending_

### D-AUTH-12-1: How do CMS users sign in to the scoreboard?

**Context.** "the volunteer will have two accounts, right?" (1:49:29). "the CMS can become an SSO provider. I don't see why not … the more we can make it feel like one system for the volunteers" (1:49:46). "people who come in and volunteer their time … should not be faced with … 'have you also registered on our two other systems?'" (1:50:05). "the best case is if you can authenticate against the CMS and then get redirected, or you have the Scoreboard button on your profile" (1:50:35).

**What exists.**
- Scoreboard: passwordless magic link only (`core/views/auth.py:1-8`). `AUTHENTICATION_BACKENDS` is `ModelBackend` + sesame (`rcj_scoreboard/settings.py:104-110`). No OIDC client.
- SM (found while writing this spec): SM is itself an OIDC **client** of RoboCup's Keycloak (`sso.robocup.org`, realm `RoboCup`, provider name "RoboCup Account"), behind `SSO_ENABLED` (`rcj_slot_manager/settings.py:288-335`). It also has email-code login (`ACCOUNT_LOGIN_BY_CODE_ENABLED`, `:267`). Its port plan has volunteers sign up through SM's own allauth signup (decision Q1), not through Keycloak.
- Federation proposal layer 8: every node is an OIDC-style provider for its own users, with blinded discovery. That's a much larger design and it isn't needed for this question.

**Options.**
- **A) The CMS is an OIDC provider and the scoreboard is a client.** SM would need a provider component (it has none today), plus a "Scoreboard" button on the CMS profile. The scoreboard adds an OIDC client and links users by the CMS subject in `User.external_ref`. Effort: M here, M–L in SM.
- **B) Keep the magic link and match by email / CMS id.** No new infrastructure. Both systems are already passwordless (scoreboard magic link, SM email code), so a volunteer never has a second *password*. They type the same email in two places. The import (§4) pre-links the scoreboard user, so their roles are waiting at first sign-in. A "Scoreboard" link on the CMS profile can be a plain link. Effort: S.
- **C) Both.** SSO first, with the magic link as a fallback for teams, guests and regional tournaments that have no CMS account. This is where A or D ends up anyway, because teams and regional events can't depend on the CMS.
- **D) (New, not discussed.) The scoreboard joins RoboCup Keycloak as a second client,** next to SM. Nobody has to build a provider. The same "RoboCup Account" works in both systems. It only helps people who have a Keycloak account, and per the port plan, volunteers would get SM accounts, not Keycloak ones. It depends on Q0-c.

**Suggested default:** _(proposal, not decided)_ **B now, C later.** B removes the "register again" step for the cost of the import that D-AUTH-11-2 needs anyway. Pick the IdP for C (A or D) once Q0-c is answered and SM's volunteer account model is settled. In every option, roles stay in the scoreboard, and SSO only authenticates (the same rule as SM's roadmap: "SSO handles authentication only").

**Outcome:** _pending_

### D-AUTH-02-2: How do volunteer roles relate to the hardcoded permission roles?

**Context.** "in the end it doesn't matter, right? Because we just hardcode some roles, and then you assign the roles to the volunteers, and then the volunteers are automatically added" (1:00:46). "I think we should hardcode the roles, in the sense that when you assign someone a role, that someone then only sees specific stuff" (1:41:42). "the committee members can assign the respective roles, so the volunteers can then do something in the scoreboard" (1:52:35).

**The conflict.** v2 (`1bf9b4b`, `core/models_volunteer.py:35-98` on that branch) makes `VolunteerRole` host-configurable per tournament and per league ("RMZ Judge", "Registration desk"). These are staffing labels, and they grant nothing. The meeting said permission roles are hardcoded. Two planned building blocks already turn an assignment into access:
- **View-only REFEREE membership:** a tournament membership role that grants visibility only. It is created when a referee is linked to an account by a host, joins with the tournament's join code, or has a volunteer request approved. [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`) suggests it as the way non-host participants see a private tournament (D-ACCESS-03-1 = A + guard).
- **Volunteer request:** a public sign-up to referee. Approving it creates the referee, and with it the view-only membership.

**Options.**
- **A) Each volunteer role maps to one fixed permission role.** Volunteer roles stay configurable labels, and each one has a `grants` field pointing at one code-defined permission role from the list in [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`), or none (registration desk, IT). Assigning the volunteer role creates the matching grant (in the role model of [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`): a `LeagueMembership` ADMIN/JUDGE grant for a league or sport, a referee link, or a reviewer grant). Removing it removes only the grants it created. Data model: `VolunteerRole.grants` (choices from code), plus a `source` marker on the grant so a manual grant is never removed by an unassignment. UI: a "Grants access as" select on the role form, and an access column in the volunteer grid. Effort: M, after [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`) and the import target.
- **B) Separate.** Volunteer roles are staffing only. A host or committee member grants access by hand in the users panel (AUTH-03). Simple, but every volunteer is entered twice, which is what 1:00:46 wanted to avoid.
- **C) The volunteer roles are the fixed list.** No configurable labels. "Maze judge", "Line referee" and so on become code. It merges staffing and permissions, but staffing labels vary by event and league (v2 exists because hosts wanted to configure them), so the code list would keep growing.

**Suggested default:** _(proposal, not decided)_ **A.** It keeps both meeting statements true: permissions are hardcoded ([2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`)), and assigning a role to a volunteer grants access. It also keeps v2's configurable labels. It depends on [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`) for the list of grantable roles and their sport scope (D-AUTH-02-1). Who may assign which roles is set in the ACCESS-00 matrix ("Assign roles to volunteers": host and committee, 1:52:43).

**Outcome:** _pending_

## Already decided in the meeting

These are not up for re-discussion in this PR.
- **More than one email per team** (24:53): "we definitely need the possibility to have more than one email, I think." Reason: mail sent only to the mentor didn't reach the team (24:00).
- **The free-text "Members" field can go.** Member data that is needed becomes structured fields (23:49).
- **The portal link keeps working without a login**, whatever is added later (1:24:25).
- **Teams should be imported, not typed in** (23:09): "Normally we wouldn't configure anything manually here, ideally." The import itself is #188; none of the eight specs designs it yet.
- **Permission roles are hardcoded** (1:41:42). The list is owned by [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`).
- **Committee members assign roles to imported volunteers, and that gives them access** (1:52:35–1:52:43; agreed direction, "That sounds good. Perfect.").
- **Goal: volunteers shouldn't be asked to register in more than one system** (1:50:05). This is a goal, not a chosen mechanism.

## Proposed design

This section assumes the suggested defaults. Wherever something depends on a decision, the dependency is marked inline.

### 1. Team contacts (AUTH-09, ready now)

```python
class TeamContact(models.Model):
    class Kind(models.TextChoices):
        MENTOR = "mentor", "Mentor"
        MEMBER = "member", "Team member"
        OTHER = "other", "Other"

    team = models.ForeignKey(Team, on_delete=models.CASCADE, related_name="contacts")
    email = models.EmailField()
    name = models.CharField(max_length=200, blank=True, default="")
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.MEMBER)
    external_ref = models.JSONField(default=dict, blank=True)  # registration-system ids (#188)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [UniqueConstraint(F("team"), Lower("email"), name="core_teamcontact_team_email_ci_uniq")]
```

- **Migration.** Each non-empty `Team.mentor_email` (`core/models.py:363`) becomes a `MENTOR` contact named `mentor_name`. Each line of `members` (`:364`) that contains an email becomes a `MEMBER` contact. Lines without one are kept in a read-only "Legacy members note" for one release and then dropped (suggestion; AUTH-09 allows either). After the data migration, `mentor_name`, `mentor_email` and `members` are removed.
- **Code sites to change (all of them on main):** `core/forms/team.py:37-42` (inline contact rows instead of the three fields), `templates/team/list.html:40-50`, `core/csv_import.py:23-25, 133-155` (still accepts `mentor_name` / `mentor_email`; new optional `contact_emails` column, semicolon-separated), `core/admin.py:191`, `core/mail_views.py:245, 268`.
- **Mail.** Compose gets "Send to: all contacts / mentors only" (default: all). One `OutboundEmail` per recipient (the model already has a single `to_email`, `core/mail_models.py:61`), de-duplicated by email within a send. "Skipped: no contact on file" replaces the mentor-only count.
- **PII.** Contacts are minors' data. They are visible only where `can_see_member_fields` allows (`core/views/team.py:16-23`) and never on public pages, the same as today. `Team` is auditlog-registered (`core/models.py:561-562`). Suggestion: don't register `TeamContact`, following v2's "personal data stays out of the audit trail". Log only "contact added/removed" on the team.
- Contacts are also what a future team import (#188) and the team sign-in (§3) key on.

### 2. Portal link management (AUTH-10 link-only part, ready now)

- **"Regenerate link"** on each Team access row (`templates/rescue/document_teams.html:74-75`), next to "Copy link". POST-only, host-only (`HostRequiredMixin`, the same as the page). First a confirmation step: "The old link stops working at once, including links in emails already sent. Send the team the new link." Then it calls `RescueTeamProfile.regenerate_token()` (`rescue/models.py:78`).
- **Audit.** `RescueTeamProfile` isn't auditlog-registered. Write an explicit `LogEntry` on the team ("portal link regenerated by …"), following `MatchCapabilityTokenRevokeView` (`soccer/views/match_edit.py:390-423`, from #171).
- **Host-facing note** on Team access: "Anyone with this link can act as the team. It works even while the tournament is private." This documents link-only access as the accepted model (AUTH-10 first criterion).
- Optional (suggestion): show "link created/regenerated on <date>". That needs a `token_rotated_at` field on `RescueTeamProfile`.
- RDOC-10's "Open team portal" from the Cabinet and team pages ([2026-10-14-team-facing-features-design.md](2026-10-14-team-facing-features-design.md) (`docs/spec-team-facing-features`)) reuses the same row actions.

### 3. Team sign-in (if D-AUTH-10-1 = B; after §1)

- A signed-in user sees **"My teams"** in the account menu and on the tournament dashboard when their email is a `TeamContact` of any team (case-insensitive match on `User.email`).
- Each entry links to that team's portal. The smallest version is a redirect view `/t/<slug>/my-teams/<team_pk>/`: it checks the contact match and redirects to `team_portal_url()` (`rescue/portal.py:26-40`). `TeamPortalMixin` stays unchanged. Trade-off: someone removed as a contact keeps a link they have already opened, until a host regenerates it (§2).
- A person on several teams, or in several tournaments, gets a list. This is the "team picker" from AUTH-10 and the mapping #206 needs.
- No pre-created account is needed: `core/views/auth.py:48-62` creates the passwordless user on first sign-in.
- Hosts see "Who can sign in" (the contact list) on the team page, and add or remove emails there.
- Soccer teams: this only has a target once D-RDOC-08-1 ([2026-10-14-team-facing-features-design.md](2026-10-14-team-facing-features-design.md) (`docs/spec-team-facing-features`)) gives soccer a portal. Until then "My teams" lists rescue portals only.

### 4. Volunteer import target (AUTH-11; waits on D-AUTH-11-1, D-AUTH-11-2, D-AUTH-02-2)

This is the scoreboard side, built the same whichever system owns volunteers:

```mermaid
flowchart LR
  CMS["Volunteer source<br/>(SM if D-AUTH-11-1 = A;<br/>VM export or regional sheet meanwhile)"]
  IMP["Import: CSV now (D-AUTH-11-2 = B)<br/>API pull later (= A)<br/>preview → confirm"]
  U["User<br/>external_ref.cms_person_id"]
  V["Volunteer (per tournament)<br/>league type from first preferred role"]
  R["Role assignment by committee<br/>(VolunteerRole.grants, D-AUTH-02-2 = A)"]
  M["Role grant (access-roles spec model)<br/>source = volunteer_role"]
  CMS --> IMP --> V
  IMP -- "match: CMS id → email → create" --> U
  V --> R --> M
  U -. "magic link today; SSO later (D-AUTH-12-1)" .- M
```

- **Matching** (from v2's `_Catalog`): CMS person id, then email (case-insensitive), then create. Anything ambiguous goes to the preview for a human. Nothing is overwritten silently. The id is stored on `User.external_ref` (`core/models.py:83`) so it carries across tournaments, and on the per-tournament record (v2's `Volunteer.external_id`).
- **Placement:** each volunteer is placed in a league family from their first preferred role (v2 `with_league_types()`, matching 1:52:02). No access is granted at import.
- **Access:** only when a committee member assigns a volunteer role whose `grants` is set (§5).
- **Re-import** updates people instead of duplicating them (AUTH-11 criterion). People missing from a later import are flagged, not deleted.
- **What the scoreboard doesn't hold (if D-AUTH-11-1 = A):** applications, travel, accommodation, support cases and volunteer email stay in the CMS.
- AUTH-08 touchpoint: referee availability "imported from volunteers" (1:02:06) would arrive on this path as an optional column. The referee form itself is handled elsewhere.

### 5. Role grants from volunteer roles (if D-AUTH-02-2 = A)

- `VolunteerRole.grants`: blank (staffing only) or one permission role from the code list in [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`), optionally with its sport scope (D-AUTH-02-1).
- Assigning the role calls a single helper, the same one that links a referee and creates their view-only `REFEREE` membership (D-ACCESS-03-1 = A + guard), generalised to the grant types of that spec: a `LeagueMembership` grant, a referee link with its view-only membership, or a reviewer grant. It creates the grant with `source="volunteer_role"` unless the user already holds an equal or higher role. Unassigning removes only grants with that source.
- The volunteer list shows each person's resulting access, so a committee member can see what an assignment grants before saving.
- Reviewers: if [2026-10-14-team-facing-features-design.md](2026-10-14-team-facing-features-design.md) (`docs/spec-team-facing-features`) picks D-AUTH-07-2 = C, a "Document reviewer" volunteer role grants the reviewer permission the same way.

### 6. Sign-in (AUTH-12)

- **Now (D-AUTH-12-1 = B):** no change to the login. The import pre-links users, so a volunteer's first magic-link sign-in lands with their roles in place. The CMS profile can carry a plain "Open the scoreboard" link.
- **Later (C):** add an OIDC client (provider per A or D). Link by the IdP subject in `User.external_ref`, with email matching only on first link. Keep the magic link for teams, guests and regional events. Roles always come from the scoreboard.

## Implementation plan

Ordered. "Ready now" items need no decision.

1. **Team contacts** (AUTH-09). **Ready now.** Waits on nothing. Size M: model, data migration, form, CSV, mail recipients, list template.
2. **Regenerate portal link + host note** (AUTH-10 link part, PUB-09). **Ready now.** Waits on nothing. Size S.
3. **Confirm the CMS and record the volunteer direction** (Step 0, AUTH-11 "short design note"). This is a decision record here, not code. Waits on Q0 and D-AUTH-11-1. Size S. If the outcome is A, the federation proposal's layer 9 gets a matching note.
4. **Team sign-in / "My teams"** (AUTH-10 sign-in part; covers part of #206). Waits on D-AUTH-10-1 and item 1. Size S–M.
5. **Volunteer import target, CSV first** (AUTH-11). Waits on D-AUTH-11-1, D-AUTH-11-2 and item 3. Size M–L. Lift v2's `VolunteerRole`, `Volunteer`, preferences, assignments and CSV importer (renumber its migration at merge time). Leave out the application-side features if D-AUTH-11-1 = A.
6. **Role grants from volunteer roles** (AUTH-11 + AUTH-02). Waits on D-AUTH-02-2, the role list in [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`) and item 5. Size M.
7. **API pull from the CMS** (AUTH-11). Waits on D-AUTH-11-2 = A and an endpoint in SM (cross-repo, pattern `feat/junior-regions-api`). Size M.
8. **SSO client** (AUTH-12). Waits on D-AUTH-12-1 = C, Q0-c, and SM's volunteer account model. Size L.

Items 1 and 2 can start today and in parallel. Items 3–8 are the exploration path. The ordering is meant to keep everything the scoreboard builds useful whichever way D-AUTH-11-1 goes.

## Out of scope / handled elsewhere

- **Role list, sport scope, users panel** (AUTH-02, AUTH-03, D-AUTH-02-1, D-ACCESS-00-*): [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`). D-AUTH-02-2 here depends on it.
- **Reviewers from volunteers** (AUTH-07, D-AUTH-07-2), **surveys/cabinet for soccer teams** (D-RDOC-08-1), **cabinet → portal link** (RDOC-10): [2026-10-14-team-facing-features-design.md](2026-10-14-team-facing-features-design.md) (`docs/spec-team-facing-features`).
- **Portal mockup, public team page, "Your schedule" card** (PUB-06, D-PUB-06-1): [2026-10-14-public-tournament-site-design.md](2026-10-14-public-tournament-site-design.md) (`docs/spec-public-site`).
- **Team origin by region** (SETUP-10) and **region sync** (#222/#223): [2026-10-14-tournament-setup-league-catalog-design.md](2026-10-14-tournament-setup-league-catalog-design.md) (`docs/spec-setup-catalog`). **Team import from the registration system** (#188) is not designed in any of these specs; it would write into the `TeamContact` rows from §1.
- **Referee form cleanup** (AUTH-08: seniority, PII note, availability step): [2026-10-14-soccer-dropouts-manual-scheduling-design.md](2026-10-14-soccer-dropouts-manual-scheduling-design.md) (`docs/spec-soccer-swiss-dropouts`). The only link to this spec is availability arriving with the volunteer import (§4).
- **Field-tablet scoring accounts** (AUTH-05, D-AUTH-05-1) and rescue run assignments (RES-01): [2026-10-14-access-matrix-roles-design.md](2026-10-14-access-matrix-roles-design.md) (`docs/spec-access-roles`). The rescue judge screen (RES-02): [2026-10-14-rescue-competition-model-design.md](2026-10-14-rescue-competition-model-design.md) (`docs/spec-rescue-competition-model`).
- **Federation** (nodes, hub, blinded discovery, team identities): `docs/federation-proposal`. This spec reads it but doesn't decide it.
- Existing GitHub items: #188 (slot-manager integration), #189 (volunteer manager thoughts), #190 (central competition system), #206 (mentor view across teams), #171 (token revocation precedent), #219 (rescue CMS port, merged). SM-side: #115 (RoboCup SSO), #918 / PR #919 (open signup in SM, a prerequisite for the port plan's volunteer signup).
- Branches referenced: `origin/feat/volunteer-manager-v2` (`1bf9b4b`, `9d5133c`), `docs/federation-proposal`, and SM's `origin/dbscoach/volunteer-manager-port-plan`.
