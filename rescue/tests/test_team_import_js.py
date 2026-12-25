"""P-M12: the logic of the "Import teams..." dialog (static/js/team_import.js, run with node)."""

import json

import pytest
from django.conf import settings

from tests.helpers import run_node

pytestmark = pytest.mark.sweep

TEAMS = (
    [
        {
            "id": 1 + i,
            "name": f"SE team {i}",
            "league": "SE",
            "regions": ["Porto"] if i < 6 else ["Kiel"],
            "organizations": ["Escola Aurora" if i < 6 else "Gym Kiel"],
        }
        for i in range(10)
    ]
    + [
        {
            "id": 100 + i,
            "name": f"SL team {i}",
            "league": "SL",
            "regions": ["Porto"] if i < 4 else ["Lisbon"],
            "organizations": ["Escola Aurora"],
        }
        for i in range(10)
    ]
    + [{"id": 200, "name": "RL team", "league": "RL", "regions": ["Porto"], "organizations": []}]
)


def run_js(expression: str):
    script = (
        "process.env.TZ = 'Europe/Berlin';"
        f"const T = require({json.dumps(str(settings.BASE_DIR / 'static/js/team_import.js'))});"
        f"const TEAMS = {json.dumps(TEAMS)};"
        f"console.log(JSON.stringify({expression}));"
    )
    return run_node(script)


def test_se_and_sl_filters_give_twenty_options():
    result = run_js(
        """(() => {
          const picked = T.matchTeams(TEAMS, {leagues: ['SE', 'SL']});
          return T.applyImport([], picked, 'replace');
        })()"""
    )
    assert len(result["options"]) == 20 and result["added"] == 20
    first = result["options"][0]
    assert first == {"key": "t1", "label": "SE team 0", "team_id": 1, "league": "SE"}


def test_an_unticked_league_never_matches_and_none_ticked_matches_nothing():
    assert run_js("T.matchTeams(TEAMS, {leagues: []}).length") == 0
    assert run_js("T.matchTeams(TEAMS, {leagues: ['RL']}).map(t => t.name)") == ["RL team"]


def test_replace_drops_the_old_list_and_add_skips_what_is_there():
    both = run_js(
        """(() => {
          const first = T.applyImport([], T.matchTeams(TEAMS, {leagues: ['SE']}), 'replace');
          const hand = first.options.concat([{key: 'o1', label: 'By hand'}]);
          const added = T.applyImport(hand, T.matchTeams(TEAMS, {leagues: ['SE', 'SL']}), 'add');
          const replaced = T.applyImport(hand, T.matchTeams(TEAMS, {leagues: ['SL']}), 'replace');
          return {added, replaced};
        })()"""
    )
    # Add: 10 SE + the hand option were there, so only the 10 SL teams are new.
    assert both["added"]["added"] == 10 and len(both["added"]["options"]) == 21
    assert both["added"]["options"][10]["label"] == "By hand"
    # Replace: everything before, hand option included, is gone.
    assert both["replaced"]["added"] == 10 and len(both["replaced"]["options"]) == 10
