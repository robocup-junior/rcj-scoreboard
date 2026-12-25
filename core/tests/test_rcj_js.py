"""static/js/rcj.js under node: status mapping, the confirm loop, what a command says and draws."""

import json

import pytest
from django.conf import settings

from tests.helpers import run_node

pytestmark = pytest.mark.sweep

PRELUDE = """
globalThis.document = {
  querySelector: (s) => s.includes('csrf') ? { getAttribute: () => 'tok123' } : null,
  getElementById: (id) => id === 'cal-data' ? { textContent: '{"a":1}' } : id === 'bad' ? { textContent: '{' } : null,
};
const calls = [];
function reply(status, body, delay) {
  return new Promise((res) => setTimeout(() => res({ status, ok: status < 400, json: () => Promise.resolve(body) }), delay || 0));
}
globalThis.__script = [];  // queued [status, body, delay]
globalThis.fetch = (url, init) => { calls.push({ url, init }); const [s, b, d] = globalThis.__script.shift(); return reply(s, b, d); };
const rcj = require(%s);
"""


def run_js(body: str):
    path = json.dumps(str(settings.BASE_DIR / "static/js/rcj.js"))
    script = (
        (PRELUDE % path)
        + f"(async () => {{ const out = await (async () => {{ {body} }})(); console.log(JSON.stringify(out)); }})();"
    )
    return run_node(script)


@pytest.mark.parametrize(
    "status,body,kind",
    [
        (200, {"ok": True, "message": "Done."}, "ok"),
        (200, {"ok": False, "error": "no"}, "error"),
        (400, {"error": "Bad", "errors": ["Bad"]}, "error"),
        (403, {"error": "No"}, "error"),
        (409, {"needs_confirm": True, "warnings": [{"kind": "k"}]}, "needsConfirm"),
        (409, {"stale": True, "message": "changed", "state": {"x": 1}}, "stale"),
        (409, {"error": "conflict"}, "error"),
        (423, {"ok": False, "reason": "archived"}, "archived"),
        (500, {}, "error"),
    ],
)
def test_status_mapping_never_throws(status, body, kind):
    out = run_js(
        f"__script.push([{status}, {json.dumps(body)}]); const a = await rcj.api.post('/x/', {{}}); return a;"
    )
    assert out["kind"] == kind
    assert out["status"] == status


def test_the_message_of_an_answer_joins_a_list_of_errors():
    out = run_js(
        """__script.push([400, {error: 'One.', errors: ['One.', 'Two.']}], [400, {error: 'One.', errors: {field: 'Two.'}}]);
        return [(await rcj.api.post('/x/', {})).message, (await rcj.api.post('/x/', {})).message];"""
    )
    assert out == ["One. Two.", "One."]


def test_an_answer_without_json_is_an_error_not_an_exception():
    out = run_js(
        """const seen = [];
        const answer = (a) => seen.push([a.kind, a.status, a.body, a.message]);
        const page = (status, more) => () => Promise.resolve({ status, json: () => Promise.reject(new Error('html')), ...more });
        globalThis.fetch = () => Promise.reject(new Error('down'));
        answer(await rcj.api.get('/x/'));
        for (const reply of [page(502), page(200), page(200, {redirected: true}), page(204)]) {
          globalThis.fetch = reply;
          answer(await rcj.api.post('/x/', {}));
        }
        return seen;"""
    )
    assert [(kind, status, body) for kind, status, body, _ in out] == [
        ("error", 0, {}),
        ("error", 502, {}),
        ("error", 200, {}),
        ("error", 401, {}),  # the session ended: fetch followed the redirect to the sign-in page
        ("ok", 204, {}),
    ]
    assert "502" in out[1][3]


def test_post_sends_json_or_a_form_with_the_csrf_token_and_get_adds_a_query():
    out = run_js(
        """__script.push([200, {}], [200, {}], [200, {}]);
        await rcj.api.post('/p/', {a: 1});
        await rcj.api.post('/f/', new URLSearchParams({a: 1}));
        await rcj.api.get('/g/', {q: 'a b', n: 2});
        return calls.map(c => [c.url, c.init.method, c.init.headers['X-CSRFToken'] || null,
          c.init.headers['X-Requested-With'], c.init.headers['Content-Type'] || null, String(c.init.body)]);"""
    )
    assert out[0] == ["/p/", "POST", "tok123", "fetch", "application/json", '{"a":1}']
    assert out[1] == ["/f/", "POST", "tok123", "fetch", None, "a=1"]
    assert out[2] == ["/g/?q=a+b&n=2", "GET", None, "fetch", None, "undefined"]


def test_html_answers_a_fragment_or_the_json_sent_instead():
    out = run_js(
        """const reply = (type, status, text) => ({status, headers: {get: () => type},
          text: () => Promise.resolve(text), json: () => Promise.resolve(JSON.parse(text))});
        const replies = [{...reply('text/html; charset=utf-8', 200, '<p>'), redirected: true, url: '/row/1/'}, reply('application/json', 200, '{"run": "/r/"}'), reply('text/plain', 400, 'No.')];
        globalThis.fetch = () => Promise.resolve(replies.shift());
        const out = [];
        for (let i = 0; i < 3; i++) { const a = await rcj.api.html('/x/'); out.push([a.ok, a.html ?? null, a.body]); }
        return out;"""
    )
    assert out == [[True, "<p>", {}], [True, None, {"run": "/r/"}], [False, "No.", {}]]


