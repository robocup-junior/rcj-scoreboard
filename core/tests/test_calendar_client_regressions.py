"""Exercise calendar refresh/filter functions with a small Node DOM stand-in."""

from pathlib import Path

from tests.helpers import run_node

SOURCE = Path("static/js/calendar_app.js")


def run_function(start, end, setup, call):
    source = SOURCE.read_text()
    fragment = source[source.index(start) : source.index(end, source.index(start))]
    return run_node(setup + "\n" + fragment + "\n" + call)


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
