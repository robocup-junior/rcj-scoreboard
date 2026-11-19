"""static/js/rcj.js under node: the command's stale and error dialogs, the store's replace."""

import json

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


def test_a_whole_dataset_with_items_replaces_instead_of_merging():
    """RA-B2: items[] is the normal shape of a whole dataset; deleted items and old keys must go."""
    out = run_js(
        """const s = rcj.store({data: {items: [{id: 1, kind: 'match'}, {id: 2, kind: 'match'}], tz: 'X', old: true}});
        s.applyState({items: [{id: 2, kind: 'match'}], tz: 'UTC'});
        return s.data;"""
    )
    assert out == {"items": [{"id": 2, "kind": "match"}], "tz": "UTC"}
