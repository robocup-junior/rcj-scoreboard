"""Move flat modules into domain packages and rewrite every reference to them.

The mapping below is the whole design: ``old dotted module -> new dotted module``.
Run from the repo root on a clean tree::

    uv run python scripts/regroup.py          # move files, rewrite references
    uv run ruff check --fix . && uv run ruff format .

It is safe to re-run: a module that is already moved is skipped, and references
to old names (for example on a branch rebased over the move) are still rewritten.
Read the diff after a re-run. Where an old module gave its name to a package
(``core.calendar``, ``core.team_events``, ``core.activity``, ``core.people``), a
bare reference to that name is taken to mean the old module, which is wrong for
code written after the move that means the package. A reference to a child that
exists in the
package directory is left alone.
Delete this script once the branches that predate the move have landed.
"""

import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

MOVES = {
    # calendar: the event calendar page and what it is built from
    "core.calendar_feed": "core.calendar.feed",
    "core.api_replies": "core.calendar.api_replies",
    "core.busy": "core.calendar.busy",
    "core.calendar_page": "core.calendar.page",
    "core.calendar_component": "core.calendar.component",
    "core.calendar_filters": "core.calendar.filters",
    "core.calendar_moves": "core.calendar.moves",
    "core.hours": "core.calendar.hours",
    "core.availability": "core.calendar.availability",
    "core.default_hours": "core.calendar.default_hours",
    # team events: breaks, ceremonies and other calendar events
    "core.team_events": "core.team_events.service",
    "core.team_event_models": "core.team_events.models",
    "core.team_events_feed": "core.team_events.feed",
    "core.team_events_notify": "core.team_events.notify",
    "core.event_categories": "core.team_events.categories",
    "core.event_plan": "core.team_events.plan",
    "core.event_planner": "core.team_events.planner",
    # teams: contacts, import and what a team sees
    "core.team_schedule": "core.teams.schedule",
    "core.team_contacts": "core.teams.contacts",
    "core.team_reach": "core.teams.reach",
    "core.contact_kinds": "core.teams.contact_kinds",
    "core.contact_retention": "core.teams.contact_retention",
    "core.csv_import": "core.teams.csv_import",
    # mail: composed mail, recipients and saved texts
    "core.mail_models": "core.mail.models",
    "core.mail_recipients": "core.mail.recipients",
    "core.mail_texts": "core.mail.texts",
    "core.mail_views": "core.mail.views",
    "core.html_text": "core.mail.html_text",
    # notifications (existing package): reminders and the models join it
    "core.notification_models": "core.notifications.models",
    "core.reminders": "core.notifications.reminders",
    "core.reminders_describe": "core.notifications.reminders_describe",
    # publish: working and published values, the publish bar
    "core.publish_bar": "core.publish.bar",
    "core.publish_items": "core.publish.items",
    "core.publish_notice": "core.publish.notice",
    "core.publish_state": "core.publish.state",
    # activity: the audit trail and the Activity page
    "core.activity": "core.activity.page",
    "core.activity_tags": "core.activity.tags",
    "core.activity_backfill": "core.activity.backfill",
    "core.audit": "core.activity.audit",
    "core.migration_audit": "core.activity.migration_audit",
    # setup: the wizard, templates, copying a tournament, the to-do list
    "core.wizard": "core.setup.wizard",
    "core.wizard_middleware": "core.setup.middleware",
    "core.setup_apply": "core.setup.apply_template",
    "core.setup_copy": "core.setup.copy_tournament",
    "core.setup_templates": "core.setup.setup_templates",
    "core.breaks_setup": "core.setup.breaks",
    "core.league_setup": "core.setup.leagues",
    "core.todo": "core.setup.todo",
    # people: people, roles, applications, join links, import
    "core.people": "core.people.service",
    "core.models_people": "core.people.models",
    "core.applications": "core.people.applications",
    "core.people_nav": "core.people.nav",
    "core.slot_manager": "core.people.slot_manager",
    "core.volunteer_peers": "core.people.peers",
    "core.csv_import_volunteer": "core.people.csv_import",
    "core.default_roles": "core.people.default_roles",
    "core.join_links": "core.people.join_links",
    # referees
    "core.referee_import": "core.referees.csv_import",
    "core.referee_calendar": "core.referees.calendar",
    "core.schedule": "core.referees.schedule",
    # fields (tables) and other locations
    "core.field_types": "core.fields.types",
    "core.field_setup": "core.fields.setup",
    "core.locations": "core.fields.locations",
    # ical (existing package)
    "core.ical_models": "core.ical.models",
    # web: page chrome and helpers shared by views
    "core.nav": "core.web.nav",
    "core.nav_sections": "core.web.nav_sections",
    "core.crumbs": "core.web.crumbs",
    "core.context_processors": "core.web.context_processors",
    "core.ui": "core.web.ui",
    "core.widgets": "core.web.widgets",
    "core.picklists": "core.web.picklists",
    "core.forms_rendering": "core.web.forms_rendering",
    "core.saved_filters": "core.web.saved_filters",
    "core.crud": "core.web.crud",
    "core.actions": "core.web.actions",
    "core.landing": "core.web.landing",
    # soccer schedule: placing matches, changing the schedule, its warnings
    "soccer.scheduling": "soccer.schedule.autoplace",
    "soccer.grid": "soccer.schedule.grid",
    "soccer.table_hours": "soccer.schedule.table_hours",
    "soccer.breaks": "soccer.schedule.breaks",
    "soccer.schedule_changes": "soccer.schedule.changes",
    "soccer.schedule_forms": "soccer.schedule.forms",
    "soccer.schedule_problems": "soccer.schedule.problems",
    "soccer.warnings": "soccer.schedule.warnings",
    "soccer.ripple": "soccer.schedule.ripple",
    "soccer.rest_resolution": "soccer.schedule.rest_resolution",
    "soccer.table_swap": "soccer.schedule.table_swap",
    "soccer.round_schedule": "soccer.schedule.rounds",
    # soccer referees: assignment, conflicts of interest, experience
    "soccer.assignments": "soccer.referees.assignments",
    "soccer.conflicts": "soccer.referees.conflicts",
    "soccer.conflict_alerts": "soccer.referees.conflict_alerts",
    "soccer.experience": "soccer.referees.experience",
    "soccer.past_events": "soccer.referees.past_events",
    # soccer results: scores, standings and rankings
    "soccer.scoring": "soccer.results.scoring",
    "soccer.standings": "soccer.results.standings",
    "soccer.ranking": "soccer.results.stage_ranking",
    "soccer.award_ranking": "soccer.results.award_ranking",
    "soccer.ranking_page": "soccer.results.ranking_page",
    "soccer.place_overrides": "soccer.results.place_overrides",
    "soccer.overall_results": "soccer.results.overall",
    # soccer publish: what spectators see of a match
    "soccer.publishing": "soccer.publish.matches",
    "soccer.published": "soccer.publish.snapshot",
    "soccer.todo_publish": "soccer.publish.todo",
    # soccer stages: a league's stages, their fixtures pages and progress
    "soccer.stage_plan": "soccer.stages.plan",
    "soccer.stage_series": "soccer.stages.series",
    "soccer.stage_sections": "soccer.stages.sections",
    "soccer.stage_fixtures_page": "soccer.stages.fixtures_page",
    "soccer.run_state": "soccer.stages.run_state",
    "soccer.intake": "soccer.stages.intake",
    "soccer.format_suggestions": "soccer.stages.format_suggestions",
    "soccer.withdrawals": "soccer.stages.withdrawals",
    # soccer calendar: matches on the event calendar and in iCal feeds
    "soccer.calendar_feed": "soccer.calendar.feed",
    "soccer.calendar_mover": "soccer.calendar.mover",
    "soccer.calendar_moves": "soccer.calendar.moves",
    "soccer.ical": "soccer.calendar.ical",
}

