"""CI splits the gate into parallel jobs: ``CI_SHARD="<index>/<count>"`` (1-based) keeps every
count-th test of what is left after ``-m``, sorted by node id, so each shard gets a similar mix of
fast and slow tests. The tests of one ``xdist_group`` count as one and stay together (they share
an expensive fixture; ``--dist loadgroup`` keeps them on one worker). Unset (local runs), nothing
is deselected."""

import os

import pytest


def _unit(item):
    group = item.get_closest_marker("xdist_group")
    return f"xdist_group {group.args[0]}" if group else item.nodeid


@pytest.hookimpl(trylast=True)  # after `-m` has deselected
def pytest_collection_modifyitems(config, items):
    shard = os.environ.get("CI_SHARD", "")
    if not shard:
        return
    index, count = (int(part) for part in shard.split("/"))
    ordered = sorted({_unit(item) for item in items})
    mine = {unit for position, unit in enumerate(ordered) if position % count == index - 1}
    dropped = [item for item in items if _unit(item) not in mine]
    if dropped:
        config.hook.pytest_deselected(items=dropped)
    items[:] = [item for item in items if _unit(item) in mine]
