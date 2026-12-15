"""static/js/ranking_page.js (run with node, on a stub DOM): the weights message."""

import json

from django.conf import settings

from tests.helpers import run_node


def saved_pill_text(mode: str):
    """The weights pill of a Documents form in ``mode`` after it saved and the server answered."""
    script = f"""
    const handlers = {{}};
    const pill = {{ textContent: "before", classList: {{ toggle() {{}} }} }};
    const radio = {{ value: {json.dumps(mode)} }};
    // The page renders the settings snapshot; the server answers with the new one.
    const form = {{
      elements: {{ token: {{ value: "opened" }} }},
      matches: () => true,
      getAttribute: () => "/save",
      querySelector: (s) => s === "input[name=mode]:checked" ? radio
        : s === "[data-weights-sum]" ? pill : null,
      querySelectorAll: () => [],
    }};
    const root = {{
      hasAttribute: () => false, setAttribute() {{}},
      querySelectorAll: (s) => s === "form[data-rank-form]" ? [form] : [],
      addEventListener: (name, fn) => {{ handlers[name] = fn; }},
    }};
    global.document = {{ querySelector: (s) => s === "[data-swap-root]" ? root : null }};
    global.FormData = class {{ entries() {{ return [["mode", {json.dumps(mode)}]]; }} }};
    global.window = {{
      rcj: {{ csrf: () => "t", toast() {{}} }},
      clearTimeout() {{}}, setTimeout() {{}}, location: {{ href: "/" }},
    }};
    global.fetch = async () => ({{
      ok: true,
      json: async () => ({{ text: "Weights: 100% \\u2713", message: "Saved", token: "saved" }}),
    }});
    require({json.dumps(str(settings.BASE_DIR / "static/js/ranking_page.js"))});
    form.matches = () => true;
    // A change that differs from what the page loaded with, so it is sent.
    global.FormData = class {{ entries() {{ return [["mode", {json.dumps(mode)}], ["x", "1"]]; }} }};
    handlers.submit({{ target: {{ form }}, preventDefault() {{}} }});
    setTimeout(() => console.log(JSON.stringify(pill.textContent)), 20);
    """
    return run_node(script)


def test_the_weights_message_does_not_show_in_the_sum_of_points_mode():
    assert saved_pill_text("sum") == "before"


def test_the_weights_message_shows_in_the_weighted_mode():
    assert saved_pill_text("weighted") == "Weights: 100% \u2713"
