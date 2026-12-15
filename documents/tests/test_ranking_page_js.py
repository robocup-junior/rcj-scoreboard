"""static/js/ranking_page.js (run with node, on a stub DOM): the weights message, the tokens
an autosave hands back and a stale card kept through the redraw."""

import json

from django.conf import settings

from tests.helpers import run_node


def after_save(mode: str, token_name="token"):
    """The weights pill and the token input of a settings form in ``mode`` after it saved and
    the server answered with a new token for ``token_name``."""
    script = f"""
    const handlers = {{}};
    const pill = {{ textContent: "before", classList: {{ toggle() {{}} }} }};
    const radio = {{ value: {json.dumps(mode)} }};
    // The page renders the settings snapshot; the server answers with the new one.
    const token = {{ value: "opened" }};
    const form = {{
      elements: {{ [{json.dumps(token_name)}]: token }},
      matches: () => true,
      getAttribute: () => "/save",
      querySelector: (s) => s === "input[name=mode]:checked" ? radio
        : s === "[data-weights-sum]" ? pill : s.includes("token") ? token : null,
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
      json: async () => ({{
        text: "Weights: 100% \\u2713", message: "Saved", tokens: {{ [{json.dumps(token_name)}]: "saved" }},
      }}),
    }});
    require({json.dumps(str(settings.BASE_DIR / "static/js/ranking_page.js"))});
    form.matches = () => true;
    // A change that differs from what the page loaded with, so it is sent.
    global.FormData = class {{ entries() {{ return [["mode", {json.dumps(mode)}], ["x", "1"]]; }} }};
    handlers.submit({{ target: {{ form }}, preventDefault() {{}} }});
    setTimeout(() => console.log(JSON.stringify([pill.textContent, token.value])), 20);
    """
    return run_node(script)


def test_the_weights_message_does_not_show_in_the_sum_of_points_mode():
    assert after_save("sum")[0] == "before"


def test_the_weights_message_shows_in_the_weighted_mode():
    assert after_save("weighted")[0] == "Weights: 100% \u2713"


def test_a_prefixed_form_takes_the_token_its_save_returned():
    assert after_save("sum", token_name="stage-7-token")[1] == "saved"


def test_a_save_elsewhere_keeps_a_stale_cards_draft_through_the_redraw():
    """Card A was refused as stale; card B then saves and the page redraws. A's redrawn copy is
    replaced by the A on screen (its draft and the newest-version link), B's is not."""
    script = f"""
    const handlers = {{}};
    const swapListeners = [];
    function card(action, league) {{
      const attrs = {{}};
      return {{
        data: [["x", "1"]], attrs, appended: [], fieldset: {{ disabled: false }}, replacedBy: null,
        elements: {{ action: {{ value: action }}, league: {{ value: league }} }},
        matches: (s) => s === "form[data-rank-form]",
        getAttribute: (n) => (n === "action" ? "/save" : attrs[n]),
        setAttribute: (n, v) => {{ attrs[n] = v; }},
        hasAttribute: (n) => n in attrs,
        querySelector(s) {{ return s === "fieldset" ? this.fieldset : null; }},
        querySelectorAll: () => [],
        append(...nodes) {{ this.appended.push(...nodes); }},
        replaceWith(node) {{ this.replacedBy = node; }},
      }};
    }}
    const a = card("save_runs", "1"), b = card("save_runs", "2");
    const twins = [card("save_runs", "1"), card("save_runs", "2")];
    const root = {{
      hasAttribute: () => false, setAttribute() {{}},
      querySelectorAll: (s) => s === "form[data-rank-form]" ? [a, b]
        : s === "form[data-rank-stale]" ? [a, b].filter((f) => f.hasAttribute("data-rank-stale"))
        : [],
      addEventListener: (name, fn) => {{ handlers[name] = fn; }},
    }};
    const bar = {{
      requestSubmit() {{
        const fresh = {{ querySelectorAll: (s) => (s === "form[data-rank-form]" ? twins : []) }};
        swapListeners.slice().forEach((fn) => fn({{ detail: {{ root: fresh }} }}));
      }},
    }};
    global.document = {{
      querySelector: (s) => s === "[data-swap-root]" ? root
        : s === "form[data-saved-filter]" ? bar : null,
      addEventListener: (name, fn) => {{ if (name === "content:swapped") swapListeners.push(fn); }},
      removeEventListener: (name, fn) => {{ swapListeners.splice(swapListeners.indexOf(fn), 1); }},
      createElement: () => ({{}}),
    }};
    global.FormData = class {{ constructor(form) {{ this.form = form; }} entries() {{ return this.form.data; }} }};
    global.window = {{
      rcj: {{ csrf: () => "t", toast() {{}} }},
      clearTimeout() {{}}, setTimeout() {{}}, location: {{ href: "/" }},
    }};
    global.fetch = async (url, init) => init.body.form === a
      ? {{ ok: false, json: async () => ({{ stale: true, error: "Changed meanwhile." }}) }}
      : {{ ok: true, json: async () => ({{ message: "Saved", text: "Saved" }}) }};
    require({json.dumps(str(settings.BASE_DIR / "static/js/ranking_page.js"))});
    a.data = [["x", "2"]];
    handlers.submit({{ target: {{ form: a }}, preventDefault() {{}} }});
    setTimeout(() => {{
      b.data = [["x", "3"]];
      handlers.submit({{ target: {{ form: b }}, preventDefault() {{}} }});
      setTimeout(() => console.log(JSON.stringify([
        twins[0].replacedBy === a, twins[1].replacedBy, a.fieldset.disabled, swapListeners.length,
      ])), 20);
    }}, 20);
    """
    assert run_node(script) == [True, None, True, 0]
