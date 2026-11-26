# Where the code lives

A map for someone opening the repository for the first time. For what the
terms mean see [GLOSSARY.md](GLOSSARY.md); for the UI rules see
[DESIGN.md](DESIGN.md).

## Apps

| App | What it is |
|---|---|
| `core` | Everything a tournament has whatever the sport: tournaments, leagues, stages, teams, fields, people and roles, the calendar, mail, publishing, setup. |
| `soccer` | Soccer fixtures, scheduling, results, standings, referees and the referee app API. |
| `rescue` | Rescue runs, judging, maps and ranking. |
| `inspection` | Robot inspection, shared by soccer and rescue. |
| `documents` | Documents teams hand in, and their review and ranking. |
| `rcj_scoreboard` | Django settings and the root URL configuration. |

The sport apps build on `core`. `core` also reaches into the sport apps in
places (the calendar, publishing and the to-do list ask each sport what it
has). That is known and is to be untangled; do not add to it.

## Inside `core`

A module that belongs to one domain lives in that domain's package. A module
that many domains build on sits at the top level.

| Package | What it holds |
|---|---|
| `activity/` | The audit trail: writing entries (`audit`), tagging them, and the Activity page. |
| `calendar/` | The calendar page: where its items come from (one provider per kind), filters, drag and drop, the busy check, table hours. |
| `team_events/` | Calendar items such as breaks and ceremonies: models, writes, categories, planning, their calendar provider. |
| `teams/` | What belongs to a team: contacts, contact kinds, CSV import, its schedule. |
| `mail/` | Composed mail: models, recipients, saved texts, views. |
| `notifications/` | Automatic notices and reminders: rules, planner, outbox, opt-in. |
| `publish/` | Working and published values, the publish bar and the publish pop-up. |
| `setup/` | The setup wizard, setup templates, copying a tournament, the to-do list. |
| `people/` | People and their roles: the one path to give and take roles, volunteer applications, join links, CSV import. |
| `referees/` | Referee import, the referee calendar, a referee's schedule. |
| `fields/` | Locations: field (table) types, creating tables in batches, rooms by name. |
| `ical/` | Calendar export links and feeds. |
| `web/` | Page chrome and view helpers: navigation, crumbs, widgets, CRUD bases. |
| `forms/`, `views/`, `templatetags/` | Django forms, views and template tags, one module per area. |

At the top level:

- `models.py`: the tournament, league, stage, team and field models. It also
  imports the models that live in the packages above, so
  `from core.models import X` works for every `core` model.
- `roles.py`, `scopes.py`, `mixins.py`, `visibility.py`: who may see and do
  what. `roles` is the fixed list of staff roles and capabilities, `scopes`
  the permission predicates, `mixins` the view gates.
- `archive.py`, `concurrency.py`: the tournament row lock and conflict
  detection that every write goes through.
- `audience.py`: who an event or a mail is for.
- `sports.py`, `league_catalog.py`, `regions.py`: the fixed tables of sports,
  standard leagues and RCJ regions.
- `urls.py`, `tournament_urls.py`, `auth_urls.py`: URL routes.

## Conventions

These hold for new code. Some older code does not follow them yet.

- A package's `__init__.py` is empty; import from the module
  (`from core.mail.recipients import ...`). Not yet, for example:
  `core/forms`, `core/setup/setup_templates`, `documents/library`,
  `inspection/library` and several `soccer` packages.
- Imports are absolute.
- A source file is at most 1,000 lines; `scripts/check_file_size.py` checks it
  in CI and lists the files that are still over.
- Templates are in `templates/<area>/`, static files in `static/`.
- Tests are in `<app>/tests/`; browser tests are in `tests/browser/`.
