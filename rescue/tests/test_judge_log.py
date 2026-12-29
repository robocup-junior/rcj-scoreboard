"""The judge log v2: its sections, and what it refuses before any layout or map is looked at."""

import pytest

from rescue.judge import log
from rescue.run_writes import InvalidJudgeLog


@pytest.mark.sweep
def test_a_log_is_cleaned_to_its_sections_with_the_missing_ones_empty():
    cleaned = log.clean({"v": 2, "inputs": {"in_exit": True}, "score": 999, "breakdown": []})
    assert cleaned == {
        "v": 2,
        "start": {},
        "clock": {},
        "inputs": {"in_exit": True},
        "controls": {},
        "events": [],
    }


@pytest.mark.parametrize(
    "raw",
    [
        None,
        {"LoPs": [0]},  # a version 1 log
        {"v": 1},
        {"v": 2, "inputs": []},
        {"v": 2, "events": {}},
        {"v": 2, "events": [1]},
        {"v": 2, "start": {"checks": "ok"}},
        {"v": 2, "clock": {"seconds": -1}},
        {"v": 2, "clock": {"seconds": True}},
        {"v": 2, "clock": {"seconds": 1.5}},
        {"v": 2, "controls": {"reached": [True]}},
        {"v": 2, "controls": {"reached": {"cp:1": "yes"}}},
    ],
)
def test_a_log_that_is_not_one_is_refused(raw):
    with pytest.raises(InvalidJudgeLog):
        log.clean(raw)


def test_a_control_may_be_unset_and_the_servers_own_sections_are_dropped_and_carried_over():
    assert log.clean({"v": 2, "controls": {"reached": {"cp:1": None}}})["controls"]["reached"] == {
        "cp:1": None
    }
    sent = {"v": 2, "submitted": {"by": "me"}, "reopened": [], "signatures": {"judge": "x"}}
    assert set(log.clean(sent)) == {"v", "start", "clock", "inputs", "controls", "events"}
    stored = {"v": 2, "submitted": {"by": 7}, "reopened": [{"reason": "r"}], "inputs": {}}
    assert log.server_part(stored) == {"submitted": {"by": 7}, "reopened": [{"reason": "r"}]}
    assert log.server_part({"LoPs": []}) == {}
