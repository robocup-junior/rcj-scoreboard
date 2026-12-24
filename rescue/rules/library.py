"""The site library of rule sets (bundled file) and tournament copies of it.

A copy is a starting point: it gets the library row's rules once and keeps ``source`` pointing at
it. Editing either side never touches the other; "Update from library" is the way back. Runs keep
the frozen version they were scored with.
"""

import functools
import json
from pathlib import Path

from django.db import IntegrityError, transaction

from core.rule_graph import check as graph_check
from core.rule_graph import dryrun
from core.rule_graph import model as graph_model
from core.web.library_copy import library_copy_name
from rescue.rules.models import RescueRuleSet

BUNDLED = Path(__file__).with_name("library") / "rcj-rule-sets.json"
BUNDLED_TEMPLATES = Path(__file__).with_name("library") / "rcj-judge-screen-templates.json"
COPY_FIELDS = ("league_type", "kind", "year", "variant", "notes", "definition", "layout")


def bundled_names() -> list[str]:
    """The names the bundled file gives its rule sets: ``load_bundled`` and ``default_for`` find
    library rows by them, so a row a site admin makes must not take one."""
    return [e["name"] for e in json.loads(BUNDLED.read_text(encoding="utf-8"))["rule_sets"]]


def library_rows():
    return RescueRuleSet.objects.filter(tournament__isnull=True, archived=False)


@transaction.atomic
def load_bundled(only: str = "") -> int:
    """Add or update the bundled rule sets in the site library (matched by name). Returns how many
    rows were written (``only``: just the one named so). Tournament copies are never touched, and a
    library row keeps the display ticks set on it."""
    data = json.loads(BUNDLED.read_text(encoding="utf-8"))
    written = 0
    for entry in data["rule_sets"]:
        if only and entry["name"] != only:
            continue
        found = graph_check.errors(
            [*graph_check.check(entry["definition"]), *dryrun.problems(entry["definition"])]
        )
        if found:
            raise ValueError(f"{entry['name']}: {found[0].message}")
        fields = {f: entry.get(f, {} if f == "layout" else None) for f in COPY_FIELDS}
        row = RescueRuleSet.objects.filter(
            tournament__isnull=True, name=entry["name"], archived=False
        ).first()
        if row is not None:  # the bundle's rules, the site admin's ticks
            ticked = graph_model.shown_nodes(row.definition)
            for n in fields["definition"]["nodes"]:
                if n["id"] in ticked:
                    n[graph_model.SHOW] = True
        if row is None:
            RescueRuleSet.objects.create(name=entry["name"], **fields)
            written += 1
        elif any(getattr(row, f) != v for f, v in fields.items()):
            for f, v in fields.items():
                setattr(row, f, v)
            row.save()
            written += 1
    return written


@transaction.atomic
def delete_row(row: RescueRuleSet) -> int:
    """Delete a library rule set. Its tournament copies keep their rules and lose only their link
    (no more "Update from library"). Returns how many copies were unlinked."""
    copies = list(row.copies.all())
    for copy in copies:
        copy.source = None
        copy.save(update_fields=["source", "updated_at"])
    row.delete()
    return len(copies)


#: The library rule set a new stage starts with, by league type and variant: named, never "the first
#: row", so a rule set a site admin makes cannot become everybody's default.
DEFAULTS = {
    ("line", ""): "Rescue Line 2027",
    ("line", "entry"): "Rescue Line Entry 2026",
    ("maze", ""): "Rescue Maze 2027",
    ("simulation", ""): "Rescue Simulation 2027",
}


def default_for(league_type: str, variant: str = "") -> RescueRuleSet | None:
    """The default library rule set of a league type and variant, loading the bundled library when
    that row is missing."""
    name = DEFAULTS.get((league_type, variant))
    if name is None:
        return None
    row = library_rows().filter(name=name).first()
    if row is None:
        load_bundled(only=name)
        row = library_rows().filter(name=name).first()
    return row


def free_name(tournament, name: str) -> str:
    taken = set(
        RescueRuleSet.objects.filter(tournament=tournament, archived=False).values_list(
            "name", flat=True
        )
    )
    candidate, n = name, 1
    while candidate in taken:
        n += 1
        suffix = " (copy)" if n == 2 else f" (copy {n - 1})"
        candidate = name[: RescueRuleSet._meta.get_field("name").max_length - len(suffix)] + suffix
    return candidate


def copy_in_library(site: RescueRuleSet) -> RescueRuleSet:
    """A new site library row "Copy of <name>" with ``site``'s rules, linked to nothing: its name is
    never a bundled one, so loading the bundled rule sets and ``default_for`` never touch it."""
    name = library_copy_name(
        library_rows().values_list("name", flat=True),
        site.name,
        RescueRuleSet._meta.get_field("name").max_length,
    )
    return copy_one(site, None, name=name, link=False)


def copy_one(source: RescueRuleSet, tournament, *, name: str = "", link=True) -> RescueRuleSet:
    """An editable copy of ``source`` in ``tournament``; ``link`` keeps ``source`` as its origin."""
    fields = {f: getattr(source, f) for f in COPY_FIELDS}
    return RescueRuleSet.objects.create(
        tournament=tournament,
        source=source if link else None,
        name=name or free_name(tournament, source.name),
        **fields,
    )


@transaction.atomic
def copy_to_tournament(site_rows, tournament) -> list[RescueRuleSet]:
    return [copy_one(site, tournament) for site in site_rows]


