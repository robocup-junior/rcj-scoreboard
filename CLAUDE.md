# rcj-scoreboard

## Issues and PRs

- Claim an issue before writing any code for it: assign it to the logged-in GitHub user (`gh issue edit N --add-assignee @me`), so it's obvious who took what.
- When picking what to work on, look at unassigned issues first (`gh issue list --search "no:assignee"`). Leave issues assigned to someone else alone, unless you were told to take that issue; then add yourself as well.
- When you open a PR (draft or not), link every issue it covers with `Closes #N` (fully done) or `Refs #N` (partly done). Mention issues you are not working on without a keyword (`see #N`), or they get assigned to you too.
- `.github/workflows/assign-linked-issues.yml` assigns linked issues to the PR's author when a PR is opened, reopened, marked ready, edited or pushed to, as a safety net. A link added only in the PR sidebar is picked up on the next push or edit.
