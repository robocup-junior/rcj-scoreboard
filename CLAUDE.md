# rcj-scoreboard

## Issues and PRs

- Whoever works on an issue is assigned to it. When you open a PR (draft or not), link every issue it covers with `Closes #N` (fully done) or `Refs #N` (partly done), and make sure those issues are assigned to the PR's author. Mention issues you are not working on without a keyword (`see #N`), or they get assigned too.
- `.github/workflows/assign-linked-issues.yml` does this automatically when a PR is opened, reopened, marked ready, edited or pushed to. A link added only in the PR sidebar is picked up on the next push or edit. When you work on issues without opening a PR yet, assign them yourself (`gh issue edit N --add-assignee @me`).