def update_from_library(copy: RescueRuleSet) -> None:
    """Reset ``copy`` to its library row's current rules (every setting; nothing is merged)."""
    for f in COPY_FIELDS:
        setattr(copy, f, getattr(copy.source, f))
    copy.save()


def used_by(rule_set: RescueRuleSet) -> list[str]:
    """Names of the stages that score with ``rule_set`` (empty: free to delete)."""
    links = rule_set.stage_links.select_related("stage__league")
    return [f"{link.stage.league.abbrev}: {link.stage.name}" for link in links]


# --- judge screen templates (the site library of D109, beside the rule sets) ---------------------


def bundled_template_names() -> list[str]:
    """The names the bundled file gives its judge screen templates: a template a site admin makes
    must not take one."""
    data = json.loads(BUNDLED_TEMPLATES.read_text(encoding="utf-8"))
    return [e["name"] for e in data["templates"]]


@functools.lru_cache(maxsize=4)
def _bundled_template_hashes(mtime_ns: int) -> dict[str, str]:
    """``{name: hash of the canonical layout}`` of the bundled file as it is (read once per version
    of the file)."""
    from rescue.judge import screen

    data = json.loads(BUNDLED_TEMPLATES.read_text(encoding="utf-8"))
    return {e["name"]: screen.layout_hash(e["layout"]) for e in data["templates"]}


def newer_bundled_templates() -> list[str]:
    """The names of the bundled templates whose site library row is missing or no longer has the
    bundled layout (the app shipped a newer one, or an admin edited the row): what "Load the bundled
    templates" would add or restore. A row made by an admin under another name is never one."""
    from rescue.judge import screen
    from rescue.judge.models import RescueJudgeScreenTemplate

    hashes = _bundled_template_hashes(BUNDLED_TEMPLATES.stat().st_mtime_ns)
    rows = dict(
        RescueJudgeScreenTemplate.objects.filter(
            tournament__isnull=True, name__in=hashes
        ).values_list("name", "layout")
    )
    stale = []
    for name, digest in hashes.items():
        try:
            same = name in rows and screen.layout_hash(rows[name]) == digest
        except screen.ScreenFormatError:
            same = False
        if not same:
            stale.append(name)
    return stale


@transaction.atomic
def load_bundled_templates(only: str = "") -> int:
    """Add or update the bundled judge screen templates in the site library (matched by name; a row
    a site admin made under another name is never touched). Returns how many rows were written
    (``only``: just the one named so). A stage's copy keeps what it has until its page offers
    "Update available"."""
    from rescue.judge import screen
    from rescue.judge.models import RescueJudgeScreenTemplate

    data = json.loads(BUNDLED_TEMPLATES.read_text(encoding="utf-8"))
    written = 0
    for entry in data["templates"]:
        if only and entry["name"] != only:
            continue
        layout = screen.read(entry["layout"], league=entry["league_type"])
        fields = {
            "league_type": entry["league_type"],
            "year": entry["year"],
            "variant": entry.get("variant", ""),
            "notes": entry.get("notes", ""),
            "layout": layout,
            "source_hash": screen.layout_hash(layout),
        }
        row = RescueJudgeScreenTemplate.objects.filter(
            tournament__isnull=True, name=entry["name"]
        ).first()
        if row is None:
            try:
                with transaction.atomic():  # a savepoint: a concurrent creator may win the name
                    RescueJudgeScreenTemplate.objects.create(name=entry["name"], **fields)
                written += 1
            except IntegrityError:
                pass  # the other writer's row is the bundled one
        elif any(getattr(row, f) != v for f, v in fields.items()):
            for f, v in fields.items():
                setattr(row, f, v)
            row.save()
            written += 1
    return written


def template_for(rule_set: RescueRuleSet, *, load: bool = True):
    """The judge screen template that matches ``rule_set`` (league type, year, variant), loading the
    bundled templates when none does yet (``load``); None when no template matches. An older rule set
    (a copy from before the bundled year) with no template of its year takes the newest bundled one of its league and variant:
    blocks link by id, so what its rules also have is linked."""
    from rescue.judge.models import RescueJudgeScreenTemplate

    if rule_set.kind != RescueRuleSet.Kind.STANDARD:
        return None
    key = (rule_set.league_type, rule_set.year, rule_set.variant)
    rows = RescueJudgeScreenTemplate.objects.filter(
        tournament__isnull=True, league_type=key[0], year=key[1], variant=key[2]
    )
    entries = json.loads(BUNDLED_TEMPLATES.read_text(encoding="utf-8"))["templates"]
    same = [e for e in entries if (e["league_type"], e.get("variant", "")) == (key[0], key[2])]
    bundled = [e["name"] for e in same if e["year"] == key[1]]
    year = max((e["year"] for e in same), default=0)
    if not bundled and key[1] < year and not rows.exists():
        rows = RescueJudgeScreenTemplate.objects.filter(
            tournament__isnull=True, league_type=key[0], year=year, variant=key[2]
        )
        bundled = [e["name"] for e in same if e["year"] == year]
    have = set(
        RescueJudgeScreenTemplate.objects.filter(
            tournament__isnull=True, name__in=bundled
        ).values_list("name", flat=True)
    )
    for name in bundled:
        if load and name not in have:  # never rewrites a row a site admin edited
            load_bundled_templates(only=name)
    template = rows.filter(name__in=bundled).first() or rows.first()
    return template
