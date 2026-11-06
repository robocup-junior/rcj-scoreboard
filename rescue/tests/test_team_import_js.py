"""P-M12: the logic of the "Import teams..." dialog (static/js/team_import.js, run with node)."""

import json
import shutil
import subprocess

import pytest
from django.conf import settings

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")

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
        f"const T = require({json.dumps(str(settings.BASE_DIR / 'static/js/team_import.js'))});"
        f"const TEAMS = {json.dumps(TEAMS)};"
        f"console.log(JSON.stringify({expression}));"
    )
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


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


def test_region_organization_and_name_narrow_the_list():
    assert run_js("T.matchTeams(TEAMS, {leagues: ['SE','SL'], region: 'Porto'}).length") == 10
    assert run_js("T.matchTeams(TEAMS, {leagues: ['SE','SL'], organization: 'kiel'}).length") == 4
    assert run_js("T.matchTeams(TEAMS, {leagues: ['SE'], name: 'team 3'}).map(t => t.id)") == [4]
    assert run_js("T.regionList(TEAMS)") == ["Kiel", "Lisbon", "Porto"]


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


def test_the_hint_counts_teams_added_since_the_import():
    line = run_js(
        """(() => {
          const filter = {leagues: ['SE', 'SL'], region: '', organization: '', name: ''};
          const matched = T.matchTeams(TEAMS, filter);
          const meta = T.makeMeta(filter, matched, new Date(2026, 10, 5, 14, 20), 20);
          const later = TEAMS.concat([
            {id: 300, name: 'New SE', league: 'SE', regions: [], organizations: []},
            {id: 301, name: 'New SL', league: 'SL', regions: [], organizations: []},
            {id: 302, name: 'New RL', league: 'RL', regions: [], organizations: []},
          ]);
          return {
            since: T.addedSince(later, meta),
            none: T.addedSince(TEAMS, meta),
            line: T.infoLine(20, meta, T.addedSince(later, meta)),
            quiet: T.infoLine(20, meta, 0),
            empty: T.infoLine(0, null, 0),
          };
        })()"""
    )
    assert line["since"] == 2 and line["none"] == 0
    assert line["line"] == (
        "20 teams imported from SE, SL on 5 Nov 14:20. 2 teams were added to the tournament since:"
    )
    assert line["quiet"] == "20 teams imported from SE, SL on 5 Nov 14:20."
    assert line["empty"] == 'No options yet. Use "Import teams…".'


def test_the_hint_names_the_filters_it_was_made_with():
    line = run_js(
        """(() => {
          const filter = {leagues: ['SE'], region: 'Porto', organization: 'Aurora', name: ''};
          const meta = T.makeMeta(filter, T.matchTeams(TEAMS, filter), new Date(2026, 10, 5, 9, 5), 1);
          return T.infoLine(1, meta, 0);
        })()"""
    )
    assert (
        line
        == '1 team imported from SE on 5 Nov 09:05, region Porto, organization containing "Aurora".'
    )
