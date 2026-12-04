"""Browser checks of every nested list of the rule set editor: a row added in a table or a
condition list can be removed again, in the draft and in the saved rules, and a removal survives
Save."""

import re
from copy import deepcopy

import pytest
from django.urls import reverse
from playwright.sync_api import expect

from core.tests.factories import LeagueFactory
from rescue.rules.service import rule_set_for
from rescue.tests.views_helpers import _run_stage

ROW_REMOVE = re.compile(r"^Remove (row|condition|attribute value)")


def _stage(smoke, stage_type="line"):
    league = LeagueFactory(tournament=smoke.tournament, league_type="rescue", abbrev="RSC")
    return _run_stage(league=league, stage_type=stage_type)


def _open(page, smoke, stage, tab, card=None):
    url = reverse(
        "rescue:rule_set_edit",
        kwargs={
            "slug": smoke.tournament.slug,
            "abbrev": "RSC",
            "pk": stage.pk,
            "rule_set": rule_set_for(stage).pk,
        },
    )
    page.goto(f"{url}?tab={tab}")
    if card:
        page.locator(f"#{card} summary").click()


def _save(page):
    page.get_by_role("button", name="Save", exact=True).last.click()
    expect(
        page.get_by_text("Saved.").or_(page.get_by_text("Nothing to save")).first
    ).to_be_visible()


def _index(rule_set, section, key):
    return next(i for i, e in enumerate(rule_set.definition[section]) if e["key"] == key)


def _row(page, card, prefix, base, n):
    return page.locator(f'#{card} .rule-row:has([name^="{prefix}{base}_{n}_"])')


def _tick(page, name, value):
    """Pick ``value`` in the closed pick list named ``name`` (what a click on its row does)."""
    page.evaluate(
        """([name, value]) => {
            const radio = document.querySelector(`input[name="${name}"][value="${value}"]`);
            radio.checked = true;
            radio.dispatchEvent(new Event("change", { bubbles: true }));
        }""",
        [name, value],
    )


def _with_condition(section, key):
    def prepare(definition):
        item = next(i for i in definition[section] if i["key"] == key)
        item["when" if section != "elements" else "requires"] = [
            {"counter_at_least": {"of": "lop", "value": 2}},
            {"total_positive": True},
        ]

    return prepare


def _constant_multiplier(definition):
    definition["multipliers"].append(
        {
            "key": "bonus_factor",
            "label": "Bonus factor",
            "when": [{"total_positive": True}, {"counter_at_least": {"of": "lop", "value": 1}}],
            "source": {"constant_milli": 1100},
        }
    )


def _choices(definition):
    gap = next(e for e in definition["elements"] if e["key"] == "gap")
    gap["judge"] = "choice"
    gap["source"] = {"run": True}
    gap["choices"] = [
        {"key": "a", "label": "Option A", "points": 1},
        {"key": "b", "label": "Option B", "points": 2},
    ]


def _scaled(definition):
    victim = next(e for e in definition["elements"] if e["key"] == "victim")
    victim["multiply_by_attribute"] = {
        "attribute": "tile_class",
        "table": {"linear": 1000, "floating": 1500},
    }


def _get(definition, section, key):
    return next(i for i in definition[section] if i["key"] == key)


# (id, stage type, prepare, tab, section, key, rows base, rows before, check after removing row 0)
SAVED_ROWS = [
    (
        "element condition", "line", _with_condition("elements", "gap"), "elements", "elements", "gap", "cond",
        lambda d: _get(d, "elements", "gap").get("requires") == [{"total_positive": True}],
    ),
    (
        "bonus condition", "line", _with_condition("bonuses", "exit_bonus"), "bonuses", "bonuses", "exit_bonus", "cond",
        lambda d: _get(d, "bonuses", "exit_bonus")["when"] == [{"total_positive": True}],
    ),
    (
        "any-of condition of a bonus", "line", lambda d: None, "bonuses", "bonuses", "showed_up", "cond",
        lambda d: _get(d, "bonuses", "showed_up")["when"] == [],
    ),
    (
        "multiplier condition", "line", _constant_multiplier, "multipliers", "multipliers", "bonus_factor", "cond",
        lambda d: _get(d, "multipliers", "bonus_factor")["when"] == [{"counter_at_least": {"of": "lop", "value": 1}}],
    ),
    (
        "bonus part", "maze", lambda d: None, "bonuses", "bonuses", "reliability", "term",
        lambda d: len(_get(d, "bonuses", "reliability")["terms"]) == 3,
    ),
    (
        "category row", "maze", lambda d: None, "elements", "elements", "victim", "cat",
        lambda d: len(_get(d, "elements", "victim")["points"]["table"]) == 3,
    ),
    (
        "points by how many", "maze", lambda d: None, "elements", "elements", "rescue_kit", "qty",
        lambda d: _get(d, "elements", "rescue_kit")["points"]["by_quantity"] == {"1": 10},
    ),
    (
        "points by attempt", "maze", lambda d: None, "elements", "elements", "blue_tile", "att",
        lambda d: len(_get(d, "elements", "blue_tile")["points"]["by_attempt"]) == 3,
    ),
    (
        "points per tile", "line", lambda d: None, "elements", "elements", "section_tiles", "tile",
        lambda d: len(_get(d, "elements", "section_tiles")["points"]["per_tile_by_attempt"]) == 3,
    ),
    (
        "choice", "line", _choices, "elements", "elements", "gap", "choice",
        lambda d: [c["key"] for c in _get(d, "elements", "gap")["choices"]] == ["b"],
    ),
    (
        "scale by category", "maze", _scaled, "elements", "elements", "victim", "mul",
        lambda d: _get(d, "elements", "victim")["multiply_by_attribute"]["table"] == {"floating": 1500},
    ),
]  # fmt: skip


