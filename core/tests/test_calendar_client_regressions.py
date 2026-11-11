"""Exercise calendar refresh/filter functions with a small Node DOM stand-in."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

SOURCE = Path("static/js/calendar_app.js")
pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="Node is unavailable")


def run_function(start, end, setup, call):
    source = SOURCE.read_text()
    fragment = source[source.index(start) : source.index(end, source.index(start))]
    result = subprocess.run(
        ["node", "-e", setup + "\n" + fragment + "\n" + call],
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(result.stdout)


def test_referee_url_keeps_repeated_filters():
    result = run_function(
        "function syncUrl()",
        "/* ---- toast",
        """
        const STAGE = null, D = {personMode: true};
        const S = {view:'list', level:'every', day:'tour', chips:{}, teams:new Set(), hideOthers:false};
        const location = {pathname:'/calendar/referees/', search:'?mode=count&league=1&league=2&referee=3&referee=4&experience=very&q=Anna&day=old'};
        let saved; const history = {replaceState(a,b,url) { saved = url; }};
        """,
        "syncUrl(); console.log(JSON.stringify(Object.fromEntries([...new URLSearchParams(saved.split('?')[1]).keys()].map(k => [k, new URLSearchParams(saved.split('?')[1]).getAll(k)]))));",
    )
    assert result == {
        "mode": ["count"],
        "league": ["1", "2"],
        "referee": ["3", "4"],
        "experience": ["very"],
        "q": ["Anna"],
        "view": ["list"],
    }


def test_list_day_tab_hides_other_days_and_whole_tournament_restores_them():
    result = run_function(
        "function applyList()",
        "function counts()",
        """
        const S = {day:'2026-11-11', teams:new Set(), chips:{}};
        const days = ['2026-11-11','2026-11-12'].map(date => ({dataset:{listDay:date}, hidden:false}));
        const $$ = (selector, root) => root ? [{hidden:false}] : selector === '[data-item]' ? [] : days;
        """,
        "applyList(); const one = days.map(d => d.hidden); S.day = 'tour'; applyList(); console.log(JSON.stringify([one, days.map(d => d.hidden)]));",
    )
    assert result == [[False, True], [False, False]]


def test_reload_replaces_list_markup_before_rendering():
    result = run_function(
        "async function reload()",
        "/* ---- geometry",
        """
        let D = {urls:{data:'/calendar/data/'}};
        const location = {href:'https://example.test/calendar/?view=list', pathname:'/calendar/', search:'?view=list'};
        const S = {sel:new Set()}, MATCH = {}, EVENT = {};
        const host = {innerHTML:'old time and field'};
        const $ = () => host;
        const fetch = async () => ({ok:true, json:async () => ({list_html:'new time and field'})});
        const index = () => {}, renderAll = () => {}, root = {dispatchEvent() {}}, CustomEvent = class {};
        """,
        "reload().then(() => console.log(JSON.stringify(host.innerHTML)));",
    )
    assert result == "new time and field"
