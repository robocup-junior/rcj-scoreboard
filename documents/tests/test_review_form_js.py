"""The review page's saving script (static/js/review_form.js) against fakes, run in node."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest


def test_the_review_form_script_retries_keeps_values_and_reports_honestly():
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    script = Path(__file__).parent / "js" / "review_form.cjs"
    result = subprocess.run(["node", str(script)], capture_output=True, text=True, check=True)
    state = json.loads(result.stdout)
    # (a) 500s are retried after the delay, doubling, until it is saved.
    assert state["firstBody"] == {"kind": "score", "key": "7", "value": 4}
    assert state["csrf"] == "tok"
    assert state["afterFirst"] == "Not saved, retrying…"
    assert state["wait1"] == 1000 and state["wait2"] == 2000 and state["calls500"] == 3
    assert state["afterRecover"] == "Saved" and state["retriedValue"] == 4
    # (b) a dropped connection keeps the comment and retries it.
    assert state["networkState"] == "Not saved, retrying…"
    assert state["networkBody"] == {"kind": "comment", "key": "overall", "value": "good work"}
    assert state["networkRecovered"] == "Saved"
    # (c) an expired session says so.
    assert state["auth401"] == "Not saved: sign in again"
    # (d) a submitted review stops saving, with the server's message.
    assert state["refused"] == ["This review was submitted. Ask an organizer to reopen it."]
    assert state["sentAfterRefusal"] == 1
    assert (
        state["rejectedCalls"] == 1
        and state["rejectedState"] == "Not saved: check the marked scores"
    )
    assert state["forbidden"] == {
        "refused": ["Not saved: you can no longer review this team (reload)"],
        "timers": 0,
        "calls": 1,
    }
    assert state["archived"] == {
        "refused": ["Not saved: the tournament is archived"],
        "timers": 0,
        "calls": 1,
    }
    assert state["redirect"] == "Not saved: sign in again"
    # A CSRF failure is an HTML 403: retried as sign-in, not "no longer assigned".
    assert state["csrf403"]["refused"] == []
    assert state["csrf403"]["state"] == "Not saved: sign in again"
    assert state["csrf403"]["timers"] == 1
    # (e) items are independent; an emptied score is sent as null.
    assert state["independent"] == [
        {"kind": "score", "key": "1", "value": None},
        {"kind": "comment", "key": "12", "value": "note"},
    ]
    # (f) the version the page shows goes along with a save.
    assert state["versioned"] == {"kind": "score", "key": "5", "value": 3, "version": "12"}


def test_scoring_aids_range_keys_dialog_and_switch_default():
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    script = Path(__file__).parent / "js" / "review_form.cjs"
    state = json.loads(
        subprocess.run(["node", str(script)], capture_output=True, text=True, check=True).stdout
    )
    assert state["range"] == {
        "inside": {"first": 3, "last": 4, "description": "ok"},
        "outside": None,
        "plain": None,
        "unscored": None,
    }
    assert state["keys"] == {
        "three": 3,
        "nine": None,
        "zeroOn": 0,
        "zeroOff": None,
        "letter": None,
        "ten": 10,
        "oneAlone": 1,
        "tenOffScale": None,
    }
    two = state["dialog"]["two"]
    assert two["blocked"] is True and two["title"] == "Required questions are not scored"
    assert two["body"] == ["2 required questions have no score yet."]
    assert two["lines"] == ["Q1 (Robot)", "Q2 (Team)"]
    assert two["action"] == "Submit" and two["cancel"] == "Keep scoring"
    none = state["dialog"]["none"]
    assert none["blocked"] is False and none["title"] == "Submit this review?"
    assert none["body"] == ["An organizer can reopen it if you need a change."]
    assert state["showRanges"] == [True, False, True]