def test_a_signed_out_call_stays_on_the_page_and_sign_in_comes_back_to_it():
    out = run_js(
        """const went = [];
        globalThis.location = { pathname: '/t/x/calendar/', search: '?view=week', assign: (u) => went.push(u) };
        const body = { ok: false, reason: 'signed_out', error: 'You are signed out.', login_url: '/accounts/login/' };
        __script.push([401, body], [401, body]);
        const w = await rcj.api.post('/p/', {});
        const r = await rcj.api.get('/g/');
        const stayed = went.length === 0;
        rcj.api.signIn(r.body);
        return [w.kind, w.message, r.kind, stayed, went];"""
    )
    assert out == [
        "error",
        "You are signed out.",
        "error",
        True,
        ["/accounts/login/?next=%2Ft%2Fx%2Fcalendar%2F%3Fview%3Dweek"],
    ]


def test_command_asks_then_reposts_with_confirm_and_stops_after_six_rounds():
    out = run_js(
        """__script.push([409, {needs_confirm: true, warnings: [{kind: 'overlap', level: 'amber', text: 't'}], kinds: ['overlap'], token: 'T'}], [200, {ok: true, message: 'Moved.'}]);
        let asked = 0;
        rcj.dialog.onWarn = () => { asked++; return Promise.resolve({ok: true}); };
        const a = await rcj.command('/m/', {id: 3});
        const askedOnce = asked === 1;
        const second = JSON.parse(calls[1].init.body);
        calls.length = 0;
        for (let i = 0; i < 10; i++) __script.push([409, {needs_confirm: true, warnings: []}]);
        const b = await rcj.command('/m/', {});
        return {kind: a.kind, askedOnce, second, rounds: calls.length, bKind: b.kind};"""
    )
    assert out["kind"] == "ok" and out["askedOnce"]
    assert out["second"] == {"id": 3, "confirm": {"kinds": ["overlap"], "token": "T"}}
    assert out["rounds"] == 6 and out["bKind"] == "error"


def test_command_keeps_earlier_confirmations_across_rounds():
    """Leagues first, overlaps next, then referees; the third post still carries leagues."""
    out = run_js(
        """__script.push(
          [409, {needs_confirm: true, warnings: [], confirm: {leagues: true}}],
          [409, {needs_confirm: true, warnings: [], overlaps: true, kinds: ['overlap'], accepted: ['a']}],
          [409, {needs_confirm: true, warnings: [], kinds: ['faded'], accepted: ['b'], referees: 2}],
          [200, {ok: true}]);
        rcj.dialog.onWarn = () => Promise.resolve({ok: true});
        const a = await rcj.command('/m/', {id: 1});
        return {kind: a.kind, confirms: calls.map((c) => JSON.parse(c.init.body).confirm || null)};"""
    )
    assert out["kind"] == "ok"
    assert out["confirms"][1] == {"leagues": True}
    assert out["confirms"][2] == {
        "leagues": True,
        "overlaps": True,
        "kinds": ["overlap"],
        "accepted": ["a"],
    }
    assert out["confirms"][3] == {
        "leagues": True,
        "overlaps": True,
        "kinds": ["overlap", "faded"],
        "accepted": ["a", "b"],
        "referees": 2,
    }


def test_command_hands_over_the_state_of_a_stale_answer_and_offers_the_latest_version():
    """A stale answer: its state goes to the caller, then rcj.dialog.info says it with a new-tab link."""
    out = run_js(
        """const said = [];
        rcj.dialog.info = (o) => { said.push(o); return Promise.resolve(); };
        __script.push([409, {stale: true, message: 'Poster was changed by Anna 2 minutes ago. Nothing was saved.', state: {item: {token: 'T2'}}}]);
        const a = await rcj.command('/m/', {x: 1, token: 'T1'}, (state) => said.push(state.item.token));
        return {sent: JSON.parse(calls[0].init.body), kind: a.kind, said};"""
    )
    assert out["sent"] == {"x": 1, "token": "T1"}
    assert out["kind"] == "stale"
    assert out["said"][0] == "T2" and len(out["said"]) == 2
    assert out["said"][1]["latest"] and "Nothing was saved" in out["said"][1]["body"]


def test_command_shows_errors_and_archived_in_the_dialog():
    out = run_js(
        """const infos = [], states = [];
        rcj.dialog.info = (o) => { infos.push(o.body); return Promise.resolve(); };
        __script.push([400, {error: 'Choose a table.', state: {a: 0}}], [423, {ok: false, reason: 'archived'}], [200, {ok: true, state: {a: 1}}]);
        for (let i = 0; i < 3; i++) await rcj.command('/m/', {}, (state) => states.push(state));
        return {infos, states};"""
    )
    assert len(out["infos"]) == 2
    assert out["infos"][0] == "Choose a table." and "archived" in out["infos"][1]
    assert out["states"] == [{"a": 1}]


def test_command_cancel_stops_without_a_second_post():
    out = run_js(
        """__script.push([409, {needs_confirm: true, warnings: []}]);
        rcj.dialog.onWarn = () => Promise.resolve({ok: false});
        const a = await rcj.command('/m/', {});
        return [a.kind, a.ok, calls.length];"""
    )
    assert out == ["cancelled", False, 1]


def test_data_reads_json_script_and_tolerates_missing_or_broken():
    assert run_js("return [rcj.data('cal-data'), rcj.data('nope'), rcj.data('bad')];") == [
        {"a": 1},
        None,
        None,
    ]
