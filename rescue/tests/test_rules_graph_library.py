"""Smoke check on the bundled rule sets: each reads, checks and dry-runs without an error. Their
scores are the rules' own data, not pinned here."""

import json

import pytest

from rescue.rules import library
from rescue.rules.graph import model
from rescue.rules.service import unusable_reason

ENTRIES = json.loads(library.BUNDLED.read_text(encoding="utf-8"))["rule_sets"]


@pytest.mark.parametrize("entry", ENTRIES, ids=lambda e: e["name"])
def test_a_bundled_rule_set_reads_checks_and_dry_runs_without_an_error(entry):
    graph = entry["definition"]
    assert graph["name"] == entry["name"]
    model.read(graph)
    assert unusable_reason(graph) is None