# Text that looks like an old module name but is not one, and must not change.
# A signing salt: changing it would void the tokens already handed out.
KEEP = ('TOKEN_SALT = "soccer.ripple"',)

TEXT_SUFFIXES = {
    ".py",
    ".js",
    ".css",
    ".toml",
    ".yml",
    ".yaml",
    ".md",
    ".html",
    ".sh",
    ".cfg",
    ".ini",
    ".txt",
}
SKIP_DIRS = {".git", ".venv", "node_modules", "staticfiles", "media", "__pycache__", "vendor"}
SKIP_FILES = {Path("scripts/regroup.py")}
# Dated design records describe the code as it was; leave them alone.
SKIP_PREFIXES = ("docs/superpowers/",)


def path_of(dotted: str) -> Path:
    """The file of a dotted module, or its directory when it is a package.

    The file wins: a stale ``__pycache__`` can leave a directory of the same name
    behind, and that must not hide a module that still has to move.
    """
    base = ROOT / dotted.replace(".", "/")
    return base.with_suffix(".py") if base.with_suffix(".py").exists() else base


def _tracked(path: Path) -> bool:
    out = subprocess.run(
        ["git", "ls-files", "--", str(path)], cwd=ROOT, capture_output=True, text=True, check=True
    )
    return bool(out.stdout.strip())


