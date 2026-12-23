# Contributing to rcj-scoreboard

Thanks for helping. This file covers how a change gets from your fork into `main`.

## Pick something to work on

Look for unassigned issues (`gh issue list --search "no:assignee"`). Comment on the
issue to say you are taking it, so nobody else starts the same work; a maintainer will
assign it to you. For anything larger than a small fix, agree on the approach in the
issue first.

## Make the change

Fork the repository, create a branch, and follow the setup in the
[README](README.md). Before writing code, read:

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): where code lives;
- [docs/DESIGN.md](docs/DESIGN.md): the UI conventions, including filters and tables;
- [AGENTS.md](AGENTS.md): the rules for migrations, tests and pull requests. They apply to
  people as much as to coding agents, except § Text that agents post to GitHub or
  Prehistoriq.

Commit messages follow [Conventional Commits](https://www.conventionalcommits.org/)
(`feat:`, `fix:`, `chore:`, …).

## Run the checks yourself

CI does not run on pull requests. The full suite runs once a night on `main`, after a
change has already been merged and deployed, so the checks on your pull request are the
ones you run. Run what the nightly CI (`.github/workflows/ci.yml`) would run, on your branch:

```sh
uv run ruff check .
uv run ruff format --check .
uv run python scripts/check_file_size.py
uv run python manage.py makemigrations --check --dry-run
uv run pytest
```

If you changed routes, permissions, navigation, user-facing wording or migrations, also
run the sweeps (`uv run pytest -m sweep`; the tier also holds many tests of ordinary features
whose lines the default run covers, so it is the wider net). If you changed a page's JavaScript or layout,
run the browser tests (`scripts/browser-tests.sh`, see the README).

The nightly run warns when a suite outgrows its time budget; [docs/TESTING.md](docs/TESTING.md)
says what to do then. You do not need to time your own runs.

## Record your check run on Prehistoriq

We expect every pull request to show its check run on
[Prehistoriq](https://prehistoriq.com), so reviewers can see what ran and what passed
without running it again. Prehistoriq shows a pull request at the same path as GitHub:
`https://prehistoriq.com/robocup-junior/rcj-scoreboard/pull/<number>`.

1. Install `p9q` and run its setup, which signs you in with GitHub and installs hooks
   into your coding agent (Claude Code, Codex, OMP, Pi, OpenCode or Cursor):

   ```sh
   curl -fsSL https://prehistoriq.com/install | sh
   ```

   See the [Quick Start](https://prehistoriq.com/docs/quickstart/) for details.
2. Open your pull request, then, on its branch, ask your agent to run the skill mapped to
   the **Proof** stone (setup recommends `/proof`) and to include the commands above. The
   agent saves the result on your pull request.
3. After you push more commits, run it again, so the Proof stone matches the code that
   will be merged.

If you do not use Prehistoriq, comment on the pull request which checks you ran and the
commit they ran on, and post a new comment after you push more commits.

## Review and merge

Every pull request needs one approving review. Only the `rcj-scoreboard-maintainers`
team can merge into `main`, and every merge redeploys production right away, so
reviewers look at the Proof stone before approving.

## Security issues

Do not open a public issue for a vulnerability; see [SECURITY.md](SECURITY.md).

## License

By contributing, you agree that your contributions are licensed under the
[Apache License 2.0](LICENSE).
