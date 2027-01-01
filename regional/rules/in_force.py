"""The election rules in force in a region: those of its adopted bylaws, else the defaults."""

from regional.bylaws import template
from regional.models import Region
from regional.rules import defaults
from regional.rules.evaluation import Ruling
from regional.rules.facts import Book


def rules_of(region: Region) -> dict:
    """``BylawsVersion.rules`` of the version in force; empty while the defaults apply."""
    _settings, version = template.in_force(region)
    rules = version.rules if version else {}
    return rules if isinstance(rules, dict) else {}


def ruling(election, what: str, book: Book | None = None) -> Ruling | None:
    """The rule in force for ``election``: who may ``stand`` in it, or who has a ``vote``.
    None where there is no such rule (nobody stands in a motion)."""
    rule = defaults.rule_for(election.kind, what)
    if rule is None:
        return None
    graph = defaults.graph_of(rules_of(election.region), rule.key)
    return Ruling(rule.key, graph, election, book)
