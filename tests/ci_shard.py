"""CI splits the gate into parallel jobs: ``CI_SHARD="<index>/<count>"`` (1-based) keeps every
count-th test of what is left after ``-m``, sorted by node id, so each shard gets a similar mix of
fast and slow tests. Unset (local runs), nothing is deselected."""

import os

import pytest


@pytest.hookimpl(trylast=True)  # after `-m` has deselected
def pytest_collection_modifyitems(config, items):
    shard = os.environ.get("CI_SHARD", "")
    if not shard:
        return
    index, count = (int(part) for part in shard.split("/"))
    ordered = sorted(item.nodeid for item in items)
    mine = {nodeid for position, nodeid in enumerate(ordered) if position % count == index - 1}
    dropped = [item for item in items if item.nodeid not in mine]
    if dropped:
        config.hook.pytest_deselected(items=dropped)
    items[:] = [item for item in items if item.nodeid in mine]
