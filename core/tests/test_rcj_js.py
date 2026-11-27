"""static/js/rcj.js under node: escaping, status mapping, sequence order, the confirm loop, the store."""

import json

import pytest
from django.conf import settings

from tests.helpers import run_node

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


def test_html_escapes_interpolations_and_does_not_double_escape_nested_html():
    out = run_js(
        """const n = '<b>"Tom" & \\'Jerry\\'</b>';
        return [String(rcj.html`<i>${n}</i>`), String(rcj.html`<ul>${[1,2].map(i => rcj.html`<li>${'<' + i}</li>`)}</ul>`), String(rcj.html`${null}|${undefined}|${0}`)];"""
    )
    assert out[0] == "<i>&lt;b&gt;&quot;Tom&quot; &amp; &#39;Jerry&#39;&lt;/b&gt;</i>"
    assert out[1] == "<ul><li>&lt;1</li><li>&lt;2</li></ul>"
    assert out[2] == "||0"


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


def test_a_network_failure_and_a_non_json_answer_are_errors_not_exceptions():
    out = run_js(
        """globalThis.fetch = () => Promise.reject(new Error('down'));
        const a = await rcj.api.get('/x/');
        globalThis.fetch = () => Promise.resolve({ status: 502, json: () => Promise.reject(new Error('html')) });
        const b = await rcj.api.post('/x/', {});
        return [a.kind, a.status, b.kind, b.message];"""
    )
    assert out[:3] == ["error", 0, "error"]
    assert "502" in out[3]


def test_post_sends_csrf_json_and_the_fetch_marker_and_get_adds_a_query():
    out = run_js(
        """__script.push([200, {ok: true}], [200, {ok: true}]);
        await rcj.api.post('/p/', {a: 1});
        await rcj.api.get('/g/', {q: 'a b', n: 2, skip: null});
        return calls.map(c => [c.url, c.init.method, c.init.headers['X-CSRFToken'] || null, c.init.headers['X-Requested-With'], c.init.body || null]);"""
    )
    assert out[0] == ["/p/", "POST", "tok123", "fetch", '{"a":1}']
    assert out[1] == ["/g/?q=a%20b&n=2", "GET", None, "fetch", None]


def test_a_signed_out_read_opens_sign_in_but_a_signed_out_write_stays_on_the_page():
    out = run_js(
        """const went = [];
        globalThis.location = { pathname: '/t/x/calendar/', search: '?view=week', assign: (u) => went.push(u) };
        const body = { ok: false, reason: 'signed_out', error: 'You are signed out.', login_url: '/accounts/login/' };
        __script.push([401, body], [401, body]);
        const w = await rcj.api.post('/p/', {});
        const sentWrite = went.length;
        const r = await rcj.api.get('/g/');
        return [w.kind, w.message, sentWrite, r.kind, went];"""
    )
    assert out == [
        "error",
        "You are signed out.",
        0,
        "error",
        ["/accounts/login/?next=%2Ft%2Fx%2Fcalendar%2F%3Fview%3Dweek"],
    ]


def test_sequence_numbers_increase_and_an_older_answer_is_not_latest():
    out = run_js(
        """__script.push([200, {ok: true, n: 'slow'}, 40], [200, {ok: true, n: 'fast'}, 0]);
        const slow = rcj.api.get('/a/', {}, {key: 'preview'});
        const fast = rcj.api.get('/a/', {}, {key: 'preview'});
        const [s, f] = await Promise.all([slow, fast]);
        return {sSeq: s.seq, fSeq: f.seq, sLatest: s.latest, fLatest: f.latest, sBody: s.body.n};"""
    )
    # the first request got the slow reply, the second the fast one; only the second sent is latest
    assert out["fSeq"] > out["sSeq"]
    assert out["sLatest"] is False and out["fLatest"] is True


