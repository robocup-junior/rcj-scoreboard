# App footer — design

**Date:** 2026-06-21
**Status:** Approved for planning

## Problem

The app shell (`templates/base.html`) has a topbar, sidebar, and main
content area but no footer. The deployed-commit hash — the only
build-identity signal in the UI — currently lives as a `.commit-badge`
pill in the **topbar** (`base.html:42-48`), despite the commit that
added it (`baf53c1`) being titled "show the deployed commit in the app
footer". There is no footer to hold it, and no external links (GitHub,
RoboCup Junior) anywhere in the UI.

This change adds a real footer, moves the commit hash into it, and adds
two outbound links.

## Goals

- Add a full-width footer to the app shell, visible on every page for
  both authenticated and anonymous users.
- Move the deployed-commit hash out of the topbar into the footer.
- Add two outbound links: the source repository and the RoboCup Junior
  website.

## Non-goals

- No help/docs link (no docs site exists yet).
- No command-palette, search, or other topbar changes beyond removing
  the commit badge.
- No new context-processor data: the footer reuses the existing
  `deployed_commit_short` / `deployed_commit_full` keys from
  `core.context_processors.deployment_metadata`.

## Design

### Grid integration (`static/css/rcj-theme.css`)

The shell is a CSS grid:

```css
.app {
  display: grid;
  grid-template-columns: 232px 1fr;
  grid-template-rows: 48px 1fr;   /* topbar | body */
  min-height: 100vh;
}
```

Add a third, auto-sized row for the footer:

```css
grid-template-rows: 48px 1fr auto;   /* topbar | body | footer */
```

The footer is a grid child spanning all columns:

```css
.site-footer {
  grid-column: 1 / -1;
  grid-row: 3;
}
```

Because the body row is `1fr` under `min-height: 100vh`, the footer
behaves as a sticky footer: it sits at the bottom of the viewport on
short pages and below the content on long ones. The existing
`.app.nosidebar` (anonymous) and `@media (max-width: 760px)` rules
collapse the grid to a single `1fr` column; `grid-column: 1 / -1`
spans whatever columns exist, so the footer needs no per-variant
override.

### Markup (`templates/base.html`)

Add a `<footer>` as a sibling after `</main>`, inside `.app`:

```html
<footer class="site-footer">
  <nav class="site-footer-links" aria-label="Site links">
    <a href="https://github.com/robocup-junior/rcj-scoreboard"
       target="_blank" rel="noopener">Source</a>
    <a href="https://junior.robocup.org"
       target="_blank" rel="noopener">RoboCup Junior</a>
  </nav>
  {% if deployed_commit_short %}
    <a class="site-footer-commit mono"
       href="https://github.com/robocup-junior/rcj-scoreboard/commit/{{ deployed_commit_full }}"
       target="_blank" rel="noopener"
       title="Deployed commit {{ deployed_commit_full }}">{{ deployed_commit_short }}</a>
  {% endif %}
</footer>
```

The commit reads as the **bare 7-char hash** (e.g. `a1b2c3d`), a mono
link to the GitHub commit. The `{% if deployed_commit_short %}` guard
hides only the commit link when no SHA resolves (dev checkout with no
git binary); the links group always renders.

Remove the `.commit-badge` block from the topbar (`base.html:42-48`).

### Styling (`static/css/rcj-theme.css`)

- New `.site-footer`: top border `1px solid var(--line)`, background
  `var(--surface)`, small (`12px`) muted text, horizontal padding
  matching the topbar (`0 14px`), flex row with
  `justify-content: space-between` and `align-items: center`, a
  comfortable min-height (~40px).
- `.site-footer-links`: flex row, `gap` for spacing; links default to
  `var(--mute)`, no underline, `var(--accent)` on hover — mirroring the
  retired badge's hover treatment.
- `.site-footer-commit`: mono, `var(--mute)`, `var(--accent)` on hover.
- On narrow screens the footer wraps (`flex-wrap: wrap`) rather than
  hiding the hash; the old `@media (max-width: 720px)` rule that hid
  `.topbar .commit-badge` is removed.
- Delete the `.commit-badge` rules (`rcj-theme.css:248-261`) — the
  badge no longer exists anywhere.

## Edge cases

- **No resolved commit:** links render, commit link is omitted.
- **Anonymous user:** footer renders full-width across the single
  column (no sidebar).
- **Mobile (<760px):** footer wraps; both links and hash stay visible.

## Testing

- Extend the existing `deployment_metadata` context-processor test to
  confirm the keys still drive footer rendering.
- Add a `base.html` render test asserting:
  - both footer links (`Source`, `RoboCup Junior`) are present;
  - the commit link appears when `deployed_commit_short` is in context
    and is absent when it is not;
  - the topbar no longer contains a `.commit-badge`.

## Files affected

- `templates/base.html` — add footer, remove topbar commit badge.
- `static/css/rcj-theme.css` — add footer row + `.site-footer*` rules,
  remove `.commit-badge` rules.
- Test module covering the context processor / base template.
