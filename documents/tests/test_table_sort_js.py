"""Sort logic of static/js/table_sort.js (run with node)."""

import json

import pytest
from django.conf import settings

from tests.helpers import run_node

pytestmark = pytest.mark.sweep


def run_js(expression: str):
    script = (
        f"const T = require({json.dumps(str(settings.BASE_DIR / 'static/js/table_sort.js'))});"
        f"console.log(JSON.stringify({expression}));"
    )
    return run_node(script)


ROWS = "[{value:'12.5',index:0},{value:'100',index:1},{value:'12.5',index:2},{value:'9',index:3}]"


def test_numbers_sort_numerically_and_ties_keep_server_order():
    desc = run_js(f"T.sortRows({ROWS}, 'number', 'desc').map(r => r.index)")
    asc = run_js(f"T.sortRows({ROWS}, 'number', 'asc').map(r => r.index)")
    assert desc == [1, 0, 2, 3]
    assert asc == [3, 0, 2, 1]