def test_command_asks_then_reposts_with_confirm_and_stops_after_six_rounds():
    out = run_js(
        """__script.push([409, {needs_confirm: true, warnings: [{kind: 'overlap', level: 'amber', text: 't'}], kinds: ['overlap'], token: 'T'}], [200, {ok: true, message: 'Moved.'}]);
        let asked = 0;
        const a = await rcj.command('/m/', {id: 3}, {onWarn: () => { asked++; return {ok: true}; }});
        const second = JSON.parse(calls[1].init.body);
        calls.length = 0;
        for (let i = 0; i < 10; i++) __script.push([409, {needs_confirm: true, warnings: []}]);
        const b = await rcj.command('/m/', {}, {onWarn: () => true});
        return {kind: a.kind, asked, second, rounds: calls.length, bKind: b.kind};"""
    )
    assert out["kind"] == "ok" and out["asked"] == 1
    assert out["second"] == {"id": 3, "confirm": {"kinds": ["overlap"], "token": "T"}}
    assert out["rounds"] == 6 and out["bKind"] == "error"


def test_command_keeps_earlier_confirmations_across_rounds():
    """RA-B3: leagues first, overlaps next, then referees; the third post still carries leagues."""
    out = run_js(
        """__script.push(
          [409, {needs_confirm: true, warnings: [], confirm: {leagues: true}}],
          [409, {needs_confirm: true, warnings: [], overlaps: true, kinds: ['overlap'], accepted: ['a']}],
          [409, {needs_confirm: true, warnings: [], kinds: ['faded'], accepted: ['b'], referees: 2}],
          [200, {ok: true}]);
        const a = await rcj.command('/m/', {id: 1}, {onWarn: () => true});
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


def test_command_sends_the_token_from_the_store_and_applies_state_on_stale_with_a_reload_dialog():
    """RA-S2: stale -> applyState(state), then rcj.dialog.info with the message and "Reload"."""
    out = run_js(
        """const infos = [];
        rcj.dialog.info = (o) => { infos.push(o); return Promise.resolve(); };
        const store = rcj.store({data: {item: {token: 'T1'}}});
        __script.push([409, {stale: true, message: 'Poster was changed by Anna 2 minutes ago. Nothing was saved.', state: {item: {token: 'T2'}}}]);
        const a = await rcj.command('/m/', {x: 1}, {store, token: (d) => d.item.token});
        return {sent: JSON.parse(calls[0].init.body), kind: a.kind, handled: a.handled, token: store.data.item.token, infos};"""
    )
    assert out["sent"] == {"x": 1, "token": "T1"}
    assert out["kind"] == "stale" and out["handled"] is True and out["token"] == "T2"
    assert len(out["infos"]) == 1
    assert out["infos"][0]["action"] == "Reload" and "Nothing was saved" in out["infos"][0]["body"]


def test_command_shows_errors_and_archived_in_the_dialog_and_can_opt_out():
    out = run_js(
        """const infos = [];
        rcj.dialog.info = (o) => { infos.push(o); return Promise.resolve(); };
        __script.push([400, {error: 'Choose a table.'}], [423, {ok: false, reason: 'archived'}], [403, {error: 'No.'}], [200, {ok: true, state: {a: 1}}]);
        const store = rcj.store({data: {}});
        const e = await rcj.command('/m/', {});
        const r = await rcj.command('/m/', {});
        const quiet = await rcj.command('/m/', {}, {handle: false});
        const ok = await rcj.command('/m/', {}, {store});
        return {e: e.handled, r: r.handled, quiet: quiet.handled || false, infos: infos.map((i) => i.body), data: store.data, ok: ok.ok};"""
    )
    assert out["e"] and out["r"] and out["quiet"] is False and out["ok"]
    assert out["infos"][0] == "Choose a table." and "archived" in out["infos"][1]
    assert len(out["infos"]) == 2 and out["data"] == {"a": 1}


def test_command_cancel_stops_without_a_second_post():
    out = run_js(
        """__script.push([409, {needs_confirm: true, warnings: []}]);
        const a = await rcj.command('/m/', {}, {onWarn: () => false});
        return [a.kind, a.cancelled, calls.length];"""
    )
    assert out == ["cancelled", True, 1]


def test_data_reads_json_script_and_tolerates_missing_or_broken():
    assert run_js("return [rcj.data('cal-data'), rcj.data('nope'), rcj.data('bad')];") == [
        {"a": 1},
        None,
        None,
    ]


def test_store_replaces_data_merges_slices_and_leaves_ui_and_draft_alone():
    out = run_js(
        """const s = rcj.store({data: {items: [{id: 1, kind: 'm', v: 1}, {id: 2, kind: 'm', v: 1}]}, ui: {day: 'sat'}, draft: {subject: 'hi'}});
        let renders = 0; s.subscribe(() => renders++);
        s.applyState({slice: true, items: [{id: 2, kind: 'm', v: 2}, {id: 3, kind: 'm', v: 1}], removed: ['m:1']});
        const merged = s.data.items.map(i => i.id + ':' + i.v);
        s.applyState({items: [], tz: 'UTC'});
        s.set('ui.filters.league', ['SE']);
        let refused = false; try { s.set('data.items', []); } catch (e) { refused = true; }
        return {merged, tz: s.data.tz, n: s.data.items.length, ui: s.ui, draft: s.draft, renders, refused};"""
    )
    assert out["merged"] == ["2:2", "3:1"]
    assert out["tz"] == "UTC" and out["n"] == 0
    assert out["ui"] == {"day": "sat", "filters": {"league": ["SE"]}}
    assert out["draft"] == {"subject": "hi"}
    assert out["renders"] == 3 and out["refused"] is True


def test_a_whole_dataset_with_items_replaces_instead_of_merging():
    """RA-B2: items[] is the normal shape of a whole dataset; deleted items and old keys must go."""
    out = run_js(
        """const s = rcj.store({data: {items: [{id: 1, kind: 'match'}, {id: 2, kind: 'match'}], tz: 'X', old: true}});
        s.applyState({items: [{id: 2, kind: 'match'}], tz: 'UTC'});
        return s.data;"""
    )
    assert out == {"items": [{"id": 2, "kind": "match"}], "tz": "UTC"}


def test_a_slice_removes_by_kind_and_id_not_by_id_alone():
    out = run_js(
        """const base = () => rcj.store({data: {tz: 'UTC', items: [{id: 1, kind: 'match'}, {id: 1, kind: 'event'}, {id: 2, kind: 'match'}]}});
        const a = base(); a.applyState({slice: true, removed: ['match:1']});
        const b = base(); b.applyState({slice: true, removed: [{kind: 'event', id: 1}], items: [{id: 1, kind: 'match', v: 9}]});
        const key = (s) => s.data.items.map(i => i.kind + i.id + (i.v ? '=' + i.v : ''));
        return {a: key(a), b: key(b), tz: b.data.tz, noSlice: 'slice' in b.data};"""
    )
    assert out["a"] == ["event1", "match2"]
    assert out["b"] == ["match1=9", "match2"]
    assert out["tz"] == "UTC" and out["noSlice"] is False


def test_remember_without_an_endpoint_is_a_no_op_and_with_one_puts_the_value():
    out = run_js(
        """const a = await rcj.remember('cal.chips', () => ({a: 1}), () => {}, {delay: 0}).save();
        __script.push([200, {}]);
        const b = await rcj.remember('cal.chips', () => ({a: 1}), () => {}, {delay: 0, url: '/prefs/cal.chips/'}).save();
        return [a, b, calls[0].url, calls[0].init.method, calls[0].init.body];"""
    )
    assert out[0] == {"skipped": True} and out[1] == {"ok": True}
    assert out[2:] == ["/prefs/cal.chips/", "PUT", '{"value":{"a":1}}']
