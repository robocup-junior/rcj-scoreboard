# RCJ Scoreboard — Design language

> Linear Light · RoboCup palette (cms.robocup.org).
> Source-of-truth mockups: [`docs/redesign-mockups/v3/linear-light/`](redesign-mockups/v3/linear-light/).
> All tokens and primitives live in `static/css/rcj-theme.css` and the parts linked after it
> (`rcj-elements.css`, `rcj-pages.css`, `rcj-map-editors.css`, `rcj-components.css`).

This document is the reference that keeps the UI coherent as new pages
are added or existing ones rewritten. When you're not sure which
primitive to reach for, check the **"when to use"** rows below before
inventing anything.

---

## 1. Tokens

| Token              | Value          | Role                                           |
|--------------------|----------------|------------------------------------------------|
| `--bg`             | `#f8f5f1`      | Page background (warm off-white)               |
| `--surface`        | `#ffffff`      | Panels, rows, cards                            |
| `--surface-2`      | `#f0ebe7`      | Hover tint, alt rows, subtle fills             |
| `--line`           | `#e8e2dc`      | Hairline border (default)                      |
| `--line-2`         | `#d4cdd2`      | Stronger border (emphasis, kbd, form)          |
| `--ink`            | `#2c1a10`      | Primary text (warm near-black)                 |
| `--ink-2`          | `#5c5250`      | Secondary text                                 |
| `--mute`           | `#9b9290`      | Tertiary / label text                          |
| `--dim`            | `#b8b0ac`      | Placeholder, disabled                          |
| `--brand-orange`   | `#f26223`      | **RoboCup orange** for the brand mark and avatar |
| `--accent`         | `#b54213`      | Links and primary actions                      |
| `--accent-h`       | `#a53b0e`      | Primary hover and active states                |
| `--accent-soft`    | `#fdf2f0`      | Accent tint for pills/rows                     |
| `--emphasis`       | `#4d0b18`      | **RoboCup burgundy** — danger, strong emphasis |
| `--emphasis-soft`  | `#f5e8e8`      | Emphasis tint                                  |
| `--ok / --ok-soft` | `#15803d / #e7f4ea` | Success / active state                    |
| `--warn / --warn-soft` | `#8a5a00 / #fbefd2` | Warning / team list locked state                |
| `--danger / --danger-soft` | `#4d0b18 / #f5e8e8` | Error / withdrawn / destroy      |

**Typography.** `Inter` for UI, `Geist Mono` for identifiers, numbers,
keyboard hints, file paths. Base size 13.5 px, line-height 1.5.

---

## 2. App shell

`templates/base.html` owns the shell. All pages inherit it. Do not
roll your own layout.

```
.app                 ← grid-template-columns: 232px 1fr
  .topbar            ← grid-column: 1/-1, 48px tall, sticky top
    .brand           ← R mark + "rcj" + "/scoreboard"
    .crumbs          ← {% block topbar_crumbs %}{% endblock %}
    .kbar            ← match-code jump form (staff, tournament pages)
    .avatar + logout
  .sidebar           ← authenticated users only, scroll-y, sticky
    {% include "_sidebar.html" %}
  .main              ← content area
    .messages-wrap   ← Django messages
    {% block content %}{% endblock %}
```

- **Signed-out users:** shell renders with `.app.nosidebar` (single
  column); the sidebar is hidden.
- **Mobile (≤760 px):** sidebar is hidden; single-column layout. No
  hamburger yet — tracked for future work.

### Blocks base.html exposes

| Block              | Purpose                                                    |
|--------------------|------------------------------------------------------------|
| `title`            | `<title>` contents                                         |
| `topbar_crumbs`    | Breadcrumbs inside the topbar (Geist Mono). Use `<a>`s + `<span class="sep">/</span>` + `<span class="cur">…</span>` |
| `topbar_extra`     | Custom topbar element before the ⌘K bar (rare)              |
| `content`          | Main body                                                  |

### `_base_tournament.html` (for tournament-scoped pages)

Extends base, auto-populates `topbar_crumbs` with `Home / Tournament`,
and wraps content in a `.main-head` + `.page` frame. Sub-templates
should fill:

| Block                       | Purpose                                      |
|-----------------------------|----------------------------------------------|
| `topbar_crumbs_extra`       | Trailing crumbs after the tournament name    |
| `tournament_heading`        | Inner `<h1>` text (may contain `.lg-code`)   |
| `tournament_actions`        | Button row aligned right in `.main-head`     |
| `tournament_content`        | Page body (inside `.page`)                   |

---

## 3. Primitives

### `.main-head`
Header block at the top of main. Grid of eyebrow + h1 + sub + actions.

```html
<div class="main-head">
  <div>
    <div class="eyebrow">league · order 1</div>
    <h1><span class="lg-code">IR</span> Infrared</h1>
    <div class="sub">24 teams · 3 stages</div>
  </div>
  <div class="main-head-actions">
    <a class="btn">Edit</a>
    <a class="btn btn-outline-danger">Delete</a>
  </div>
</div>
```

### `.meta-row`
Row of contextual buttons and summary pills between the main-head and
the first panel. Uses `<span style="flex:1"></span>` to push trailing
metadata to the right.

### `.panel`
Bordered, rounded container for grouped content. Replaces Bootstrap
`.card` in new pages.

```html
<div class="panel">
  <div class="panel-head">
    <div class="panel-title">
      Leagues <span class="muted">· 3</span>
    </div>
    <a class="btn btn-sm btn-primary">+ New league</a>
  </div>
  <!-- direct child: a .table, a dl.kv, .leagues-list, or .panel-body -->
</div>
```

Empty states inside panels: `<div class="panel-empty">…</div>`.

### `.start-grid`
A responsive row of equal-height `.panel`s, each a short explanation plus
one call to action pinned to the bottom. Used for the landing page's
"what do you want to do?" choices; not a general card grid.

```html
<div class="start-grid">
  <section class="panel">
    <div class="panel-head"><div class="panel-title">Organize a tournament</div></div>
    <div class="panel-body">
      <p>Set up leagues, fields, referees and the schedule.</p>
      <a class="btn btn-primary" href="…">Create tournament</a>
    </div>
  </section>
</div>
```

### `dl.kv` (key-value grid)
Property lists on detail pages. Use for tournament/league/stage meta.

```html
<dl class="kv">
  <dt>Region</dt><dd>Central Europe</dd>
  <dt>Dates</dt><dd class="mono">2026-05-22 → 2026-05-24</dd>
  <dt>Visibility</dt><dd><span class="pill ok">public</span></dd>
</dl>
```

### `.pill`
Small status tag. Variants: `.ok .accent .mute .warn .danger`.

| State        | Pill                             |
|--------------|----------------------------------|
| active, public, complete, ok | `<span class="pill ok">…</span>` |
| open, current | `<span class="pill accent">…</span>` |
| draft, neutral, private, archived, disabled | `<span class="pill mute">…</span>` |
| team list locked, warning | `<span class="pill warn">team list locked</span>` |
| withdrawn, danger, error | `<span class="pill danger">…</span>` |

**Never invent a new color for a status — map to one of these.**

