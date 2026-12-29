"""Setup templates (#310 W1): the strict loader, day resolution and applying the defaults."""

import copy
import json
from pathlib import Path

import pytest

from core.setup import setup_templates
from core.setup.setup_templates import TemplateError, parse

STANDARD = Path(setup_templates.__file__).with_name("rcj-standard.json")


def _raw():
    return json.loads(STANDARD.read_text())


def _broken(mutate):
    raw = copy.deepcopy(_raw())
    mutate(raw)
    return raw


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda r: r.update(surprise=1), "unknown key"),
        (lambda r: r.pop("version"), "version is required"),
        (lambda r: r.update(version=0), "version is required"),
        (lambda r: r.update(key="Bad Key"), "key"),
        (lambda r: r["leagues"].update(preticked=["soccer_nope"]), "unknown catalog league"),
        (lambda r: r["days"].update(hours=["18:00", "09:00"]), "end after it starts"),
        (lambda r: r["days"]["blocks"][0].update(start="9am"), "not a time"),
        (lambda r: r["days"]["blocks"][0].update(kind="party"), "kind"),
        (lambda r: r["days"]["blocks"][0].update(day="sometimes"), "day must be"),
        (lambda r: r["days"]["blocks"][1].update(grid_after="restart"), "grid_after"),
        (lambda r: r["days"]["blocks"][1].update(end="11:00"), "end after it starts"),
        (lambda r: r["days"]["blocks"][0].update(end="09:45"), "both be offsets or both be times"),
        (lambda r: r["soccer"].update(referees_per_match=9), "referees_per_match"),
        (lambda r: r["soccer"]["tables"][0].update(table_type="3v3"), "table_type"),
        (lambda r: r["soccer"]["stage_plan"][0].update(type="ladder"), "type must be"),
        (lambda r: r["soccer"]["stage_plan"][0].update(rounds="many"), "whole number"),
        (lambda r: r["soccer"]["stage_plan"][1].update(format="ladder"), "format must be"),
    ],
)
def test_the_loader_is_strict(mutate, message):
    with pytest.raises(TemplateError, match=message):
        parse(_broken(mutate), source="test.json")


def test_a_non_object_is_refused():
    with pytest.raises(TemplateError):
        parse([], source="test.json")