@pytest.mark.parametrize("case", SAVED_ROWS, ids=[c[0] for c in SAVED_ROWS])
def test_a_saved_row_of_a_nested_list_can_be_removed_and_the_removal_is_saved(
    host_page, smoke, case
):
    _name, stage_type, prepare, tab, section, key, base, check = case
    page = host_page
    stage = _stage(smoke, stage_type)
    rule_set = rule_set_for(stage)
    definition = deepcopy(rule_set.definition)
    prepare(definition)
    if (
        base == "qty"
    ):  # keep "1" as the one row left: drop the first row's number 1 to a 1-row table
        pass
    rule_set.definition = definition
    rule_set.save()
    i = _index(rule_set, section, key)
    card = f"{section}-{i}"
    _open(page, smoke, stage, tab, card)
    last = {"qty": 1, "att": 3, "tile": 2}.get(base, 0)
    row = _row(page, card, f"{card}-", base, last)
    expect(row).to_be_visible()
    row.get_by_role("button", name=ROW_REMOVE).click()
    expect(row).to_be_hidden()
    _save(page)
    rule_set.refresh_from_db()
    assert check(rule_set.definition), (base, rule_set.definition[section][i])


# A row typed into a blank line can be taken out again before Save, and nothing is stored.
BLANK_ROWS = [
    ("element condition", "line", "elements", "gap", "cond", {"kind": "total_positive"}),
    ("bonus condition", "line", "bonuses", "exit_bonus", "cond", {"kind": "total_positive"}),
    ("bonus part", "line", "bonuses", "exit_bonus", "term", {"what": "counter:lop", "times": "2"}),
    ("points by how many", "maze", "elements", "rescue_kit", "qty", {"k": "3", "v": "5"}),
    ("points by attempt", "maze", "elements", "blue_tile", "att", {"v": "5"}),
    ("category row", "maze", "elements", "victim", "cat", {"a": "letter", "b": "linear", "v": "1"}),
]


@pytest.mark.parametrize("case", BLANK_ROWS, ids=[c[0] for c in BLANK_ROWS])
def test_a_row_just_typed_into_a_nested_list_can_be_removed_before_saving(host_page, smoke, case):
    _name, stage_type, section, key, base, cells = case
    page = host_page
    stage = _stage(smoke, stage_type)
    rule_set = rule_set_for(stage)
    before = deepcopy(rule_set.definition)
    i = _index(rule_set, section, key)
    card = f"{section}-{i}"
    prefix = f"{card}-"
    _open(page, smoke, stage, section if section != "elements" else "elements", card)
    # The first blank line of the table: the first spare row the page shows.
    table = page.locator(f'#{card} [data-rule-rows]:has([name^="{prefix}{base}_"])')
    spare = table.locator("[data-spare]:not([hidden])").first
    name = spare.locator("[name]").first.get_attribute("name")
    n = int(name.removeprefix(f"{prefix}{base}_").split("_")[0])
    for cell, value in cells.items():
        name = f"{prefix}{base}_{n}_{cell}"
        if page.locator(f'input[type=radio][name="{name}"]').count():
            _tick(page, name, value)
        else:
            page.locator(f'[name="{name}"]').fill(value)
    row = _row(page, card, prefix, base, n)
    expect(row.get_by_role("button", name=ROW_REMOVE)).to_be_visible()
    row.get_by_role("button", name=ROW_REMOVE).click()
    _save(page)
    rule_set.refresh_from_db()
    assert rule_set.definition == before


@pytest.mark.parametrize(
    ("section", "add", "stage_type"),
    [
        ("counters", "Add counter", "line"),
        ("inputs", "Add input", "line"),
        ("deductions", "Add deduction", "maze"),
        ("multipliers", "Add multiplier", "line"),
        ("bonuses", "Add bonus", "line"),
        ("map_items", "Add map item", "maze"),
    ],
)
def test_a_card_added_to_any_list_can_be_removed_again_before_saving(
    host_page, smoke, section, add, stage_type
):
    page = host_page
    stage = _stage(smoke, stage_type)
    rule_set = rule_set_for(stage)
    before = deepcopy(rule_set.definition)
    count = len(before[section])
    tab = "counters" if section in ("counters", "inputs") else section
    _open(page, smoke, stage, tab)
    page.get_by_role("button", name=add).click()
    new = page.locator(f"#{section}-{count}")
    expect(new).to_have_attribute("open", "")
    new.locator('button[value^="remove:"]').click()
    expect(page.locator(f"#{section}-{count}")).to_have_count(0)
    _save(page)
    rule_set.refresh_from_db()
    assert rule_set.definition == before
