"""Sort logic of static/js/table_sort.js (run with node)."""

import json
import shutil
import subprocess

import pytest
from django.conf import settings

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


def run_js(expression: str):
    script = (
        f"const T = require({json.dumps(str(settings.BASE_DIR / 'static/js/table_sort.js'))});"
        f"console.log(JSON.stringify({expression}));"
    )
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


ROWS = "[{value:'12.5',index:0},{value:'100',index:1},{value:'12.5',index:2},{value:'9',index:3}]"


def test_numbers_sort_numerically_and_ties_keep_server_order():
    desc = run_js(f"T.sortRows({ROWS}, 'number', 'desc').map(r => r.index)")
    asc = run_js(f"T.sortRows({ROWS}, 'number', 'asc').map(r => r.index)")
    assert desc == [1, 0, 2, 3]
    assert asc == [3, 0, 2, 1]


def test_text_sorts_case_insensitively():
    rows = "[{value:'beta',index:0},{value:'Alpha',index:1},{value:'alpha',index:2}]"
    assert run_js(f"T.sortRows({rows}, 'text', 'asc').map(r => r.index)") == [1, 2, 0]


def test_missing_numbers_go_last():
    rows = "[{value:'',index:0},{value:'5',index:1}]"
    assert run_js(f"T.sortRows({rows}, 'number', 'desc').map(r => r.index)") == [1, 0]
    assert run_js(f"T.sortRows({rows}, 'number', 'asc').map(r => r.index)") == [1, 0]


def test_first_click_direction_then_flip():
    assert run_js("T.nextState(null, 2, 'number')") == {"col": 2, "dir": "desc"}
    assert run_js("T.nextState(null, 0, 'text')") == {"col": 0, "dir": "asc"}
    assert run_js("T.nextState({col:2,dir:'desc'}, 2, 'number')") == {"col": 2, "dir": "asc"}
    assert run_js("T.nextState({col:2,dir:'asc'}, 0, 'text')") == {"col": 0, "dir": "asc"}


def test_header_cells_without_a_button():
    def th(sort_attr, control):
        return f"{{getAttribute: () => {sort_attr}, querySelector: () => {control}}}"

    assert run_js(f"T.sortable({th('null', 'null')})") is True
    assert run_js(f"T.sortable({th(json.dumps('none'), 'null')})") is False
    assert run_js(f"T.sortable({th('null', '({})')})") is False