def _read(path: Path) -> str:
    """Read without translating line endings, so a CRLF file stays CRLF."""
    with path.open(encoding="utf-8", newline="") as f:
        return f.read()


def _write(path: Path, text: str) -> None:
    with path.open("w", encoding="utf-8", newline="") as f:
        f.write(text)


def tracked_text_files() -> list[Path]:
    out = subprocess.run(
        ["git", "ls-files", "-co", "--exclude-standard"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    files = []
    for rel in out:
        p = Path(rel)
        if p in SKIP_FILES or rel.startswith(SKIP_PREFIXES):
            continue
        if SKIP_DIRS & set(p.parts) or p.suffix not in TEXT_SUFFIXES:
            continue
        if (ROOT / p).is_file():
            files.append(p)
    return files


def module_of(rel: Path) -> str:
    parts = list(rel.with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


REL_IMPORT = re.compile(r"^(\s*)from (\.+)([\w.]*) import ", re.M)


def absolutize(rel: Path, text: str) -> str:
    """Turn relative imports absolute, so a moved file keeps importing the same modules."""
    package = module_of(rel).split(".")
    if rel.name != "__init__.py":
        package = package[:-1]

    def fix(m: re.Match) -> str:
        indent, dots, tail = m.groups()
        base = package[: len(package) - (len(dots) - 1)]
        target = ".".join([*base, tail] if tail else base)
        return f"{indent}from {target} import "

    return REL_IMPORT.sub(fix, text)


def _dotted_pattern() -> re.Pattern:
    """Old dotted names, longest first. A module that became a package of the same
    name is not matched where it is already followed by one of its new children,
    which is what makes a second run a no-op."""
    packages = {n.rsplit(".", 1)[0] for n in MOVES.values()}
    alternatives = []
    for old in sorted(MOVES, key=len, reverse=True):
        alt = re.escape(old) + r"(?![\w])"
        if old in packages:  # the old name is now a package
            # Its children: the modules moved into it, and whatever is in the
            # directory now (modules added to the package after the move).
            on_disk = {
                p.stem for p in (ROOT / old.replace(".", "/")).glob("*") if p.stem != "__init__"
            }
            moved_in = {n.rsplit(".", 1)[1] for n in MOVES.values() if n.startswith(old + ".")}
            kids = "|".join(sorted(re.escape(k) for k in on_disk | moved_in if k.isidentifier()))
            alt += rf"(?!\.(?:{kids})\b)(?! import \(?(?:\s|#[^\n]*\n)*(?:{kids})\b)"
        alternatives.append(f"(?P<m{len(alternatives)}>{alt})")
    return re.compile(r"(?<![\w.])(?:" + "|".join(alternatives) + ")")


DOTTED = _dotted_pattern()
OLDS = sorted(MOVES, key=len, reverse=True)
AS_PATH = {o.replace(".", "/"): n.replace(".", "/") for o, n in MOVES.items()}
PATHS = re.compile(
    r"(?<![\w/])("
    + "|".join(re.escape(o) for o in sorted(AS_PATH, key=len, reverse=True))
    + r")(\.py\b)"
)
# A package that moved as a directory is also referred to as ``core/name/``.
# Listed by hand: asking the disk would give a different answer before the move.
DIR_MOVES = ("core.setup_templates",)
DIR_PATHS = re.compile(
    r"(?<![\w/])(" + "|".join(re.escape(o.replace(".", "/")) for o in DIR_MOVES) + r")(/)"
)


def rewrite(text: str, apps: set[str]) -> str:
    kept = {f"\0keep{i}\0": k for i, k in enumerate(KEEP) if k in text}
    for mark, k in kept.items():
        text = text.replace(k, mark)
    text = _rewrite(text, apps)
    for mark, k in kept.items():
        text = text.replace(mark, k)
    return text


def _rewrite(text: str, apps: set[str]) -> str:
    # 1. Dotted names (imports, strings, docstrings) and file paths, in one pass each.
    text = DOTTED.sub(lambda m: MOVES[OLDS[int(m.lastgroup[1:])]], text)
    text = PATHS.sub(lambda m: AS_PATH[m[1]] + m[2], text)
    text = DIR_PATHS.sub(lambda m: AS_PATH[m[1]] + m[2], text)

    # 2. ``from core import a, b as c`` -> one import per moved module. This runs
    #    second so that the lines it writes are not rewritten again by step 1.
    for app in apps:
        moved = {
            old.split(".", 1)[1]: new for old, new in MOVES.items() if old.startswith(app + ".")
        }
        pattern = re.compile(
            rf"^(?P<indent>[ \t]*)from {app} import (?P<names>\((?:[^)#]|#[^\n]*)*\)|[^\n(]+)(?P<tail>[ \t]*#[^\n]*)?\r?$",
            re.M,
        )

        def split_import(m: re.Match, app=app, moved=moved) -> str:
            indent = m["indent"]
            # (name, trailing comment) pairs; a comment such as a ``noqa`` stays
            # with its name, or ruff would delete a side-effect import as unused.
            raw = m["names"]
            if not raw.startswith("("):
                # One line: a comment with a bracket in it lands in ``tail``.
                raw += m["tail"] or ""
            else:
                # A comment after the closing bracket applies to every name.
                tail = (m["tail"] or "").strip()
                raw = "\n".join(
                    line + (f"  {tail}" if tail and "#" not in line and line.strip() else "")
                    for line in raw[1:-1].split("\n")
                )
            names = []
            for line in raw.split("\n"):
                code, hash_, note = line.partition("#")
                note = f"  #{note.rstrip()}" if hash_ else ""
                names += [(n.strip(), note) for n in code.split(",") if n.strip()]
            if not any(n.split(" as ")[0].strip() in moved for n, _ in names):
                return m[0]
            keep, lines = [], []
            for n, comment in names:
                name, _, alias = (part.strip() for part in n.partition(" as "))
                if name not in moved:
                    keep.append(n + comment if comment else n)
                    continue
                pkg, leaf = moved[name].rsplit(".", 1)
                bound = alias or name
                lines.append(
                    f"{indent}from {pkg} import {leaf}"
                    + ("" if bound == leaf else f" as {bound}")
                    + comment
                )
            if any("#" in k for k in keep):
                lines = [f"{indent}from {app} import {k}" for k in keep] + lines
            elif keep:
                lines.insert(0, f"{indent}from {app} import {', '.join(keep)}")
            # Keep the file's line ending on every line written.
            eol = "\r\n" if m[0].endswith("\r") else "\n"
            return eol.join(lines) + ("\r" if eol == "\r\n" else "")

        text = pattern.sub(split_import, text)
    return text


def main() -> int:
    apps = {old.split(".")[0] for old in MOVES}

    # Relative imports first, while every file still sits where they resolve.
    for rel in tracked_text_files():
        if rel.suffix == ".py" and rel.parts[0] in apps and "migrations" not in rel.parts:
            p = ROOT / rel
            text = _read(p)
            new = absolutize(rel, text)
            if new != text:
                _write(p, new)

    # A module that becomes a package of the same name (core/team_events.py ->
    # core/team_events/service.py) has to step aside before the directory is made.
    pending = []
    for old, new in MOVES.items():
        src = path_of(old)
        if not src.exists() or (
            src.is_dir() and old in {n.rsplit(".", 1)[0] for n in MOVES.values()}
        ):
            continue
        if src.is_dir() and not _tracked(src):
            continue  # already moved; only a stale __pycache__ is left behind
        tmp = src.with_name(src.name + ".moving")
        subprocess.run(["git", "mv", str(src), str(tmp)], cwd=ROOT, check=True)
        pending.append((tmp, tmp.is_dir(), new))
    for tmp, is_dir, new in pending:
        dst = ROOT / new.replace(".", "/")
        if not is_dir:
            dst = dst.with_suffix(".py")
        if dst.is_dir() and all(c.name == "__pycache__" for c in dst.iterdir()):
            shutil.rmtree(dst)  # a stale cache only; git mv would move *into* it
        dst.parent.mkdir(parents=True, exist_ok=True)
        init = dst.parent / "__init__.py"
        if not init.exists():
            init.write_text("")
        subprocess.run(["git", "mv", str(tmp), str(dst)], cwd=ROOT, check=True)

    changed = 0
    for rel in tracked_text_files():
        p = ROOT / rel
        try:
            text = _read(p)
        except UnicodeDecodeError:
            continue
        new = rewrite(text, apps)
        if new != text:
            _write(p, new)
            changed += 1
    print(f"moved {len(pending)} modules, rewrote references in {changed} files")
    return 0


if __name__ == "__main__":
    sys.exit(main())