The publish state of a match or calendar item is always `{% publish_pill state %}` (`{% load ui %}`;
`state` is the item's `publish_state`, optional `title=` a tooltip): "Not published" (mute),
"Published" (ok) or "Published, changed since" (warn). Never write these words or their pill by hand.
A script that needs the words reads them from `{% publish_words %}` (a JSON script `#publish-words`
keyed `draft`, `published`, `changed`), as the calendar does.

### `.lg-code`
League abbreviation chip. Bigger than a pill; used beside league
names on headings.

```html
<span class="lg-code">IR</span>
```

### `.kbd`
Keyboard hint. Use inside buttons (`<span class="kbd">N</span>`) or
between text in a `.kb-hint` row.

### `.chip`
Filter chip (on/off). Dashed border off, solid-on when active
(`.chip.on`). Used on toolbars.

### `.info-tip`
An "i" button that opens a short explanation in a popover, for help too long to sit under a
field: `<details class="info-tip"><summary aria-label="About …" title="About …">i</summary>
<div class="info-tip-body">…</div></details>`. Put it in a card's `{% card_actions %}`.

### `.role-mark`
The amber "!" after the name of a volunteer who does not meet what one of their roles asks for,
with the reason in a bubble on hover, focus or tap (`js/role_mark.js`). Write
`{% load role_marks %}{% role_mark who %}` after the name, with a person, a referee or a user; it
draws nothing for a viewer who may not see the reason. Use it wherever a page shows a volunteer's
name to staff. In a calendar card it stands before the name, so a narrow card does not cut it off.

### `.side-item` / `.side-section` / `.side-sep`
Sidebar primitives. Already baked into `_sidebar.html` — extend that
partial rather than reaching for these directly.
A signed-in user can star a tournament link, league, stage or setup wizard
to put it in **Pinned**, above Quick access (#286). Show the star on hover,
keyboard focus and touch screens. A filled star removes the pin. Pins follow
the account within one tournament, in the order chosen. Build the shortcuts
from the current sidebar so a change of role also changes what is available.
Archived tournaments show existing pins read-only.

The tournament sidebar has three main sections, in this order (#284).

1. **Quick access** puts Dashboard, Enter results for soccer and the caller's
   own assignments and application first. Calendar and Messages (D-NAV-02-1)
   follow so an organizer can check the schedule and contact teams during play.
2. **Leagues** holds the sport tree, including each sport's tools.
3. **Tournament management** holds the setup wizard, Choose leagues (hosts
   choose, reorder, edit and delete leagues there, #261), settings, the team list,
   the referee roster, People, Activity and the tournament-wide tools.
   The folded header shows pending applications.

All three sections start open, including on tournament days. Each uses the
sport tree's fold controls and remembers the choice in the browser. The
current page opens its section and any enclosing group. Omit sections with
no links for the caller.

The People and Messages groups fold like the sport groups below
(`.side-fold`, a `.side-toggle` beside the parent link, `data-nav-node`,
`data-nav-current`); folded People shows the applications badge on its row.

### Sports: sidebar tree and overview page
`core/sports.py` holds one entry per sport: its overview URL and the tools
every league of the sport shares (Rescue: Fields, Inspection, Interviews,
Ranking, Documents, Cabinet, People; OnStage: Teams, Schedule, Fields & rooms,
People, Documents, Cabinet; Soccer: Enter results, Schedule, Referees, Modules,
Ranking, Inspection, Interviews, Documents, Cabinet, People), each gated on one
`Cap`. Inspection, Interviews, Documents and Cabinet are one page for every sport,
opened with `?sport=`. The sidebar, the overview page and the league page's squares
read it, so a new sport-wide page is one `Tool(...)` line, not template edits:

- **Sidebar** (`_sidebar.html`): one `.side-group` per sport the tournament
  has, its tools as a `.side-tools` row, then one `.side-league` per league
  with its stages. Each `.side-toggle` is a `<button aria-expanded>`;
  `static/js/nav.js` remembers folds in `localStorage`, and the branch holding
  the current page (`data-nav-current`) always starts open. The groups drag by
  their `⋮⋮` grip (`reorder.js`, items keyed by `data-key`); the order is
  saved on the user (`User.nav_sport_order`, `core:sport_order`), so it
  follows them to every tournament and device. A tournament without some
  sport leaves that sport's slot alone (`core.sports.reorder_sports`).
- **Overview page** (`core.views.sport.SportOverviewView`,
  `templates/sport/overview.html`): the same view for `rescue:landing`,
  `onstage:landing` and `soccer:landing`. Tool cards (`.card-link-grid`), then one `.sport-league`
  row per league with its stage pills.

A sport's People tool is the People list fixed to that league type
(`RescuePeopleListView`, `OnStagePeopleListView`, `SoccerPeopleListView`), open to organizers and to holders of
`volunteers.manage` in that sport (its committee). It shows and saves only that
sport's and the general roles; the person keeps the rest.

**Topbar trail** (`core/web/crumbs.py`, `templates/_crumbs.html`): built the same way,
so it always matches the sidebar: `Home / <tournament> / <Sport> / <tool> /
<league> / <stage>`, each part only where the page sits in it; pages outside a
sport show their section (`Mail`, `Teams`, …). A template's
`topbar_crumbs_extra` adds only what lies below that (`Runs`, `Edit`, a map
name); never repeat the sport, tool, league or stage there. The topbar's
Enter results button and match jump box are soccer-only and stay off rescue
pages.

---

## Page layout components

One page shape for a section with several views: **page header, tab bar, filter bar, cards**. Documents and the Cabinet use it; **other sections should migrate to these components** instead of hand-writing `.panel` cards, tab bars or collapsibles. The tags live in `core/templatetags/ui.py` (`{% load ui %}`), the markup in `templates/components/`, the CSS in the "Components" section of `static/css/rcj-components.css`.

**Page header.** `_base_tournament.html` draws the eyebrow and the `<h1>`. A page with tabs uses the *area* as its heading (`{% block tournament_heading %}Documents{% endblock %}`) on every tab, and names the tab in the browser title (`{% block page_title %}Status · Documents · {% endblock %}`); the tab bar shows where you are. A page below a tab (an editor) uses the item's name.

### `{% page_tabs %}`

```django
{% load ui %}
{% page_tabs tabs label="Documents" %}                  {# mode="pages" (default) #}
{% page_tabs editor_tabs label="Template editor" mode="panels" %}
```

- `mode="pages"`: every tab is a page; `tab_swap.js` swaps the page in place (the base template needs `data-swap-root`, `_base_tournament.html` has it).
- `mode="panels"`: every tab shows one panel of the same page (`editor_tabs.js`, which reads `data-tab`).
- `tabs` are items `{key, label, url, active}`. Build them from a `(key, label, url_name)` list with `core.web.ui.tab_items`:

```python
# documents/nav.py: the section declares its tabs once (an excerpt: the real tuple has six)
DOCUMENTS_TABS = (("items", "Documents", "documents:hub"), ("submissions", "Status", "documents:submissions"))
# the view
ctx["tabs"] = tab_items(request, DOCUMENTS_TABS, active_key, keep=("sport",), slug=tournament.slug)
```

  `keep` names the GET parameters carried to every tab; the remaining keyword arguments are the URL kwargs. Items for URLs you build yourself: `core.web.ui.tab_list(active, [(key, label, url), …])`.

### Filter bar

`templates/_saved_filter_bar.html` is the filter bar (saved per user, applies live, chips, count). Pass `controls` (a template of `<div><label for=…>…</label><control></div>` cells) and `live=1`. A control that is not a `<label>`able input (the League pick list, `_league_filter.html`) takes `<span class="fbar-label">`, which looks the same as the labels and is as tall as the other controls.

### `{% card %}`

```django
{% card title="Hand-ins" count=rows|length flush=True %}
  {% card_actions %}<button class="btn btn-sm btn-outline-secondary">Message the selected teams</button>{% endcard_actions %}
  <p class="card-intro">One row per team and document. Tick teams to message them.</p>
  {% if rows %}<table class="table table-sm">…</table>{% else %}{% card_empty "No rows match these filters." %}{% endif %}
{% endcard %}

{% card title=league.abbrev subtitle=league.name collapsible=True collapsed=row.done %}
  {% card_pills %}<span class="pill ok">Set up</span>{% endcard_pills %}
  …the league's rows…
{% endcard %}
```

| Argument | Meaning |
|---|---|
| `title`, `subtitle`, `count` | Head: title, a muted second text, `· count` |
| `id` | `id` of the card; its title gets `{id}-title` (`aria-labelledby`) |
| `collapsible`, `collapsed` | A `<details>` with the chevron; open unless `collapsed` |
| `remember` | With `collapsible` and an `id`: the user's open/collapsed choice is kept in `localStorage` per page path, `?sport=` and card `id` (`static/js/cards_remember.js`, loaded by the base template, re-applied after a `tab_swap` swap). Untouched cards keep the server's `collapsed`; give each card a stable `id` (a league's pk, not its position) |
| `flush` | No body padding: for a table or `.card-intro` that runs edge to edge |
| `muted` | A quiet card (a one-line summary such as the leagues without a ranking) |
| `heading` | `2`, `3` or `4`: the title is that heading (`<h2 class="panel-title">`) instead of a `<div>`; give every card a page lists a heading, so the page has an outline |

- `{% card_pills %}` (status pills next to the title) and `{% card_actions %}` (buttons at the right of the head) may sit anywhere in the body, also inside `{% if %}`. On a collapsible card the actions show in a bar under the head while it is open, so a button never sits in the clickable summary.
- `{% card_empty "text" %}` is the empty state inside a card; a variable is escaped like anywhere else.
- A form that must submit controls from inside the card header or from table cells: put an empty `<form id="x">` in the body and point the controls at it with `form="x"` (Status does this), so the cards stay direct children of `.page`.
- Do not nest a `{% card %}` in another.

### Template library tab (documents Templates, inspection Checklists, interview Templates, Rescue rule sets)

A tab that lists a tournament's own copies of a site library, with the library under them. Rescue rule sets (`rescue/rules/views.py`, `templates/rescue/stage_rules.html`, `_rule_set_list.html`) are not a tab of the sport: the list is part of a run stage's Rules page, one page with three cards and no tabs ("In use", "From this tournament", "From the library"), narrowed to the stage's league, so it has no filter bar. Its New card and "Copy to tournament" make a rule set for that league and return to the stage. The site page ("Rescue rule sets" under Settings) adds a "Library tools" card with "Load the bundled rule sets", and each library row has Edit and **Copy** (the shared `LibraryCopyView`, see below: a new library row "Copy of <name>" with the same rules, linked to no tournament copy and independent of the original; it is never the bundled row, because the bundled file and the stage defaults are matched by name, so loading the bundled rule sets leaves a copy alone and no stage starts with it). Its editor is the graph canvas (see Graph canvas below); Save, Cancel and the unsaved-changes note work as on the other editors. Implementations: Documents → Templates (`documents/type_views.py`, `templates/documents/types.html`, `_type_list.html`, `_type_filter_controls.html`), Inspection → Checklists (`inspection/checklist_views.py`, `templates/inspection/checklists.html`, `_checklist_list.html`, `_checklist_filter_controls.html`) and Interviews → Templates (`interviews/editor_views.py`, `templates/interviews/templates.html`; its filter bar has only the League pick list). Top to bottom: The **Scoring graphs** library (`documents/graphs/views.py`, `templates/documents/scoring_graphs.html`) is a site page under Settings: New, Load the bundled graphs, Edit, Copy and Delete (always allowed: a league's graph keeps its content and loses only Update from library). A league's own graph is a **Scoring graph** tab of its sport's Ranking page (`documents/graphs/tab.py`): it is made from the library graph of the league's kind when the league is created, and its "Update from library" and "Start from" copy a library graph in again. The same applies to the site Rescue rule sets: Delete is always allowed there too.

1. **New card** (`{% card title="New template" %}`): one inline form, Name + For (the sport) + a button. No "Create" menu in the page header.
2. **Saved filter bar**: the League pick list (`_league_filter.html`) and a Name search (`q`); `?sport=` rides along as a `carry` parameter.
3. **Tournament card** ("This tournament's templates", count, flush table): name with "(copy of X)", the item facts, "Used by", and the row actions Edit, Update from library (copies only), Copy and Delete. On Documents, Delete is disabled with the reason beside it while something uses the row. On Checklists, Delete of a checklist that leagues use opens a red box in a row directly under it (`_checklist_delete.html`): it names the leagues and their inspection points and asks what they switch to, "No inspections" or another checklist of the same sport, in a choose-one pick list. A `data-confirm` dialog guards the rest.
4. **Library card**: the site library rows (narrowed to the page's sport) with "Copy to tournament", or "Copied · Open the copy" once copied, and "Edit original" for site admins. Its intro says that nothing changes by itself: editing the library never changes a copy, and "Update from library" pulls the new version in.

The **site library page** (`documents:types`, `inspection:library`, site admins only, no tournament) has the same shape with a "Library tools" card (new template, load the bundled templates) instead of the New card, a Name + For/Sport select in the filter bar, and one "Site library" card. Both pages share one list template for the two modes (`type_scope` is the tournament, or None on the site page). Each site row has Edit, **Copy** and Delete (a `data-confirm` dialog; no point or recorded inspection belongs to a library row, so it is never disabled: tournament copies stay as they are and only lose their "Update from library", their source being cleared, and are not re-linked if the template is loaded again; a rulebook category resolves to its bundled row, so deleting it makes the next league of that category rebuild it from the bundle (see below)): Copy is a plain POST (`core/web/library_copy.py`, `LibraryCopyView`; the row button is `templates/_library_copy_form.html`, one include with the route and the row's pk) that makes a new library row "Copy of <name>" ("Copy of <name> (2)" when taken) with every item, photo slot, rubric and setting, linked to no tournament copy, and opens its editor. It is harmless, so no confirm dialog. A checklist copy has no rulebook category (`template_key` is empty), so it can never become what a category resolves to (`library_row`: the oldest library row with the key, in practice the bundled template); a league needing a category with no row loads only that category's missing bundled templates (`load_missing`: a hand-made row of the same name and no category is taken over, its own items kept), never overwriting an edited row, and the checks an inspection without a checklist is read against come from the bundled file while the category has no row. A new library adds a `copy_in_library(row)` to its own module, a three-line `LibraryCopyView` subclass and the include.

**The editor under a row** (`documents/editor.html`, `inspection/_checklist_editor.html`, `static/js/checklist_editor.js`): one `<form>` with a "General" card (name, sport, the "Update from library" dialog, the "used by / recorded inspections keep the old version" note as card intro; the inspection editor adds a "Photos" part: a Team photo box and a list of robot photo rows, label + required, with the same Add / ↑ ↓ / Remove behaviour as items) and an "Items" card whose rows are edited in place, a Django formset with DELETE and a hidden position. "Add item" appends a blank row in the browser, ↑ ↓ move rows and Remove hides the row at once; nothing reaches the server until the single bar at the bottom: `Save` (`btn-primary`) and `Cancel` (`btn-outline-secondary`, back to the list, keeping `?sport=`). Errors show on the row and keep every input. No header action and no per-row Save.

### Judge pages (Rescue)

The Start, Scoring and Review pages (`templates/rescue/judge/`, `static/css/rescue-judge.css`) are for a tablet in a hall: 16 px text, 48 px targets, 56 px for the main controls (steppers, Yes/No, Start clock, End of run), filled orange `#c24814` (5.0:1 with white). Never colour alone: a round dot shows a tick or a cross. The header has a **sync pill** (`Saved · 14:32:07` or `Not saved yet · retrying`, a live region): every tap is an event sent to the server within a second and kept in the browser's `sessionStorage`. The Judge screen designer draws its preview with the same renderer in design mode: editable regions outlined with accent dashes and a tag, fixed regions with grey dots. On a tablet the Review page's scoring part is one screen with no scrolling and ends in **Next: sign →**; signing (both signatures, the team's answer, Submit) is a section under the fold, never a tile. A list that holds more than its tile gets tighter rows and then scrolls inside itself, never the page above the fold; the designer measures the Review arrangement against each of the stage's maps (a Must fix when a bigger tile would hold it, a Note when none would). The designer's Undo, Redo, Map picker (the stage's maps: the preview and Try it draw on the one picked), status and Save sit in one toolbar under its tabs, as in the map builders; its Flow tab is the rule graph editor (palette, ports, wires, selection, pan and zoom behave as there). A device frame, in the preview and in Try it, is one size per device and page whatever the page shows: tiles keep their grid cells, and what a banner pushes down scrolls inside the frame. The sizes of rows, cards and screens are the server's (`rescue/judge/review_fit.py`), handed to the stylesheet as `--rj-*` custom properties.

### Element types (Rescue)

The element library has the shape of the template library: a site page ("Element types" under Settings: Library tools with New, Load the bundled types; a table filtered by league and group, with Edit, Copy and Delete) and, per Line or Maze stage, the Element types tab of its map builder (next to Map; laid out like the site page: New type, the Group filter, "This stage's types" with Edit, Update from library, Copy and Delete and the pills "changed here" and "library has a newer version", "From the library" with "Update from the site library" and its plan sentence and the groups with "Copy into this stage", "Built in" listing the floor change, read only). Saving a type, or updating it from the library, puts it into the stage's maps that have no judged run, with no confirm step: elements move to a free edge or corner when the placement changes, and a value the type no longer takes becomes the first option or default, which the Checks card names until the organizer keeps or changes it. A map is a Draft again when elements moved, a value was reset or a placed type changed in more than name, group, colour or icon; a builder page opened before the save still saves and takes the new types unless stored elements changed, the map became a Draft or it had changed that type itself. A type form saved over a newer save is refused. Each stage has its own types: a new Rescue stage gets a copy of every library group of its league, and what one stage does to its types leaves the tournament's other stages as they are. "Update from the site library" adds the missing types of the groups the filter shows and brings unchanged copies up to date; a copy changed here keeps its edits. One form (`rescue/elements/forms.py`, `templates/rescue/element_type_edit.html`) serves both: icon, placement, colour and the values a link fixes are button groups (radios, never a `<select>`); the icon can also be an uploaded SVG or PNG (read by content, an SVG rebuilt from an allow-list by `rescue/elements/icons_upload.py`, drawn as an image everywhere, never as inline markup); the colour has an "Other colour" radio with a colour picker; the group and the link are single pick lists, the group's last row "New group..." shows a text box for the new name; effects and Line's "How many" are ticks. A Maze type linked to a List input fixes its victim type and has a table of options (name, a pick per other choice field of the list or "No victim", the icon with an Upload button per row, move and remove), drawn in the browser into one hidden JSON field (`static/js/rescue_element_form.js`). On the map, a placed element's card lists the options with their pictures.

### Graph canvas (Rescue rule sets and scoring graphs)

The graph editor (`templates/rule_graph/editor.html`, extended by `rescue/rule_set_editor.html` for a Rescue rule set and by `documents/scoring_graph_editor.html` for a scoring graph; `static/js/rule_graph_editor.js` (state), `rule_graph_view.js` (viewport), `rule_graph_ports.js` (the kinds of link and the split port dots), `rule_graph_canvas.js` (nodes and links), `rule_graph_select.js` (selection tools), `rule_graph_palette.js`, `rule_graph_resize.js`, `rule_graph_dialogs.js`, `static/css/rule_graph.css`) draws a rule set as nodes joined by links. Five parts:

- **Palette and toolbar**: inside the "Rules" card, above the canvas. First the **palette**, always open: under a small heading per group the server lists (`Input`, `Numbers`, `Combine judges`, `Compare and choose`...) a button for every kind of node, wrapped, the groups flowing in rows (the card gets as tall as it needs). No menus: Tab walks the buttons. A button carries the kind's colour on its left edge, its blurb as tooltip and accessible description, and an **info button** (`.info-tip`, "About <kind>") beside it: what the kind is and does, its inputs and output, and a worked example (a small table of two to four teams or rows) for the kinds that work on tables. The same box sits next to the title of the node's pop-up. The texts and examples live in `core/rule_graph/node_help.py` and a test works every example out with the real node code; the Final score button is disabled while the graph has one (a graph has exactly one). The kinds are generic parts (Number, Add, Round, Compare, If, Sum, Look up...); none belongs to a league, and a scoring graph's palette holds only its own kinds. A click (or Enter) adds the node with its catalogue defaults, **one column to the right of the selected node** (same height, at a free spot), with nothing selected in the **middle of what is in view**, and selects it, focus included; its ports show at once. A button can also be **dragged onto the canvas** (`draggable`): the node's middle lands on the drop point, at any zoom. No pop-up opens: double-click or Enter on the node changes it. Under the palette, the **toolbar**: Duplicate, **Connect**, `− 100% + Fit`, **Tidy up** and `Default size` on the left; an `i` info-tip (Mouse and keyboard) and the `N problems ↓` button on the right (wraps under on narrow screens), which moves focus to the Problems card. Clicking a problem scrolls the canvas into view before it selects the node. A node is never moved unasked: **Tidy up** puts every node in columns (longest path from the inputs; an input sits just left of its first user; inside a column the current order of heights is kept, so a second Tidy changes nothing) as one undo step (Ctrl+Z), then fits the view; nodes with no stored position get one by depth.
- **Canvas**: nodes with ports, links between them. A link carries a **number** (orange), a **yes / no** (green), **numbers per row** (violet, dotted), **yes / no per row** (pink, dotted) or **judges' scores** (gold), and only matching ports connect; a link is per row when it comes out of a column (a List's column, or any node that follows one; `check.analyse` names these nodes); there is no cap on how many links leave a port. An output that gives one value per row of a List (a List's column) has a small `per row` mark on its port. Drag moves a node and drags a link from an output port to an input port. Dragging is mouse-only (a finger on a node scrolls the page instead): every other thing has a keyboard path. A click selects a node or link (highlighted; the node's name ends with "selected" and a link is a pressed button; a line under the canvas says what is selected); Shift, Ctrl or Cmd-click adds to the selection and a click on the empty canvas clears it. A press that moves less than 4 px is a click, so a click on the empty canvas still clears the selection and a pan does not. Delete or Backspace removes the selection (a node takes its links; the Final score node is skipped, with the note "The final score node cannot be removed") and an Undo note puts back only what was removed, so edits made since stay. A double click, or Enter on the focused item, opens its pop-up. The canvas is as wide as its card, and the "Rules" card is as wide as the page's other cards (same container; the canvas never makes the page wider). It has the browser's resize handle at its bottom-right corner, vertical only: drag it to make the canvas taller. "Default size" puts the height back (a league's whole graph starts tall); while the canvas is resized the view keeps what is in its middle in the middle. The height is kept for this browser. Below 900 px the side column (palette, problems) stacks under the canvas. The size is kept per browser (`localStorage`, `rcj:rule-graph:size`: canvas `w`/`h`, workspace `ww`, `full`), not per account as the calendar grid's is, because a library rule set has no tournament to keep a preference under. Like the calendar's, the handle is mouse-only.
- **View** (zoom and pan): the canvas is a **viewport with no scrollbars** and nothing in it scrolls, not even to show a focused node. Nodes and links live in one content layer that is moved and scaled with a CSS transform, and every pointer position (drags, wires, hit tests, the rubber band, drops) is divided by the zoom. The wheel over the canvas **zooms around the pointer** (so do Ctrl+wheel and a trackpad pinch) from 10% to 200% (Ctrl+wheel steps like the plain wheel for a mouse wheel notch, and zooms finer, 1% a pixel, for the small deltas of a pinch), and the page does not scroll while the pointer is over the canvas; outside it the page scrolls as usual. The toolbar above the canvas has "−", the zoom (`100%`; a click puts it back to 100%), "+" and "Fit" (everything in view with a margin: a small graph stays at 100% and is centred, a graph too big for 10% starts at its top left). On the focused canvas, or a focused node, `+` or `=`, `-` and `0` zoom in, out and back to 100%. **Pan** with a left drag on the empty canvas (the cursor is `grab`, then `grabbing`), a middle drag from anywhere (over nodes and links too, without the browser's autoscroll) or, with the canvas itself focused, the arrow keys (Shift: five times as far). Focusing a node (Tab, a problem in the list, a copy) pans the least that shows it, and the page scrolls only as far as the node then needs to be in the window (the browser's own scroll to a focused node, which aims at where the node was before the pan, is undone). **Touch**: one finger scrolls the page, as everywhere (`touch-action: pan-y`, so the canvas does not trap a phone's page scroll), and two fingers pan and pinch-zoom the canvas; a tap selects and a double tap opens a node. The first view is the one kept for this rule set in this tab (`sessionStorage`, `rcj:rule-graph:view:<rule set id>`: x, y and zoom; it is not saved in the graph and is not part of `pos`), otherwise the graph fitted into the canvas, never larger than 100%.
- **Selection tools**: several nodes are selected with Shift/Ctrl/Cmd-click or with a **rubber band**: Shift + drag on the empty canvas draws a dashed box, and every node it touches joins the selection (the nodes already selected stay; a plain drag on empty space pans). With the keyboard, **Shift+Space** on a focused node or link adds it to the selection and keeps the selection while Tab moves on to the next item (the first press on an item that is not selected adds it; on a selected item it takes it out; focus stays on the item you pressed). Adding ends when focus leaves the canvas, or on a click, Enter or Delete; plain Space on a node does nothing. Dragging any selected node moves them all by the same distance (an unselected node moves alone), and with a node focused the arrow keys move all selected nodes 10 px (Shift: 50), never past the graph's top left corner. Only `pos` changes, so none of this counts as an unsaved change. **Undo** (Ctrl/Cmd+Z, with focus in the editor but not in a field or a pop-up) takes back the last move or duplicate: one drag, one burst of arrow presses (less than a second apart) and one duplicate are one step each, kept in memory (50 steps), and a step puts back only what it touched (positions, or the removal of the copies), so later edits stay; Delete keeps its own Undo note. **Duplicate** (Ctrl/Cmd+D on the canvas or a node, which stops the browser's bookmark dialog, or the "Duplicate" button, enabled while a node is selected) copies the selected nodes with their settings and label but **not their `binds`**, 40 px down and right, with new ids (a copy loses its bind: the judge field belongs to the original, and the copy is wired later in the map builder or the judge screen designer, so until then the check shows it the "not linked to a field of the judge screen" note); links between copied nodes are kept (pointing at the copies) and links to nodes that were not copied are not; the copies become the selection, and a line under the canvas says what happened. The Final score cannot be copied ("The final score node cannot be duplicated"). Duplicate only edits the draft: nothing is sent until Save, and the check runs as after any edit.
- **Node face**: every node has the **same width** (200 px); its height follows the ports it shows. The title is the node's name (a document or an interview node carries the picked item's name) and the type line under it says what it is (`Document`, `Interview`, or the type's name). Under its name, the type line shows the node's main setting as one short line on the right (`1.4` for a Number, `≥ 0`, `half up`, `× all`, `a > b`, `[5, 3, 1, 0]` for a Look up, `3 fields`; nothing for a Tick or the Final score). The server writes it (`core/rule_graph/summary.py`, the `summaries` of the check answer and of the page data) and the canvas shows it; it follows every edit. A line that does not fit is cut with an ellipsis, and the node's tooltip and accessible name (name, type, the line, problems, "selected") carry it whole.
- **Problem list** ("Problems" card, under the editor card; **the site library editors have none**: a library graph is tied to no league, so a problem that stops a Save shows on its node, in its pop-up, in the toolbar count and in the "Not saved" box instead): the live check, updated as the graph changes. The card is there **only while there is a problem**: the page renders it when the check found one, the script adds it when the first appears and hides it when the last is fixed (the toolbar button then says "No problems" and is disabled; its live count is announced either way). A problem with a node is a button: a click selects the node; Enter on the focused button (the keyboard path) also opens its pop-up, at the field the problem names.
- **Pop-up** (a `<dialog>`, opened with `showModal()` by double-clicking or pressing Enter on a node or link): the node's settings (wiring is the Connect pop-up) and Apply / Cancel / Remove. A problem sits under its field, in the same red text as other forms; problems about the whole node show in an alert at the top and notes in an info alert. Closed choices are pick lists of labels and a field only shows for the chosen way of working. **Field kinds**: text; whole number; decimal (a text field for a number of up to 6 decimals such as `1.4`, checked by the server, so `1.1234567` is refused under its field); tick; choice; and **rows** (a table of rows with Add row and Remove, as for a List's Fields and a Look up's numbers). A cell of a row can show only for some value of another cell of that row (an options table only for a `choice` field) and can hold rows of its own; a hidden cell is not read. A new row is a copy of the row template with the next index in every name and id. **Field sizes**: the pop-up is at most 560 px wide (the window less 1rem on a phone) and scrolls vertically; a text field takes its whole width, a number field is never narrower than 6 digits and a sign, and a choice shows its whole label. The rows of a list field (a List's Fields and their Options, a Look up's Numbers) are blocks of cells with the column label above each input, two cells to a line on a phone, so no column is clipped. A name longer than the pop-up still scrolls inside its one-line field.

**Connect** (toolbar) is the keyboard alternative to dragging: press C on a focused node, or the toolbar button (it uses the selected node, the last one when several are selected, and names it in its label; Shift+Tab out of the canvas gives back the selection the walk started with, not the last node it passed on the way out), to open a pop-up with a pick list for each port that can still take a link, named by how full the port is ("terms, 1 linked, no limit"). A node's own pop-up holds its settings only. A selected link shows a × on the link, just past its middle (so a double-click on the middle opens the link), and Delete removes it too. Links are colored by what they carry (Number, Yes / no, Numbers per row, Yes / no per row, Judges' scores) and the palette ends with a legend of the kinds the graph can make (`LINK_TYPES`, the one list of kinds and colors). Nothing is stored until Save; leaving with unsaved edits asks first. Save also refuses (400) when someone else saved the rule set since the page opened (the page carries the stored content hash); the editor must reload and redo the changes.

- **Folded ports**: a port group the server marks `fold` (an assessed item's question ports) is hidden on the card behind a row `Questions (6) ▸`, a real button (Tab, Enter, Space; `aria-expanded`). A folded port that has a wire is always shown. Open or closed is kept in the node (`node.open`, like its position: not part of the content hash, not a change worth saving).
- **Port labels and marks**: a port label is cut with an ellipsis at about 20 characters; the title (tooltip) and the accessible name carry it whole, with the port's `hint` when it has one. A port takes one link (round dot) or several (tall slot); hollow is empty, solid is linked, and a plain stem marks room for another link (gone when full; outputs always keep theirs). An input that still needs a link shows a warning sign. A List column also has a `per row` mark. There are no `1..1` / `0..1` / `1..*` marks. **Colors of a port**: the dot or slot is split into bands, one per kind of link. A port with no link shows the kinds it can still take (an input) or give (an output), so an Add input shows a number and numbers per row, a Sum input only numbers per row; a linked port shows the kinds of its links (a slot holding a number and a column shows both). The server works the open kinds out (`check.port_kinds`, in the check answer's `ports[…].kinds`), and a port shows only kinds the editor's legend lists (`catalogue.link_kinds`: a scoring graph has no yes / no per row, so its If condition is one yes / no, and an If gives a number when both its `then` and its `else` are single numbers): a column wired into a node leaves its outputs per row only, an output wired into a one-value input leaves the node's inputs one-value only, whichever end was wired. The accessible name says it, e.g. `terms, input, takes number or numbers per row, 0 linked, needs more` or `terms, input, number, 1 linked`. While a wire is dragged, a ring marks the ports that can take its kind (the server's `kinds`, not only the port's type) and have room; the bands stay visible under the ring.

### Two-pane review layout (`.review-panes`)

The review page and the organizer's Open view put the team's document and the scoring column side by side (`templates/documents/review_form.html`, `static/js/review_layout.js`). From 992 px both panes scroll on their own with a draggable divider (arrow keys too); below that a `Document | Scores` tab bar replaces the divider and each tab keeps its scroll. The divider position and the last tab are per person (`localStorage`). A sticky `.review-bar` at the bottom carries previous/next, progress and Submit. Reuse the classes for any other "read a thing, fill a form" page; do not rebuild the split.

### Calendar

One calendar for every sport (`templates/calendar/_component.html`; its script is four files, `static/js/calendar_core.js`, `calendar_grid.js`, `calendar_drag.js` and `calendar_app.js`, loaded in that order by `templates/calendar/_scripts.html`).

- **Toolbar**: one filter card. Left: the filters (Day drop-down with Whole tournament, Calendar | List, Show by, Leagues, Field types, Teams, then the published chips "Not published", "Published" and "Published, changed since" (the publish-state words), which grey everything not in a state switched on; Fields & rooms: Day, Show and Field types). Right: the note "Hold Ctrl or Cmd and click to select or unselect calendar items." (it stays out when the tools fold), then the tools as normal-size buttons (Select all (reads Unselect all while everything that can be selected is, and then clears the selection), Publish ▾, Blocks | Every match, Select area, Open & closed times…, Calendar item categories, Calendar links, Default grid size), then the accent `+ Add item` (`+ Add fields`) and the `i` button with the help texts and the legend; the tools wrap below on narrow screens and fold behind one `Tools ▾` button on phones (Select all and Publish ▾ stay beside it). Open & closed times… toggles painting; each stroke saves at once (the note offers Undo). Publish ▾ is always there: its count says how many are selected, and with nothing selected it offers "Select what waits to be published". Selection actions (the count, Shift…, Reminders…, Unplace) appear only while something is selected; Publish, Shift and Reminders open centred modals, and Publish ▾ lists the public placeholder settings only when a selected match still has an open side.
- **Columns**: "Show by" picks Location, People or Team. By location, columns are grouped under their location group (Soccer fields, Rescue fields, Rooms, Other locations).
- **Card**: a color bar by kind (match, run, calendar item); time and code; the teams; a people line whose label comes from the data (Referees, Judges, Interviewers ...), with an amber `?` for each missing seat.
- **Venue-wide calendar items** (lunch, blocked, soft block, note) and items without a location are bands across the columns of their leagues' location groups (a whole-competition item: every column); a venue-wide item with a location names it in the band label, which never covers a card.
- **Locations**: fields, rooms and other locations are added, renamed and deleted on the per-sport Fields & rooms page; a location still used by a calendar item, match or run is not deleted (with a clear message).
- **Default view**: one day.
- **Print / Export** is an additional toolbar action on both staff and read-only calendars. It uses the current filters and starts with the current day. Choose days, fields or rooms and leagues in the dialog. Print by day or location, or download the same items as CSV. The public calendar uses its own published data.
- **List** is loaded when it is switched to: a page or a data refresh that shows the grid carries no list rows (`C.LISTED`, `loadList`), so an edit on the grid drops them. A URL with `view=list` has the rows in the page.
- **Several writes in a row** (Unplace on a selection) go one by one, each checked against its own version, stop at the first that is refused or cancelled, and read the data again once at the end (`submit`, then `reload`).
- **Filters** update the calendar in place (no page reload); the URL, the back button and the saved filter state stay right.
- **Publish** is one button with a menu, not a row of buttons.
- **Match panel** (`templates/calendar/_match_panel.html`): while one match is selected that the user may schedule, a panel below the selection bar names it and holds its Important value (Automatic, Normal, Important), its Length (5-minute steps; empty follows the league's slot length, a stored length shows in the box) and Schedule automatically. Its time and field change by moving it. Schedule automatically's conflicts show in the panel's notice with "Schedule it anyway" inside it. A match's Schedule link (and the old Schedule Match URL) opens the calendar with the match selected, on its day and scrolled into view; a match without a time is selected in Matches without a time.
- **Days outside the tournament dates**: a day before or after the tournament that holds a match or calendar item is on the calendar and its Day list, marked "outside the tournament dates", with its items marked; it goes once nothing is on it. The calendar opens on a tournament day.
- **Small calendar** (`templates/calendar/_mini.html`, `static/js/mini_calendar.js`): on a run's or calendar item's page, a window of the day around the item with its own location columns (a calendar items lane when it has none); dragging in it sets From-to.
- **League page calendar** (`core.calendar.page.league_only`, `data-league-page`): the league's staff (`league.configure` and `schedule.view` in it) get the calendar component cut to that league: its matches or runs, its teams, the calendar items for it (for everyone, its sport, the league or one of its teams) and the locations it plays on or those items use. It edits as the Calendar page does for the caller; no Show by, Leagues filter or tournament-wide tools, and it leaves the page's URL alone. Everyone else sees the read-only calendar.
- **Read-only calendar** (`templates/calendar/_readonly.html`, `data-readonly`, data from `core/calendar/public.py`): the public dashboard, a league's public page and the team portal's Overview. Day and Calendar | List only; nothing drags, selects or writes the URL; a click, Enter or Space opens the item's pop-up; phones open on the list.
- **Responsive cards**: cards sit side by side only when they fit; on narrow screens and phones they stack below each other.
- **Action row**: at the bottom left of the page, Save first, destructive actions last and red. No action buttons in the page's top right except navigation that already lives in the breadcrumb.

### Tournament dashboard and Settings

- **Dashboard** (`templates/tournament/dashboard.html`, `_dashboard_staff.html`, `_dashboard_public.html`; logic in `core/dashboard/`): no buttons in the header; the sidebar links the pages. Committee and hosts see the tournament as a timeline (Shape 45), by its dates in its own zone. On a wide screen two columns: **Progress** above the schedule on the left, **Needs you** (320px) on the right; one column on a phone, in that order. *Progress* is rings (inline SVG with a text label, each a link to the page it counts), "Progress today" while it runs and "Final tally" after (no inspection ring there: a daily check has no total for the whole tournament). A line above the grid says the counts are from the last reload, with or without rings. A ring with nothing to count, or whose area is off, is left out, and a ring counts only the leagues the viewer may open. Below it: while the tournament runs, **Schedule** (day tabs as `?day=` links, hours down, one column per sport, Interviews and Calendar items, today's past hours folded, a run of empty hours as one row, a now line; two or more matches or runs of one league stage, or interviews, in the same hour are one line to unfold, except those on now); before, **Weeks to the tournament** (deadlines, to-do due dates, calendar items and the start, empty weeks merged, what has passed folded); after, a digest per day and **Podiums** from published rankings only (a soccer one only while the last stage is played out). Both show published times only. *Needs you* is one line each for waiting applications, the open setup wizard and the archive reminder, then at most three needed to-dos the viewer can act on, and a link to the full list; the list's filter never changes it. Under the grid: approval panels, every to-do (one card, folded unless a filter is on), Invite people (the join links as QR codes with the link and Copy below, while the host shows the links to members: organizers see every live link; staff, referees and volunteers who may accept applications see the links of their own sport and links with no sport (`shown_join_links`)), the Tournament card (Edit settings, visibility, the public link) and the reminders switch. The league list is not here: leagues are in the sidebar, and hosts manage them on **Choose leagues**. Everyone else gets the hero, then what is theirs (tasks, requests they may decide), then Invite people (same rule, when they may hand the links out), finder, calendar and leagues. Tables that manage people (Approved volunteers) are folded cards, never the first thing.
- **Venue screen** (`templates/calendar/screen.html`) is the screen of the ad hoc link `/t/<slug>/screen/?…`. It opens from a league page (one league), from the host's Tournament card (every league), for a room door, as a display's preview and as what a visitor's Show opens. The quick chooser (leagues, mode, panels and sizes in the sidebar and on the public page) is gone: a person who wants to pick leagues and panels creates a display. The address holds the setting (`?leagues=SIR,SV&mode=rotate&size=42&orient=portrait`; `?league=SIR` is one league; `core/calendar/screen_setting.py` reads it), so a TV reopens it with no clicks. `&lang=de` fixes the language, also for a room door and Next matches; without it the screen opens in the browser's. An unknown league is a 404 and an empty pick is refused. The panels are Up next, Interviews, Results (finished matches and published Rescue runs) and Standings (off by default; the table of the latest stage with results, or a knockout's places). The screen fills a grid sized for its shape (15", 27" or 42-60", widescreen or portrait, Full HD and up; text scales with the viewport) and continues a long panel in the next column under its heading before it starts a new page; every row is one line, and a text too long for its place slides sideways to its end and back by itself (`static/js/venue_marquee.js`), never cut off with "…". NOW tags what is playing. Under the page: the QR code to the tournament or league page, links to All and to each panel on its own, and "Page N of M · Every N s"; the page turns after those seconds. The host can copy links and scan QR codes for the public page and the screen in the Tournament card. They use an existing short link if it targets that exact address.
- **Displays** (`templates/screens/list.html`, `core/views/screens.py`; the sidebar item Displays in Tournament management; hosts, and each committee for the displays that show only its own leagues: it picks from its leagues, its displays and the TV groups showing only those): the page runs top to bottom in three steps, each a card with its own primary button: **Create display**, **Create TV** and **Save** (step 3; each is primary for its own card, see Buttons). Create TV works before any display exists: the TV then shows "Shows nothing" and its link says it has nothing to show yet. A line under the intro counts the displays visitors can pick and links the public tournament page. **1. What a display shows**: a table of displays (leagues, panels, a Public or Not public pill, Open, Edit, Delete). **2. Which TVs show it**: a table of TVs, each with its link under its name (Copy link, Open), what it shows ("Shows nothing" when empty, "from TV group …" when it follows a group) and its shape, and when the TV last loaded its link ("Last seen 2 minutes ago"; a TV that goes silent for 3 minutes during the opening hours becomes a to-do, `core/calendar/screen_todo.py`; Open is a preview and does not count); below it a closed fold, "Show the same on several TVs at once", holds the TV groups and Create TV group (it opens after a TV group is made, saved or deleted). **3. Ready-made displays**: Next matches (all Soccer leagues, then each Soccer league) and Room doors, each with its link and a Public tick; a line under the Room doors heading says a room door reaches the public tournament page only once its room has a public interview (the visitors' list leaves it out until then, as the door hides the room's name too). The ticks belong to one form under the table (`form="ready-public"`), saved by its **Save** in a bar that sticks to the window's bottom (`.bulk-bar`); a tick alone never submits (WCAG 3.2.2). A committee ticks only the rows whose leagues it all sets up; the others stay pills, are not posted and are never changed by its Save. Below the steps, **Livestream overlays (OBS)**: one row per soccer field with Copy link and Open for its overlay (`soccer/overlay.html`, `overlay.css`: only dark plates on a transparent page, sizes in `vw`). Tables run edge to edge in their cards (`flush=True`), the Actions column is right-aligned, and on a phone each row's buttons are two pairs. A display is what a TV shows (a `ScreenConfig`); a TV is one screen with its own link (`/t/<slug>/screen/<code>/`) and a size and orientation; a TV group holds TVs that show the same. **The three forms** (display, TV, TV group) are laid out like the Settings page: a page `screens/_form_page.html` with one `{% card %}` per group of fields in `.settings-cards` (`tournament_settings.css`, loaded by the page; the same classes, no second convention), at most 760 px wide, short fields side by side in a `.field-row`, and the sticky `_page_actions.html` bar (Cancel, and the one primary, "Create …" or "Save"; none once the tournament is archived). The TV form has two cards: **TV** (name; size and orientation side by side) and **What it shows**, one choice, Shows: its own displays or the same as a TV group (`tv_form.html`, `reveal_when.js` shows the pick list of the chosen one; the displays a TV had wait while it follows a group; with no TV group the choice is hidden). The TV group form has **TV group** (name) and **What it shows**. The display form (`config_form.html`) has three cards: **What it shows** (name, leagues, mode, panels), **Pages** (seconds per page, up next, results and standings rows in two `.field-row`s, the NOW mark, the QR code) and **Visitors** (the tick "Show on the public tournament page", on for a new display); the live preview (`static/js/screen_preview.js`) is its own card in a right column that sticks below the page head from 1400 px, and comes after the fields on narrower screens: the TV itself in a frame at 1920×1080 or 1080×1920, scaled down, for the shape or TV chosen under Preview as. A TV picks its page from the clock (pages run back to back from local midnight), so every TV of a group shows the same display at the same moment: each display stays on for the most pages any TV of the group needs for it. TVs show only public data and only while the tournament is public; the preview also works on a private tournament for those who may manage displays. **The public Displays card** (`_dashboard_public.html`): on a public tournament's overview a visitor picks one of the public displays (the ticked displays, then the ticked ready-made ones) from a pick list (headings Displays, Next matches, Room doors) and presses **Show**, a GET form that opens it in the same tab (Show with nothing picked says "Pick a display first." through `form_checks.js`); picking alone never moves the page (WCAG 3.2.2). With nothing public there is no card. A tick that is off only removes the display from that list: the links of its TVs keep working without signing in.
- **Settings** (`templates/tournament/edit.html`, `_settings_fields.html`, shared with create): one `{% card %}` per section of `TournamentSettingsForm.sections`, at most 760 px wide; short fields (dates, hours) share a `.field-row`; the Save bar is the sticky `_page_actions.html`; Archive and Delete are the last card, away from Save. A field that only matters for one choice (the Slot manager season) is rendered hidden and revealed by `static/js/reveal_when.js` (`data-reveal-when`, `data-reveal-value`); a `<noscript>` rule shows it without the script, the server ignores it for any other choice, and a validation error keeps it open.

---

## 4. Buttons

One button primitive, multiple variants — consistent with Bootstrap
naming so form templates using `.btn-primary` / `.btn-outline-*` just
work.

| Class                                   | When to use                           |
|-----------------------------------------|---------------------------------------|
| `.btn`                                  | Default neutral action                |
| `.btn.btn-primary`                      | The page's main affirmative action (only one per view) |
| `.btn.btn-outline-secondary` / `.btn`   | Secondary actions                     |
| `.btn.btn-outline-warning`              | Cautionary (Withdraw)                 |
| `.btn.btn-outline-danger`               | Destructive (Delete, Remove)          |
| `.btn.btn-outline-success`              | Restorative (Re-activate)             |
| `.btn.btn-sm`                           | Inside tables and btn-groups          |

**Rule of one primary.** If two actions feel primary, one is probably
secondary — demote it. The Displays page has one primary per step card
(Create display, Create TV, Save); each is primary for its own card.

---

## 5. Tables

Dense by default. 13 px body text. Headers in Geist Mono uppercase 10.5 px.

### Rules of thumb
- Wrap tables in a `.panel` for framing (border + radius) unless the
  panel is explicitly not wanted.
- Add `table-borderless` to avoid Bootstrap's double-border with the
  panel frame.
- Right-align numeric columns with `class="text-end"` and
  apply `class="mono"` to the cell.
- Use `.table-sm` for dense operational screens.
- Grouped data (e.g. stage entries by group): use
  `{% regroup … by group as group_list %}` and a `<tr class="group-head">`
  header row per group.
- Strikethrough withdrawn rows: add `class="is-withdrawn"` to the `<tr>`.

### Filters and tables
Every filtered list and every table behaves the same way:
- **Saved filter bar.** A filter is the saved-filter bar (`templates/_saved_filter_bar.html`,
  `core/web/saved_filters.py`): saved per user as soon as it is used, restored on the next visit
  with a "Showing your saved filter" note, removable chips and a "Clear filters" link. A list
  that exists per sport (`?sport=`) keeps one saved filter per sport (`sport_key`). A link that
  opens a list on a league from elsewhere (a league or sport square) adds `?once=1`: the list
  shows that league for the one visit and the saved filter stays.
- **A list's own actions sit in its filter bar**, after the count (`bar_actions=` a template name,
  e.g. `people/_list_actions.html`: Add person, Import CSV), not as buttons at the top right.
- **No Filter or Apply buttons.** Controls apply on change: selects, checkboxes and dates at
  once, text 300 ms after typing (Enter at once), a pick list on tick. A `<noscript>` button is
  the only fallback. A bar opts in with `live=1` (`data-auto-submit="live"`).
- **In place, no page reload.** `static/js/tab_swap.js` catches every filter form submit and
  every `data-filter-swap` link (chips, Clear filters), swaps the page region in and replaces
  the URL. Focus, caret and an open pick list stay. Filter JS ends in `form.requestSubmit()`,
  never `form.submit()`. A layout switch (the Table/Grid links on Everyone and On site) marks its links
  `data-view-swap`: they fetch the same page in the other layout and swap only the
  `[data-swap-part]` element around the list, pushing the URL.
- **The team-access table** (`documents/teams.html`) is the exception: it filters client-side with `static/js/team_access_filter.js`, because its rows are live forms a swapped page would lose. The count reads "x of y teams".
- **Multi-select** is `_league_filter.html` (leagues) or the pick list (§ 7 Forms, Choosers)
  inside a `data-auto-submit` form: a tick filters at once, no Apply.
- **The filter bar shows the number of matching rows** (`count_label`: "12 of 30 teams");
  no separate count under the table.
- **A list whose rows hold many controls is paged on the server** (Everyone, 50 people; Rescue Runs): "← Previous", "Page n of m"
  and "Next →" under the table, shown from two pages up. The filters, the count and actions on the whole list
  (Print badges) cover every page, the links keep the filters and the layout, and a changed filter starts at page 1.
- **Bulk selection** uses a checkbox in the table header (`data-select-rows="<name>"`,
  `static/js/select_rows.js`) that ticks or unticks the visible rows and shows indeterminate
  when only some are ticked; no "Select all" button.
  The bulk actions sit in a bar (`data-bulk-bar="<name>"`, also `select_rows.js`) that is hidden
  until a row is ticked, reads "n selected" (a polite live region) and is replaced by a one-line hint
  (`data-bulk-hint="<name>"`) meanwhile; a `<noscript>` style shows it without the script.
  The bar sits under the table and sticks to the window's bottom (`.bulk-bar`, `rcj-components.css`; the card
  clips instead of hiding its overflow, so the sticky works; only the Rescue Runs list has the bar
  today, the documents hub and submissions have bulk actions without it): "n selected" and **Unselect all**
  (`data-bulk-clear`, focus moves to the header checkbox), then one pair per action (a pick list of fixed
  width + its `btn-primary` apply button, `aria-disabled` via `data-check-dim` until the list has a value;
  a click still shows what is missing), then the destructive action last as `btn-outline-danger`, pushed
  to the right end. Every control is `btn-field` height. On phones: count, Unselect all and the
  destructive action on the first row, one pair per row below, 44 px targets. A bulk bar may hold more
  than one `btn-primary`: each apply button is primary for its own field.
- **Sortable columns** are `<table data-sortable id="…">` (`static/js/table_sort.js`): headers become buttons (first click descending, `data-sort-type="text"` ascending), numeric cells carry `data-sort-value`, ties keep server order, the choice is remembered per user.

---

## 6. Alerts

Use Bootstrap `.alert` + variant classes; the theme retints them.

| Variant          | When                                            |
|------------------|-------------------------------------------------|
| `.alert-info`    | Empty states, neutral notice                    |
| `.alert-success` | Ok confirmation                                 |
| `.alert-warning` | Team list locked, about-to-destroy, administrator caution      |
| `.alert-danger`  | Error, CSV import has errors, permission denied |

Use `<strong>` for the headline verb ("The team list is locked."), `<em>` to
highlight a field name or magic word ("Use <em>Withdraw</em>…").

---

## 7. Forms

Bootstrap form classes (`.form-control`, `.form-select`, `.form-label`,
`.form-text`, `.invalid-feedback`) are retinted. Use the shared field
include:

```html
{% for field in form %}
  {% include "tournament/_form_field.html" with field=field %}
{% endfor %}
```

Form pages live inside `.page` (via `_base_tournament.html` or
explicitly); submit buttons sit below the fields:

```html
<div class="d-flex gap-2 mt-3">
  <button type="submit" class="btn btn-primary">Save</button>
  <a class="btn" href="…">Cancel</a>
</div>
```

**Checks before posting.** A form that can be wrong in a way the browser sees (nothing picked, an empty
required field, a number out of range) is marked `data-checks` (`static/js/form_checks.js`): rules on
`data-check="picked|filled|min"` elements with a `data-check-message`; on a click of the submit
button, before any confirmation question, each broken rule shows its message under the field
(`.invalid-feedback`, `role="alert"`, `aria-invalid`) and the first gets the focus. The form's own
validation stays the authority and answers the same post without the script.

**Choosers.** Every choice from a list, single or multi, in a form, a table row or a filter
bar, is the pick list (`core.web.widgets.PickList`, or `{% picklist %}` from
`picklist_tags`; `static/js/picklist.js`), never a `<select>`. It works the same everywhere:

- **Closed by default**: a field that shows the current pick (single; the "none" row's label
  or "None" when nothing is picked) or a summary (multi: "None", one or two names, "3
  selected"). In a form it looks like the other inputs (a `.form-select` button); in a filter
  bar (`popover="Leagues"`) it is the bar's button "Leagues: SE, SL" (empty: "all").
- **Click, Enter, Space or ↓ opens the panel**: a search box (only from 5 rows) and the list.
  Single: picking a row sets it and closes the panel; the arrow keys move the pick. Multi:
  tick freely. Esc, a click outside or Tab out closes it.
- **No Apply button.** In a filter bar or `data-auto-submit` form (an inline row) a pick
  applies at once; a filter-bar list in another GET form
  applies when it closes. Every other form (POST, or a GET form such as "Add an interview")
  waits for its own button. `submit=False` or `data-pl-no-submit` on the list or its form never
  submits.
- **Select all** (`select_all=True`, multi lists with many rows that are usually all wanted):
  a tick above the list that ticks or unticks every row the search shows; checked or
  indeterminate from the rows. Script only; never posted.
- **Without JavaScript** it is the plain radio or checkbox list, posting the same values.

A ranked choice (the volunteer form's role wishes) is `core.web.widgets.RankedPicker` with
`RankedChoiceField`: two lists, `.ranker` (available, then picked in order of preference),
driven by `static/js/ranked_picker.js`; without the script it is one rank input per choice.

The days someone can help (`core.forms.availability.AvailabilityFieldsMixin`,
`people/_availability_times.html`) are a row per day, not a pick list: a tick, then Whole day or
From–to, then the two times only for From–to (`static/js/availability.js`). A pick list cannot
hold a choice and times per row.

A button next to an input is the input's height. One rule in `rcj-theme.css` does it for
every inline row (a flex `form`/`div` holding a `.form-control`/`.form-select`, directly or
in its label wrapper): its `.btn` children get the input's height and sit on its baseline.
Don't size such buttons by hand; the filter bar (`.fbar-row`) sizes its own smaller controls.

---

## 8. Icons + unicode

No icon library is loaded. Use unicode characters for semantic icons:

| Icon | Meaning                       |
|------|-------------------------------|
| `◈`  | Tournament / dashboard        |
| `◎`  | Leagues                       |
| `◍`  | Teams                         |
| `▢`  | Resource                      |
| `◇`  | Matches                       |
| `◉`  | Person / account              |
| `⋮⋮` | Drag handle                   |
| `❄`  | Team list locked                     |
| `＋`  | Add                           |
| `●`  | Active dot                    |
| `○`  | Inactive dot                  |
| `!`  | Role requirement not met (`.role-mark`) |

---

## 9. Writing style

- Sentence case for everything: headings, buttons, labels.
- Imperative verbs on buttons (`Add team`, `Delete all matches of this stage…`, `Populate from
  Seeding standings`) — these are the **exact strings** the real
  templates use; don't paraphrase.
- Ellipsis (`…`) on actions that open a confirmation or secondary
  dialog (`Delete all matches of this stage…`).
- Write dates with month names (`Fri 7 Nov`, `23 Oct 2026`), not ISO
  dates (`2026-11-07`), and times on a 24-hour clock (`14:20`). ISO
  stays in form values and `datetime=` attributes.
- Show times in the tournament's zone. Pages that extend
  `tournament/_base_tournament.html` already do (`{% tournament_timezone %}`).
  Elsewhere, use `{% timezone tournament.timezone %}` in templates and
  `core.models.tournament_tz(tournament)` in Python.
- Every time names its zone, in the same cell (`|date:"D j M H:i T"`,
  `%Z` in Python) or once in the panel note (`All times Europe/Berlin`).
  `core.notifications.planner.fmt_when(value, tz)` prints
  `Sat 14 Mar 14:20 CET`, and a bare `{{ value }}` prints
  `23 Oct 2026 14:20 CET`; `{{ value|time }}` prints `14:20 CET`. A daily
  hour (a `datetime.time`) has no zone: write `|time:"H:i"`. For
  browser-local times, use
  `RCJLocalTime.whenText(value)`, or `clockText(value)` without the day.
- Show a hand-in deadline in the zone the host set it in, which may be
  AoE (Anywhere on Earth, UTC-12). Use `{% deadline_label %}`
  (`documents.deadlines.deadline_html`): it names the zone, explains
  AoE in a tooltip, and `static/js/deadline_local.js` adds the
  viewer's own time.
- Geist Mono for any identifier (slug, code, timezone, ISO date,
  ordering, kbd).

---

## 10. Pages to rewrite next (in priority order)

The following templates still render through Bootstrap overrides. They
work, but don't yet use the full primitive set:

1. `templates/team/list.html` — mirror the entries table pattern
2. `templates/team/import_preview.html` — mockup 05 diff UI
3. `templates/league/list.html` — reorderable list, use table like `league/detail.html`
4. `templates/locations/page.html` + `field/types.html`
5. `templates/stage/form.html` + `templates/tournament/create.html` + sibling form pages — minor polish: wrap in `.panel`, add eyebrow + tighter actions row
6. Delete-confirm pages — one shared pattern

Page rewrites should reference this doc + the matching mockup under
`docs/redesign-mockups/v3/linear-light/` when available.

---

## 11. What NOT to do

- Do not introduce new colors. Pick from the token list above.
- Do not roll your own card / panel / pill — use the primitive.
- Do not wrap content in Bootstrap `.container` inside `.main` — the
  shell already sets bounds.
- Do not use Bootstrap's `.btn-danger` with a solid fill — stick to
  `.btn-outline-danger` (destructive actions should look restrained,
  not aggressive).
- Do not add emojis as decoration. Reserved for semantic icons in
  §8.
- Do not use display-N font sizes. The type scale is fixed.
