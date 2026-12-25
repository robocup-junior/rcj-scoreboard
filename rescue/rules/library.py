"""The site library of rule sets (bundled file) and tournament copies of it.

A copy is a starting point: it gets the library row's rules once and keeps ``source`` pointing at
it. Editing either side never touches the other; "Update from library" is the way back. Runs keep
the frozen version they were scored with.
"""

import json
from pathlib import Path

from core.rule_graph.library import GraphLibrary
from rescue.rules.models import RescueRuleSet

BUNDLED = Path(__file__).with_name("library") / "rcj-rule-sets.json"


class RuleSetLibrary(GraphLibrary):
    model = RescueRuleSet
    fields = ("league_type", "kind", "year", "variant", "notes", "definition", "layout")
    noun = bundled_noun = "rule set"

    def bundled(self):
        entries = json.loads(BUNDLED.read_text(encoding="utf-8"))["rule_sets"]
        return [{"layout": {}, **entry} for entry in entries]


LIBRARY = RuleSetLibrary()


#: The library rule set a new stage starts with, by league type and variant: named, never "the first
#: row", so a rule set a site admin makes cannot become everybody's default.
DEFAULTS = {
    ("line", ""): "Rescue Line 2026",
    ("line", "entry"): "Rescue Line Entry 2026",
    ("maze", ""): "Rescue Maze 2026",
    ("simulation", ""): "Rescue Simulation 2026",
}


def default_for(league_type: str, variant: str = "") -> RescueRuleSet | None:
    """The default library rule set of a league type and variant, loading the bundled library when
    that row is missing."""
    name = DEFAULTS.get((league_type, variant))
    if name is None:
        return None
    row = LIBRARY.rows().filter(name=name).first()
    if row is None:
        LIBRARY.load_bundled(only=name)
        row = LIBRARY.rows().filter(name=name).first()
    return row


def used_by(rule_set: RescueRuleSet) -> list[str]:
    """Names of the stages that score with ``rule_set`` (empty: free to delete)."""
    links = rule_set.stage_links.select_related("stage__league")
    return [f"{link.stage.league.abbrev}: {link.stage.name}" for link in links]
