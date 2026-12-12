"""The browser's Line route (static/js/rescue_line_route.js) gives what the server's
(rescue/maps/line_route.py) gives, on the maps ``rescue/tests/test_line_route.py`` checks the Python
side with (the same fixtures file)."""

import json
from pathlib import Path

FIXTURES = json.loads(
    (Path(__file__).parents[2] / "rescue/tests/fixtures/line_route.json").read_text("utf-8")
)

DIFFERENT_CASES = """
(cases) => {
  const same = (a, b) => (a && b && typeof a === 'object' && typeof b === 'object')
    ? Object.keys(a).length === Object.keys(b).length && Object.keys(a).every((k) => same(a[k], b[k]))
    : a === b;
  return cases.filter((c) => !same(window.LineRoute.route(c.doc), c.route)).map((c) => c.name);
}
"""


def test_the_browser_route_matches_the_server_on_every_fixture(host_page, live_server):
    page = host_page
    page.add_script_tag(url=f"{live_server.url}/static/js/rescue_line_route.js")
    assert len(FIXTURES["cases"]) >= 10
    assert page.evaluate(DIFFERENT_CASES, FIXTURES["cases"]) == []
