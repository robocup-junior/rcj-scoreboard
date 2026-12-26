"""``rescue.0004``: the library's rule set tags become labels, and every Line stage that exists gets
its tiles as a new stage does (links to inputs its rules lack made none); the migration goes back.

It runs with rows on PostgreSQL in real transactions (``transaction=True``), so the fill and the
``ALTER TABLE`` steps after it meet as they do on a deploy. It is slow (about a minute): it takes the
whole schema back to ``0003`` and forward again."""

import pytest
from auditlog.models import LogEntry
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from core.rule_graph import model as graph_model
from core.tests.factories import TournamentFactory
from rescue.league_provisioning import provision_rescue_league
from rescue.models import RescueTileDesign
from rescue.tests.views_helpers import _rescue_league

pytestmark = pytest.mark.django_db(transaction=True)

BEFORE = [("rescue", "0003_run_numbers")]
#: The rules 0004 labels a Line stage's tiles with, as of then.
LINE, ENTRY = "Rescue Line 2026", "Rescue Line Entry 2026"
NEW_LINE = "Rescue Line 2027"  # 0009 adds it to the library tiles labelled LINE
GAP = [{"input": "in_gap", "count": 1}]
ACROSS = {"kind": "line", "colour": "#000000", "width": 15, "points": [[0, 150], [300, 150]]}


def migrate(targets):
    MigrationExecutor(connection).migrate(targets)
    return MigrationExecutor(connection).loader.project_state(targets).apps


def test_stages_that_exist_get_their_tiles_and_the_tags_become_labels_and_it_goes_back():
    latest = [("rescue", MigrationExecutor(connection).loader.graph.leaf_nodes("rescue")[0][1])]
    tournament = TournamentFactory()
    stages = {}
    for abbrev, kind in (("RL", "line"), ("RLE", "line_entry"), ("OWN", "line")):
        league = _rescue_league(tournament, abbrev=abbrev)
        provision_rescue_league(league, kind)
        stages[abbrev] = league.stages.get(name="Main competition")
    try:
        old = migrate(BEFORE)
        Tile, RuleSet = (
            old.get_model("rescue", "RescueTileDesign"),
            old.get_model("rescue", "RescueRuleSet"),
        )
        StageRules = old.get_model("rescue", "RescueStageRules")
        library = {r.name: r for r in RuleSet.objects.filter(tournament__isnull=True)}
        mine = RuleSet.objects.create(
            tournament_id=tournament.pk,
            name="My rules",
            league_type="line",
            year=2026,
            definition=graph_model.empty_graph("line", "My rules"),
        )
        StageRules.objects.filter(stage_id=stages["OWN"].pk).update(rule_set=mine)
        library[LINE] = RuleSet.objects.create(
            name=LINE, league_type="line", year=2026, definition=library[NEW_LINE].definition
        )
        for name, tags, links in (
            ("Gap", [LINE, ENTRY], GAP),
            ("Entry only", [ENTRY], []),
            ("Untagged", [], []),
        ):
            tile = Tile.objects.create(
                name=name, kind="drawing", shapes=[ACROSS], links=links, paths={}
            )
            tile.rule_sets.set([library[t] for t in tags])

        migrate(latest)
        assert {t.name: t.labels for t in RescueTileDesign.objects.filter(stage=None)} == {
            "Gap": [LINE, ENTRY, NEW_LINE],
            "Entry only": [ENTRY],
            "Untagged": [],
        }
        got = {
            abbrev: {
                t.name: (t.links, t.lost_links) for t in RescueTileDesign.objects.filter(stage=s)
            }
            for abbrev, s in stages.items()
        }
        assert got["RL"] == {"Gap": (GAP, [])}
        assert got["RLE"] == {"Gap": (GAP, []), "Entry only": ([], [])}
        assert got["OWN"] == {"Gap": ([], GAP)}  # its rules have no gap input: the link is none
        entry = LogEntry.objects.get(
            additional_data__migration="rescue.0004_stage_tile_copies", object_id=tournament.pk
        )
        assert entry.additional_data["tournament_id"] == tournament.pk
        assert "4 tiles copied from the site library to 3 Line stages" in str(entry.changes)

        old = migrate(BEFORE)  # back: the copies go, the labels become tags again
        Tile = old.get_model("rescue", "RescueTileDesign")
        assert {t.name: sorted(r.name for r in t.rule_sets.all()) for t in Tile.objects.all()} == {
            "Gap": sorted([LINE, ENTRY]),
            "Entry only": [ENTRY],
            "Untagged": [],
        }
    finally:
        migrate(latest)
